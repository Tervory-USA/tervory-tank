"""Vouch: what AI agents may buy, inside limits a person sets, with a receipt for every purchase.

Off unless VOUCH_ENABLED=true; while off every route answers 404.

Tervory never holds money. The client's own card or vendor accounts pay; Vouch
decides whether an agent may go ahead, holds what a person must see, and keeps
one receipt per purchase next to the model costs in Tank.

- A tenant admin gives each agent a monthly budget, an auto-approve line, a
  skill level (0 to 3) and a list of vendors it may use (/v1/vouch/agents).
- An agent asks before it buys (POST /v1/vouch/purchases), with a developer key
  (Tank for developers) or through the Workspace. The answer is one of:
  approved: go ahead and pay; held: a person decides first; refused.
  - refused when the agent has no Vouch budget or is frozen;
  - held when the purchase would pass this month's budget, the vendor is not on
    the agent's list, or the amount is above the agent's line. Below skill level
    2 the line is 0, so a draft or merely checked skill never spends unasked.
- A tenant admin decides a hold: approve once, approve and add the vendor,
  refuse, or refuse and freeze the agent.
- After paying, the agent records the receipt once: what was actually paid (no
  more than approved) and the vendor's reference. Or it cancels.
- The same actions are Command tools (vouch.*) and so reach MCP clients through
  /mcp. Reads answer at once; every write waits for a person's Confirm.
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

import command
from tenant_db import tenant_scope
from vouch_args import (AgentSetArgs, AskArgs, DecideArgs, FreezeArgs, ListAgents, ListPurchases, PurchaseArgs,
                        ReceiptArgs)

AGENT = r"^[a-z0-9][a-z0-9._-]{0,63}$"
VENDOR = r"^[a-z0-9][a-z0-9.-]{0,252}$"
Money = Field(ge=0, le=1000000, decimal_places=2)


def on() -> bool:
    return os.environ.get("VOUCH_ENABLED", "").strip().lower() == "true"


async def vouch_open() -> None:
    if not on():
        raise HTTPException(404, "Not Found")


router = APIRouter(prefix="/v1/vouch", tags=["vouch"], dependencies=[Depends(vouch_open)])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentLimits(Strict):
    monthly_budget_usd: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    auto_approve_usd: Decimal = Money
    skill_level: int = Field(default=0, ge=0, le=3)
    vendors: list[str] = Field(default_factory=list, max_length=200)


class Ask(Strict):
    agent: str = Field(pattern=AGENT)
    vendor: str = Field(pattern=VENDOR)
    amount_usd: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    purpose: str = Field(min_length=1, max_length=500)


class Decision(Strict):
    decision: Literal["approve", "approve_vendor", "refuse", "freeze"]
    note: str = Field(default="", max_length=500)


class Receipt(Strict):
    paid_usd: Decimal = Field(ge=0, le=1000000, decimal_places=2)
    reference: str = Field(min_length=1, max_length=200)


class Unfreeze(Strict):
    frozen: bool


def vendor_name(value: str) -> str:
    return value.strip().lower()


def money(value: Any) -> float | None:
    return None if value is None else float(Decimal(value))


def purchase_view(row: Any) -> dict[str, Any]:
    return {"purchase_id": str(row["id"]), "agent": row["agent"], "vendor": row["vendor"],
            "amount_usd": money(row["amount_usd"]), "purpose": row["purpose"], "state": row["state"],
            "reason": row["reason"], "requested_by": row["requested_by"], "created_at": row["created_at"],
            "decided_by": row["decided_by"], "decided_at": row["decided_at"],
            "paid_usd": money(row["paid_usd"]), "reference": row["reference"], "paid_at": row["paid_at"]}


MONTH = "date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"
COMMITTED = f"""coalesce((SELECT sum(CASE WHEN p.state='paid' THEN p.paid_usd ELSE p.amount_usd END)
               FROM tank.vouch_purchases p WHERE p.tenant_id=a.tenant_id AND p.agent=a.agent
               AND p.state IN ('approved','paid') AND p.created_at >= {MONTH}), 0)"""


def agent_view(row: Any, vendors: list[str]) -> dict[str, Any]:
    budget, committed = Decimal(row["monthly_budget_usd"]), Decimal(row["committed_usd"])
    return {"agent": row["agent"], "monthly_budget_usd": money(budget), "auto_approve_usd": money(row["auto_approve_usd"]),
            "skill_level": row["skill_level"], "frozen": row["frozen"], "vendors": vendors,
            "committed_this_month_usd": money(committed), "left_usd": money(max(budget - committed, Decimal(0)))}


async def agents(conn: Any, tenant_id: uuid.UUID, agent: str | None = None) -> list[dict[str, Any]]:
    rows = await conn.fetch(f"SELECT a.*, {COMMITTED} AS committed_usd FROM tank.vouch_agents a "
                            "WHERE a.tenant_id=$1 AND ($2::text IS NULL OR a.agent=$2) ORDER BY a.agent",
                            tenant_id, agent)
    vendors = await conn.fetch("SELECT agent, vendor FROM tank.vouch_vendors WHERE tenant_id=$1 ORDER BY vendor",
                               tenant_id)
    return [agent_view(row, [v["vendor"] for v in vendors if v["agent"] == row["agent"]]) for row in rows]


async def set_agent(conn: Any, tenant_id: uuid.UUID, agent: str, limits: AgentLimits, by: str) -> dict[str, Any]:
    async with conn.transaction():
        await conn.execute(
            "INSERT INTO tank.vouch_agents(tenant_id,agent,monthly_budget_usd,auto_approve_usd,skill_level,updated_by) "
            "VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT (tenant_id,agent) DO UPDATE SET "
            "monthly_budget_usd=EXCLUDED.monthly_budget_usd, auto_approve_usd=EXCLUDED.auto_approve_usd, "
            "skill_level=EXCLUDED.skill_level, updated_by=EXCLUDED.updated_by, updated_at=now()",
            tenant_id, agent, limits.monthly_budget_usd, limits.auto_approve_usd, limits.skill_level, by)
        await conn.execute("DELETE FROM tank.vouch_vendors WHERE tenant_id=$1 AND agent=$2", tenant_id, agent)
        await conn.executemany(
            "INSERT INTO tank.vouch_vendors(tenant_id,agent,vendor,added_by) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",
            [(tenant_id, agent, vendor_name(v), by) for v in limits.vendors])
    return (await agents(conn, tenant_id, agent))[0]


async def ask(conn: Any, tenant_id: uuid.UUID, body: Ask, requested_by: str) -> dict[str, Any]:
    """Decide and record one purchase request, atomically against the agent's month."""
    vendor = vendor_name(body.vendor)
    async with conn.transaction():
        limits = await conn.fetchrow(
            "SELECT * FROM tank.vouch_agents WHERE tenant_id=$1 AND agent=$2 FOR UPDATE", tenant_id, body.agent)
        if limits is None:
            state, reason = "refused", "This agent has no Vouch budget"
        elif limits["frozen"]:
            state, reason = "refused", "This agent is frozen"
        else:
            committed = await conn.fetchval(
                f"SELECT {COMMITTED} FROM tank.vouch_agents a WHERE a.tenant_id=$1 AND a.agent=$2",
                tenant_id, body.agent)
            allowed = await conn.fetchval(
                "SELECT true FROM tank.vouch_vendors WHERE tenant_id=$1 AND agent=$2 AND vendor=$3",
                tenant_id, body.agent, vendor)
            line = Decimal(limits["auto_approve_usd"]) if limits["skill_level"] >= 2 else Decimal(0)
            if Decimal(committed) + body.amount_usd > Decimal(limits["monthly_budget_usd"]):
                state, reason = "held", "Over this month's budget"
            elif not allowed:
                state, reason = "held", "Vendor not on this agent's list"
            elif body.amount_usd > line:
                state, reason = "held", "Above this agent's auto-approve line"
            else:
                state, reason = "approved", "Within budget, line and vendor list"
        row = await conn.fetchrow(
            "INSERT INTO tank.vouch_purchases(tenant_id,agent,vendor,amount_usd,purpose,state,reason,requested_by) "
            "VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING *",
            tenant_id, body.agent, vendor, body.amount_usd, body.purpose, state, reason, requested_by)
    return purchase_view(row)


