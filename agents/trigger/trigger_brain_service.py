"""Opt-in private Trigger brain; all inference and authorization return to Tank."""
from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from chassis.tank import TankClient
from chassis.sqlite_nonces import SQLiteNonces
from chassis.user_assertion import signed_user

from .trigger_brain import brain_enabled, draft, error_receipt


@asynccontextmanager
async def lifespan(app):
    if not brain_enabled():
        yield
        return
    app.state.assertion_nonces = SQLiteNonces(Path(os.environ.get("DATA_DIR", "/data")) / "assertion-nonces.sqlite3")
    async with httpx.AsyncClient(timeout=65, follow_redirects=False, trust_env=False) as http:
        app.state.tank = TankClient(os.environ.get("TANK_URL", "http://tank:8000"),
                                    os.environ.get("TANK_KEY", ""), "trigger", http)
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_key: Literal["trigger.write"]
    input: dict[str, Any]
    recall: list[dict[str, Any]]
    run_id: UUID


@app.get("/health")
async def health():
    return {"ok": True, "room": "trigger", "enabled": brain_enabled()}


def require_tank(request: Request) -> None:
    expected = os.environ.get("TANK_KEY", "")
    supplied = request.headers.get("X-Tank-Key", "")
    if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(401, "Tank authentication required.")


@app.post("/tasks")
async def task(request: Request, body: Task, tenant_id: UUID, user_id: str):
    if not brain_enabled():
        raise HTTPException(409, "Trigger brain is off")
    require_tank(request)
    actor = await signed_user(request, tenant_id=str(tenant_id), product="trigger", required=True,
                              nonces=getattr(request.app.state, "assertion_nonces", None))
    if actor.user_id != user_id:
        raise HTTPException(403, "Actor mismatch")
    try:
        return await draft(app.state.tank, actor, body.run_id, body.task_key, body.input, body.recall)
    except httpx.HTTPStatusError as exc:
        receipt = error_receipt(exc, actor, body.run_id)
        detail = {"message": "Trigger task unavailable", "receipt": receipt} if receipt else "Trigger task unavailable"
        raise HTTPException(exc.response.status_code, detail) from None
    except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, IndexError):
        raise HTTPException(503, "Trigger task unavailable") from None
