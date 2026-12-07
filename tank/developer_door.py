"""Tank for developers: outside developer keys, a monthly budget per key and a receipt feed.

Off unless DEVELOPER_DOOR_ENABLED=true; while off every route answers 404.

- A tenant admin makes, lists, re-budgets and revokes keys through the Workspace
  (command.identity). Only the key's SHA-256 is stored; the key is shown once.
- A developer calls POST /v1/developer/route with ``Authorization: Bearer <key>``.
  The call runs through Tank's own ladder (main.run_route) as the key's tenant,
  so caching, routing, paid-step settings and the ledger are exactly as for the
  tenant's own work. A key cannot pick a model, tenant, agent or region.
- Each ledger row the call wrote is linked to the key. That link is the receipt
  feed (GET /v1/developer/receipts) and the budget: a key whose recorded spend
  this calendar month (UTC) has reached its budget is refused with 402 before
  anything is sent. A call that starts under the budget finishes, so a month can
  end slightly over, never by more than the calls already running.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

import command
from tenant_db import tenant_scope

KEY = re.compile(r"tvd1\.(us-east|za)\.([0-9a-f]{32})\.([A-Za-z0-9_-]{43})\Z")
# The developer picks the kind of work, never the model: each is an existing Tank policy.
TASKS = {"answer": "tier0.answer", "draft": "tier0.draft"}
NO_STORE = {"Cache-Control": "no-store"}


def tank() -> Any:
    """Tank's main module, looked up per call (tests stand in for it here)."""
    import main
    return main


def on() -> bool:
    return os.environ.get("DEVELOPER_DOOR_ENABLED", "").strip().lower() == "true"


async def door_open() -> None:
    if not on():
        raise HTTPException(404, "Not Found")


router = APIRouter(prefix="/v1/developer", tags=["developers"], dependencies=[Depends(door_open)])


def digest(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def new_key(region: str, tenant_id: uuid.UUID) -> str:
    return f"tvd1.{region}.{tenant_id.hex}.{secrets.token_urlsafe(32)}"


class NewKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    monthly_budget_usd: Decimal = Field(gt=0, le=100000, decimal_places=2)


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monthly_budget_usd: Decimal = Field(gt=0, le=100000, decimal_places=2)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=200000)