async def decide(conn: Any, tenant_id: uuid.UUID, purchase_id: uuid.UUID, body: Decision, by: str) -> dict[str, Any]:
    async with conn.transaction():
        row = await conn.fetchrow("SELECT * FROM tank.vouch_purchases WHERE tenant_id=$1 AND id=$2 FOR UPDATE",
                                  tenant_id, purchase_id)
        if row is None:
            raise HTTPException(404, "Purchase not found")
        if row["state"] != "held":
            raise HTTPException(409, "Only a held purchase can be decided")
        approve = body.decision in {"approve", "approve_vendor"}
        reason = {"approve": "Approved by a person", "approve_vendor": "Approved by a person, vendor added",
                  "refuse": "Refused by a person", "freeze": "Refused by a person; agent frozen"}[body.decision]
        if body.note:
            reason += ": " + body.note
        if body.decision == "approve_vendor":
            await conn.execute("INSERT INTO tank.vouch_vendors(tenant_id,agent,vendor,added_by) VALUES($1,$2,$3,$4) "
                               "ON CONFLICT DO NOTHING", tenant_id, row["agent"], row["vendor"], by)
        if body.decision == "freeze":
            await conn.execute("UPDATE tank.vouch_agents SET frozen=true, updated_by=$3, updated_at=now() "
                               "WHERE tenant_id=$1 AND agent=$2", tenant_id, row["agent"], by)
        row = await conn.fetchrow(
            "UPDATE tank.vouch_purchases SET state=$3, reason=$4, decided_by=$5, decided_at=now() "
            "WHERE tenant_id=$1 AND id=$2 RETURNING *",
            tenant_id, purchase_id, "approved" if approve else "refused", reason, by)
    return purchase_view(row)


