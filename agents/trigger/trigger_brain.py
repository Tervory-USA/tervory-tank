"""Optional Trigger brain: drafts run through Tank's typed, signed task boundary.

Off unless TRIGGER_BRAIN_ENABLED is set. When on and the request carries a
verified user, a draft goes to Tank's /v1/agents/trigger/delegate, which
forwards it to the private trigger-brain. The brain calls back into Tank's
room task, so model policy, paid admission, ledger and receipt stay in Tank.
Without a verified user, or with the brain off, drafts use Tank's route.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any

import httpx

TASK = "trigger.write"
LIMIT = 60000


def brain_enabled() -> bool:
    return os.environ.get("TRIGGER_BRAIN_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def checked_receipt(data: Any, actor: Any, run_id: Any) -> dict[str, Any]:
    from chassis.task_contract import check_receipt
    check_receipt(data, str(actor.tenant_id), actor.user_id, str(run_id), "trigger")
    return data["receipt"]


def clean_messages(messages: Any) -> list[dict[str, str]]:
    """Plain role/content text only; anything else is refused, never repaired."""
    if not isinstance(messages, list) or not messages:
        raise ValueError("Trigger draft needs messages")
    out = []
    for item in messages:
        if not isinstance(item, dict) or set(item) != {"role", "content"}:
            raise ValueError("Invalid Trigger draft message")
        if item["role"] not in {"system", "user", "assistant"} or not isinstance(item["content"], str):
            raise ValueError("Invalid Trigger draft message")
        out.append({"role": item["role"], "content": item["content"]})
    if len(json.dumps(out, separators=(",", ":"))) > LIMIT:
        raise ValueError("Trigger draft exceeds the request limit")
    return out


def accounting(receipt: dict[str, Any]) -> dict[str, Any]:
    unknown = receipt.get("cost_status") == "unknown_upper_bound"
    cost = None if unknown else receipt.get("cost_usd")
    baseline = receipt.get("baseline_cost_usd")
    return {"ledger_id": receipt.get("ledger_id"), "cost_usd": cost,
            "baseline_cost_usd": cost if baseline is None else baseline,
            "tokens_in": None if unknown else receipt.get("tokens_in"),
            "tokens_out": None if unknown else receipt.get("tokens_out"),
            "model": receipt.get("model"), "tank_receipt": receipt}


async def brain_then_route(
    http: Any,
    tank: Any,
    *,
    tenant_id: str,
    task_type: str,
    messages: list[dict[str, str]],
    actor: Any = None,
    run_id: Any = None,
) -> dict[str, Any]:
    """Brain first when it is on and the user is verified; otherwise Tank's route."""
    if brain_enabled() and actor is not None and task_type == TASK:
        if str(actor.tenant_id) != str(tenant_id):
            raise ValueError("Trigger brain tenant mismatch")
        run = str(run_id or uuid.uuid4())
        try:
            async with asyncio.timeout(75):
                data = await tank.delegate_task(actor, run, TASK, {"messages": clean_messages(messages)}, [])
        except httpx.HTTPStatusError as exc:
            # 409 means Tank has the brain off: nothing ran, so the route is safe.
            if exc.response.status_code != 409:
                raise
        else:
            receipt = checked_receipt(data, actor, run)
            result = data.get("result")
            text = result.get("content") if isinstance(result, dict) else None
            if receipt.get("outcome") != "delivered" or not isinstance(text, str) or not text.strip():
                raise ValueError("Tank returned no completed Trigger draft")
            return {"content": text, **accounting(receipt),
                    "brain": {"enabled": True, "free_first": True, "code_first": True}}
    routed = await tank.route(str(tenant_id), task_type, messages)
    return {**routed, "brain": {"enabled": False, "free_first": True, "code_first": True}}


async def draft(tank: Any, actor: Any, run_id: Any, task: str, data: dict[str, Any],
                recall: list[dict[str, Any]]) -> dict[str, Any]:
    """Private service: one typed draft through Tank's room task, never a provider."""
    if task != TASK or recall or not isinstance(data, dict) or set(data) != {"messages"}:
        raise ValueError("Invalid Trigger brain task")
    messages = clean_messages(data["messages"])
    async with asyncio.timeout(65):
        out = await tank.room_task(actor, str(run_id), messages)
    receipt = checked_receipt(out, actor, run_id)
    text = out["choices"][0]["message"]["content"]
    if receipt.get("outcome") != "delivered" or not isinstance(text, str) or not text.strip():
        raise ValueError("Tank returned no completed Trigger draft")
    return {"result": {"content": text}, "receipt": receipt}


def error_receipt(exc: Any, actor: Any, run_id: Any) -> dict[str, Any] | None:
    """Keep only an actual, scoped Tank error receipt; drop upstream text."""
    try:
        return checked_receipt(exc.response.json()["detail"], actor, run_id)
    except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
        return None


async def ask_brain_tasks(http: Any, *, tenant_id: str, task_type: str, messages: list[dict[str, str]]) -> dict[str, Any]:
    """Legacy standby contract; model execution remains exclusively on Tank."""
    return {"status": "standby", "gap_filled": False}