class Call(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: Literal["answer", "draft"] = "answer"
    messages: list[Message] = Field(min_length=1, max_length=200)
    max_tokens: int | None = Field(default=None, ge=1, le=32000)


SPENT = """coalesce((SELECT sum(l.cost_usd) FROM tank.developer_calls c
             JOIN tank.ledger l ON l.tenant_id=c.tenant_id AND l.id=c.ledger_id
             WHERE c.tenant_id=k.tenant_id AND c.key_id=k.key_id
               AND c.created_at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'), 0)"""


def money(value: Any) -> float:
    return float(round(Decimal(value), 6))


def budget_view(row: Any) -> dict[str, Any]:
    limit, spent = Decimal(row["monthly_budget_usd"]), Decimal(row["spent_usd"])
    return {"monthly_budget_usd": money(limit), "spent_this_month_usd": money(spent),
            "left_usd": money(max(limit - spent, Decimal(0)))}


def key_view(row: Any) -> dict[str, Any]:
    return {"key_id": str(row["key_id"]), "name": row["name"], "region": row["region"],
            "created_at": row["created_at"], "last_used_at": row["last_used_at"],
            "revoked_at": row["revoked_at"], **budget_view(row)}


async def admin(actor: command.Actor = Depends(command.identity)) -> command.Actor:
    if not (actor.tenant_admin or actor.founder):
        raise HTTPException(403, "Only a tenant admin manages developer keys")
    return actor


async def create(conn: Any, tenant_id: uuid.UUID, user_id: str, region: str, body: NewKey) -> dict[str, Any]:
    key = new_key(region, tenant_id)
    row = await conn.fetchrow(
        "INSERT INTO tank.developer_keys(tenant_id,region,name,key_hash,monthly_budget_usd,created_by) "
        "VALUES($1,$2,$3,$4,$5,$6) RETURNING *, 0::numeric AS spent_usd",
        tenant_id, region, body.name, digest(key), body.monthly_budget_usd, user_id)
    return {**key_view(row), "key": key}


async def keys(conn: Any, tenant_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = await conn.fetch(f"SELECT k.*, {SPENT} AS spent_usd FROM tank.developer_keys k "
                            "WHERE k.tenant_id=$1 ORDER BY k.created_at DESC, k.key_id", tenant_id)
    return [key_view(row) for row in rows]


async def authenticate(conn: Any, key: str, region: str) -> Any:
    """The key's row with this month's spend, or None. Refuses keys from another box."""
    match = KEY.fullmatch(key)
    if match is None or match.group(1) != region:
        return None
    return await conn.fetchrow(
        f"SELECT k.*, {SPENT} AS spent_usd FROM tank.developer_keys k "
        "WHERE k.tenant_id=$1 AND k.key_hash=$2 AND k.revoked_at IS NULL",
        uuid.UUID(hex=match.group(2)), digest(key))


async def link(conn: Any, row: Any, ledger_ids: list[uuid.UUID]) -> None:
    await conn.executemany(
        "INSERT INTO tank.developer_calls(tenant_id,key_id,ledger_id) VALUES($1,$2,$3) ON CONFLICT DO NOTHING",
        [(row["tenant_id"], row["key_id"], ledger_id) for ledger_id in ledger_ids])
    await conn.execute("UPDATE tank.developer_keys SET last_used_at=now() WHERE tenant_id=$1 AND key_id=$2",
                       row["tenant_id"], row["key_id"])


async def receipts(conn: Any, tenant_id: uuid.UUID, key_id: uuid.UUID, after: datetime | None,
                   limit: int) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT l.*, c.created_at AS linked_at FROM tank.developer_calls c "
        "JOIN tank.ledger l ON l.tenant_id=c.tenant_id AND l.id=c.ledger_id "
        "WHERE c.tenant_id=$1 AND c.key_id=$2 AND ($3::timestamptz IS NULL OR c.created_at > $3) "
        "ORDER BY c.created_at, l.ts, l.id LIMIT $4", tenant_id, key_id, after, limit)
    return [{**command.public_receipt(command.receipt_row(dict(row), str(row["id"])), False),
             "at": row["linked_at"], "task_type": row["task_type"]} for row in rows]


def bearer(request: Request) -> str:
    if len(request.headers.getlist("authorization")) != 1:
        raise HTTPException(401, "Developer key refused")
    scheme, _, key = request.headers["authorization"].partition(" ")
    if scheme.lower() != "bearer" or not key:
        raise HTTPException(401, "Developer key refused")
    return key.strip()


async def developer(request: Request) -> Any:
    main = tank()
    key = bearer(request)
    match = KEY.fullmatch(key)
    if match is None:
        raise HTTPException(401, "Developer key refused")
    with tenant_scope(uuid.UUID(hex=match.group(2))):
        async with main.pool().acquire() as conn:
            row = await authenticate(conn, key, main.box_region())
    if row is None:
        raise HTTPException(401, "Developer key refused")
    return row


@router.post("/keys", status_code=201)
async def make_key(body: NewKey, response: Response, actor: command.Actor = Depends(admin)) -> dict[str, Any]:
    main = tank()
    region = main.box_region()
    if region not in {"us-east", "za"}:
        raise HTTPException(503, "Developer keys unavailable on this box")
    with tenant_scope(actor.tenant_id):
        async with main.pool().acquire() as conn:
            made = await create(conn, actor.tenant_id, actor.user_id, region, body)
    response.headers.update(NO_STORE)
    return made


@router.get("/keys")
async def list_keys(response: Response, actor: command.Actor = Depends(admin)) -> list[dict[str, Any]]:
    main = tank()
    with tenant_scope(actor.tenant_id):
        async with main.pool().acquire() as conn:
            listed = await keys(conn, actor.tenant_id)
    response.headers.update(NO_STORE)
    return listed


@router.put("/keys/{key_id}/budget")
async def set_budget(key_id: uuid.UUID, body: Budget, actor: command.Actor = Depends(admin)) -> dict[str, Any]:
    main = tank()
    with tenant_scope(actor.tenant_id):
        async with main.pool().acquire() as conn:
            done = await conn.fetchval(
                "UPDATE tank.developer_keys SET monthly_budget_usd=$3 WHERE tenant_id=$1 AND key_id=$2 "
                "AND revoked_at IS NULL RETURNING key_id", actor.tenant_id, key_id, body.monthly_budget_usd)
            listed = await keys(conn, actor.tenant_id) if done else []
    if done is None:
        raise HTTPException(404, "Developer key not found")
    return next(item for item in listed if item["key_id"] == str(key_id))


@router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(key_id: uuid.UUID, actor: command.Actor = Depends(admin)) -> Response:
    main = tank()
    with tenant_scope(actor.tenant_id):
        async with main.pool().acquire() as conn:
            done = await conn.fetchval(
                "UPDATE tank.developer_keys SET revoked_at=COALESCE(revoked_at,now()) "
                "WHERE tenant_id=$1 AND key_id=$2 RETURNING key_id", actor.tenant_id, key_id)
    if done is None:
        raise HTTPException(404, "Developer key not found")
    return Response(status_code=204, headers=NO_STORE)


@router.get("/keys/{key_id}/receipts")
async def key_receipts(key_id: uuid.UUID, actor: command.Actor = Depends(admin),
                       after: datetime | None = None, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    main = tank()
    with tenant_scope(actor.tenant_id):
        async with main.pool().acquire() as conn:
            found = await conn.fetchval("SELECT key_id FROM tank.developer_keys WHERE tenant_id=$1 AND key_id=$2",
                                        actor.tenant_id, key_id)
            rows = await receipts(conn, actor.tenant_id, key_id, after, limit) if found else []
    if found is None:
        raise HTTPException(404, "Developer key not found")
    return {"receipts": rows}


@router.get("/receipts")
async def my_receipts(response: Response, key: Any = Depends(developer), after: datetime | None = None,
                      limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    main = tank()
    with tenant_scope(key["tenant_id"]):
        async with main.pool().acquire() as conn:
            rows = await receipts(conn, key["tenant_id"], key["key_id"], after, limit)
    response.headers.update(NO_STORE)
    return {"receipts": rows, "budget": budget_view(key)}


@router.post("/route")
async def route(body: Call, response: Response, key: Any = Depends(developer)) -> dict[str, Any]:
    main = tank()
    if Decimal(key["spent_usd"]) >= Decimal(key["monthly_budget_usd"]):
        raise HTTPException(402, "This key has used its budget for the month")
    tenant = key["tenant_id"]
    with tenant_scope(tenant):
        answer = await main.run_route(main.RouteRequest(
            tenant_id=tenant, task_type=TASKS[body.task], home_region=main.box_region(), priority="urgent",
            max_tokens=body.max_tokens, messages=[main.Message(**m.model_dump()) for m in body.messages]))
        if not hasattr(answer, "ledger_id") or not hasattr(answer, "content"):
            # Defensive: an urgent call is answered at once, so this is never expected.
            raise HTTPException(503, "Tank queued this call; try again")
        ledger_ids = [answer.ledger_id, *[uuid.UUID(e["ledger_id"]) for e in answer.escalation
                                          if e.get("ledger_id")]]
        async with main.pool().acquire() as conn:
            await link(conn, key, ledger_ids)
            fresh = await conn.fetchrow(f"SELECT k.*, {SPENT} AS spent_usd FROM tank.developer_keys k "
                                        "WHERE k.tenant_id=$1 AND k.key_id=$2", tenant, key["key_id"])
            rows = await conn.fetch("SELECT * FROM tank.ledger WHERE tenant_id=$1 AND id=ANY($2::uuid[]) "
                                    "ORDER BY ts,id", tenant, ledger_ids)
    response.headers.update(NO_STORE)
    return {"content": answer.content, "finish_reason": answer.finish_reason,
            "tokens_in": answer.tokens_in, "tokens_out": answer.tokens_out,
            "receipts": [command.public_receipt(command.receipt_row(dict(r), str(r["id"])), False) for r in rows],
            "budget": budget_view(fresh)}