async def settle(conn: Any, tenant_id: uuid.UUID, purchase_id: uuid.UUID, receipt: Receipt | None) -> dict[str, Any]:
    """Record the one receipt for an approved purchase, or cancel it (receipt None)."""
    async with conn.transaction():
        row = await conn.fetchrow("SELECT * FROM tank.vouch_purchases WHERE tenant_id=$1 AND id=$2 FOR UPDATE",
                                  tenant_id, purchase_id)
        if row is None:
            raise HTTPException(404, "Purchase not found")
        if row["state"] != "approved":
            raise HTTPException(409, "Only an approved purchase takes a receipt, once")
        if receipt is None:
            row = await conn.fetchrow("UPDATE tank.vouch_purchases SET state='cancelled' "
                                      "WHERE tenant_id=$1 AND id=$2 RETURNING *", tenant_id, purchase_id)
        else:
            if receipt.paid_usd > Decimal(row["amount_usd"]):
                raise HTTPException(409, "Paid more than was approved; ask again for the difference")
            row = await conn.fetchrow(
                "UPDATE tank.vouch_purchases SET state='paid', paid_usd=$3, reference=$4, paid_at=now() "
                "WHERE tenant_id=$1 AND id=$2 RETURNING *", tenant_id, purchase_id, receipt.paid_usd, receipt.reference)
    return purchase_view(row)


async def purchases(conn: Any, tenant_id: uuid.UUID, *, agent: str | None, state: str | None,
                    after: datetime | None, limit: int, requested_by: str | None = None) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT * FROM tank.vouch_purchases WHERE tenant_id=$1 AND ($2::text IS NULL OR agent=$2) "
        "AND ($3::text IS NULL OR state=$3) AND ($4::timestamptz IS NULL OR created_at > $4) "
        "AND ($5::text IS NULL OR requested_by=$5) ORDER BY created_at, id LIMIT $6",
        tenant_id, agent, state, after, requested_by, limit)
    return [purchase_view(row) for row in rows]


# Who is asking. A developer key (Tank for developers) or a signed-in Workspace user.
class Caller:
    def __init__(self, tenant_id: uuid.UUID, who: str, admin: bool):
        self.tenant_id, self.who, self.admin = tenant_id, who, admin


async def caller(request: Request) -> Caller:
    if "authorization" in request.headers:
        import developer_door
        if not developer_door.on():
            raise HTTPException(401, "Developer key refused")
        key = await developer_door.developer(request)
        return Caller(key["tenant_id"], f"key:{key['key_id']}", False)
    actor = await command.identity(request)
    return Caller(actor.tenant_id, f"user:{actor.user_id}", actor.tenant_admin or actor.founder)


async def admin(actor: command.Actor = Depends(command.identity)) -> command.Actor:
    if not (actor.tenant_admin or actor.founder):
        raise HTTPException(403, "Only a tenant admin sets Vouch limits and decides holds")
    return actor


def pool() -> Any:
    import developer_door
    return developer_door.tank().pool()


@router.get("/agents")
async def list_agents(actor: command.Actor = Depends(admin)) -> dict[str, Any]:
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            return {"agents": await agents(conn, actor.tenant_id)}


