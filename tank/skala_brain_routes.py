"""Skala's brain corridor: a workspace administrator asks Skala to draft or improve a skill.

Tank signs the verified user for the skala-brain service (port 8001, server layout), which checks
that signature, asks Tank for the model through /v1/agents/skala/tasks (room "skala": room policy,
paid admission, ledger, receipt), runs Skala's own skill check on the draft and returns it as
level L0, not installed. Tank checks the receipt belongs to this user and run before answering.
Off until SKALA_BRAIN_ENABLED is true.
"""
from __future__ import annotations

import json
import os
import uuid
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

BRAIN = "http://skala-brain:8001"
TASKS = {"draft": "skala.brain.draft", "improve": "skala.brain.improve"}


class DraftArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: str = Field(min_length=1, max_length=4000)


class ImproveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill_md: str = Field(min_length=1, max_length=20_000)
    request: str | None = Field(default=None, max_length=4000)


ARGS = {"draft": DraftArgs, "improve": ImproveArgs}


def brain_on() -> bool:
    return os.environ.get("SKALA_BRAIN_ENABLED", "false").strip().lower() in {"true", "1", "yes"}


def build_router(tank) -> APIRouter:
    router = APIRouter()

    @router.post("/v1/skala/brain/{task}")
    async def brain(task: str, request: Request):
        from command import identity, require_tool
        from product_identity import actor_scope, product_extensions
        from task_contract import check_receipt
        from trigger_commands import confirmation
        actor = await identity(request)
        # Identity first: an anonymous caller learns nothing about which tasks exist.
        if task not in TASKS:
            raise HTTPException(404, "Not found")
        tool = TASKS[task]
        require_tool(actor, tool)
        try:
            raw = json.loads(await request.body() or b"{}")
            args = ARGS[task].model_validate(raw).model_dump(exclude_none=True)
        except ValueError:
            raise HTTPException(422, "Describe the skill in plain words.") from None
        # The card the person confirmed carries these exact arguments.
        confirmation(actor, tool, raw)
        if not brain_on():
            raise HTTPException(409, "Skala brain is off")
        key = os.environ.get("TANK_KEY_SKALA", "")
        if not key:
            raise HTTPException(503, "Skala task unavailable")
        tenant, user, run = str(actor.tenant_id), actor.user_id, str(uuid.uuid4())
        target = "/tasks?" + urlencode({"tenant_id": tenant, "user_id": user})
        content = json.dumps({"task_key": "skala." + task, "input": args, "recall": [], "run_id": run}).encode()
        try:
            # Tank's signing hook adds the user assertion for this exact origin only.
            with actor_scope(actor):
                response = await tank._http.post(BRAIN + target, content=content,
                    headers={"Content-Type": "application/json", "X-Tank-Key": key},
                    extensions=product_extensions("skala", BRAIN), timeout=90, follow_redirects=False)
        except httpx.HTTPError:
            raise HTTPException(502, "Skala task unavailable") from None
        try:
            data = response.json()
        except ValueError:
            raise HTTPException(502, "Skala task unavailable") from None
        if response.status_code != 200:
            # A paid model call that gave no usable draft still shows its checked receipt.
            detail = data.get("detail") if isinstance(data, dict) else None
            try:
                check_receipt(detail, tenant, user, run, "skala")
                error = {"message": detail.get("message", "Skala task unavailable"), "receipt": detail["receipt"]}
            except (ValueError, KeyError, TypeError, AttributeError):
                error = "Skala task unavailable"
            raise HTTPException(response.status_code if 400 <= response.status_code < 600 else 502, error)
        try:
            check_receipt(data, tenant, user, run, "skala")
            draft = data["result"]
            verdict = draft["check"]["verdict"]
        except (ValueError, KeyError, TypeError):
            raise HTTPException(502, "Skala task unavailable") from None
        return {**draft, "name": draft.get("name") or "Skill draft", "status": "draft (" + verdict + ")",
                "summary": f"Level {draft.get('level')}; skill check: {verdict}; not installed",
                "receipt": data["receipt"], "cost_usd": data["receipt"].get("cost_usd")}

    return router