@router.put("/agents/{agent}")
async def put_agent(agent: str, body: AgentLimits, actor: command.Actor = Depends(admin)) -> dict[str, Any]:
    if not re.fullmatch(AGENT, agent) or any(not re.fullmatch(VENDOR, vendor_name(v)) for v in body.vendors):
        raise HTTPException(422, "Use lower-case names for agents and vendors")
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            return await set_agent(conn, actor.tenant_id, agent, body, actor.user_id)


@router.put("/agents/{agent}/frozen")
async def freeze_agent(agent: str, body: Unfreeze, actor: command.Actor = Depends(admin)) -> dict[str, Any]:
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            done = await conn.fetchval("UPDATE tank.vouch_agents SET frozen=$3, updated_by=$4, updated_at=now() "
                                       "WHERE tenant_id=$1 AND agent=$2 RETURNING agent",
                                       actor.tenant_id, agent, body.frozen, actor.user_id)
            if done is None:
                raise HTTPException(404, "Agent not found")
            return (await agents(conn, actor.tenant_id, agent))[0]


@router.post("/purchases", status_code=201)
async def ask_route(body: Ask, who: Caller = Depends(caller)) -> dict[str, Any]:
    with tenant_scope(who.tenant_id):
        async with pool().acquire() as conn:
            return await ask(conn, who.tenant_id, body, who.who)


@router.get("/purchases")
async def list_purchases(who: Caller = Depends(caller), agent: str | None = None,
                         state: Literal["approved", "held", "refused", "paid", "cancelled"] | None = None,
                         after: datetime | None = None, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    # Admins see every purchase; anyone else only what they asked for.
    with tenant_scope(who.tenant_id):
        async with pool().acquire() as conn:
            rows = await purchases(conn, who.tenant_id, agent=agent, state=state, after=after, limit=limit,
                                   requested_by=None if who.admin else who.who)
    return {"purchases": rows}


@router.post("/purchases/{purchase_id}/decision")
async def decision_route(purchase_id: uuid.UUID, body: Decision, actor: command.Actor = Depends(admin)) -> dict[str, Any]:
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            return await decide(conn, actor.tenant_id, purchase_id, body, actor.user_id)


async def own(conn: Any, who: Caller, purchase_id: uuid.UUID) -> None:
    owner = await conn.fetchval("SELECT requested_by FROM tank.vouch_purchases WHERE tenant_id=$1 AND id=$2",
                                who.tenant_id, purchase_id)
    if owner is None or (owner != who.who and not who.admin):
        raise HTTPException(404, "Purchase not found")


@router.post("/purchases/{purchase_id}/receipt")
async def receipt_route(purchase_id: uuid.UUID, body: Receipt, who: Caller = Depends(caller)) -> dict[str, Any]:
    with tenant_scope(who.tenant_id):
        async with pool().acquire() as conn:
            await own(conn, who, purchase_id)
            return await settle(conn, who.tenant_id, purchase_id, body)


@router.post("/purchases/{purchase_id}/cancel")
async def cancel_route(purchase_id: uuid.UUID, who: Caller = Depends(caller)) -> dict[str, Any]:
    with tenant_scope(who.tenant_id):
        async with pool().acquire() as conn:
            await own(conn, who, purchase_id)
            return await settle(conn, who.tenant_id, purchase_id, None)


# Command and MCP corridor (tank/command_tools/vouch.py). Command dispatches here in-process with
# the signed-in person's headers after a card is confirmed. Reads answer at once; every write
# checks that this exact action was confirmed by this person (trigger_commands.confirmation), so an
# MCP client can ask but never spend, decide or change limits without a person's Confirm.
command_router = APIRouter(prefix="/v1/command/vouch", tags=["vouch"], dependencies=[Depends(vouch_open)])


def _allowed(actor: command.Actor, tool: str) -> command.Actor:
    command.require_tool(actor, tool)
    return command.current_actor(actor)


def _confirmed(actor: command.Actor, tool: str, args: BaseModel) -> uuid.UUID:
    from trigger_commands import confirmation
    return confirmation(actor, tool, args.model_dump(mode="json", exclude_none=True))


async def _receipt(actor: command.Actor, tool: str, card: uuid.UUID, result: dict[str, Any]) -> dict[str, Any]:
    from trigger_routes import code_receipt
    ledger = await code_receipt(actor.tenant_id, tool, task_id=card, agent="vouch")
    return {**result, "ledger_id": str(ledger)}


def _who(actor: command.Actor) -> Caller:
    return Caller(actor.tenant_id, f"user:{actor.user_id}", actor.tenant_admin or actor.founder)


@command_router.get("/purchases")
async def command_purchases(args: Annotated[ListPurchases, Query()],
                            actor: command.Actor = Depends(command.identity)) -> dict[str, Any]:
    actor = _allowed(actor, "vouch.purchases")
    who = _who(actor)
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            rows = await purchases(conn, actor.tenant_id, agent=args.agent, state=args.state, after=None,
                                   limit=args.limit, requested_by=None if who.admin else who.who)
    return {"purchases": rows}


@command_router.post("/ask")
async def command_ask(args: AskArgs, actor: command.Actor = Depends(command.identity)) -> dict[str, Any]:
    actor = _allowed(actor, "vouch.ask")
    card = _confirmed(actor, "vouch.ask", args)
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            result = await ask(conn, actor.tenant_id, Ask(**args.model_dump()), _who(actor).who)
    return await _receipt(actor, "vouch.ask", card, result)


@command_router.post("/receipt")
async def command_receipt(args: ReceiptArgs, actor: command.Actor = Depends(command.identity)) -> dict[str, Any]:
    actor = _allowed(actor, "vouch.receipt")
    card = _confirmed(actor, "vouch.receipt", args)
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            await own(conn, _who(actor), args.purchase_id)
            result = await settle(conn, actor.tenant_id, args.purchase_id,
                                  Receipt(paid_usd=args.paid_usd, reference=args.reference))
    return await _receipt(actor, "vouch.receipt", card, result)


@command_router.post("/cancel")
async def command_cancel(args: PurchaseArgs, actor: command.Actor = Depends(command.identity)) -> dict[str, Any]:
    actor = _allowed(actor, "vouch.cancel")
    card = _confirmed(actor, "vouch.cancel", args)
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            await own(conn, _who(actor), args.purchase_id)
            result = await settle(conn, actor.tenant_id, args.purchase_id, None)
    return await _receipt(actor, "vouch.cancel", card, result)


def _admin(actor: command.Actor, tool: str) -> command.Actor:
    actor = _allowed(actor, tool)
    if not (actor.tenant_admin or actor.founder):
        raise HTTPException(403, "Only a tenant admin sets Vouch limits and decides holds")
    return actor


@command_router.get("/agents")
async def command_agents(args: Annotated[ListAgents, Query()],
                         actor: command.Actor = Depends(command.identity)) -> dict[str, Any]:
    actor = _admin(actor, "vouch.agents")
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            return {"agents": await agents(conn, actor.tenant_id)}


@command_router.post("/agent")
async def command_agent(args: AgentSetArgs, actor: command.Actor = Depends(command.identity)) -> dict[str, Any]:
    actor = _admin(actor, "vouch.agent.set")
    if any(not re.fullmatch(VENDOR, vendor_name(v)) for v in args.vendors):
        raise HTTPException(422, "Use lower-case names for agents and vendors")
    card = _confirmed(actor, "vouch.agent.set", args)
    limits = AgentLimits(**args.model_dump(exclude={"agent"}))
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            result = await set_agent(conn, actor.tenant_id, args.agent, limits, actor.user_id)
    return await _receipt(actor, "vouch.agent.set", card, result)


@command_router.post("/freeze")
async def command_freeze(args: FreezeArgs, actor: command.Actor = Depends(command.identity)) -> dict[str, Any]:
    actor = _admin(actor, "vouch.agent.freeze")
    card = _confirmed(actor, "vouch.agent.freeze", args)
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            done = await conn.fetchval("UPDATE tank.vouch_agents SET frozen=$3, updated_by=$4, updated_at=now() "
                                       "WHERE tenant_id=$1 AND agent=$2 RETURNING agent",
                                       actor.tenant_id, args.agent, args.frozen, actor.user_id)
            if done is None:
                raise HTTPException(404, "Agent not found")
            result = (await agents(conn, actor.tenant_id, args.agent))[0]
    return await _receipt(actor, "vouch.agent.freeze", card, result)


@command_router.post("/decide")
async def command_decide(args: DecideArgs, actor: command.Actor = Depends(command.identity)) -> dict[str, Any]:
    actor = _admin(actor, "vouch.decide")
    card = _confirmed(actor, "vouch.decide", args)
    with tenant_scope(actor.tenant_id):
        async with pool().acquire() as conn:
            result = await decide(conn, actor.tenant_id, args.purchase_id,
                                  Decision(decision=args.decision, note=args.note), actor.user_id)
    return await _receipt(actor, "vouch.decide", card, result)
