"""Vouch over Command and MCP: reads answer at once, every write needs a person's confirmed card."""
import os
import types
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

import command
import developer_door
import mcp_server
import trigger_commands
import trigger_routes
import vouch
from command_tools import vouch as declared

WRITES = {"vouch.ask", "vouch.receipt", "vouch.cancel", "vouch.agent.set", "vouch.agent.freeze", "vouch.decide"}
READS = {"vouch.purchases", "vouch.agents"}


def test_every_vouch_write_waits_for_confirm_and_reads_do_not():
    assert declared.CONFIRMED == WRITES and WRITES <= command.CONFIRMED
    for name in WRITES:
        assert not mcp_server.readonly(name), name  # MCP returns "Waiting for Confirm in /chats."
    for name in READS:
        assert mcp_server.readonly(name), name


def test_members_get_client_tools_and_only_admins_get_limits_and_decisions():
    tenant = uuid.uuid4()
    member = set(command.allowed_tools(command.Actor(tenant, "member", False)))
    admin = set(command.allowed_tools(command.Actor(tenant, "owner", False, tenant_admin=True)))
    assert set(declared.CLIENT) <= member and not set(declared.ADMIN) & member
    assert set(declared.CLIENT + declared.ADMIN) <= admin
    listed = {tool["name"]: tool for tool in mcp_server.tools(command.Actor(tenant, "owner", False, tenant_admin=True))["tools"]}
    assert listed["vouch.ask"]["annotations"] == {"readOnlyHint": False}
    assert listed["vouch.agents"]["annotations"] == {"readOnlyHint": True}
    assert set(listed["vouch.ask"]["inputSchema"]["properties"]) == {"agent", "vendor", "amount_usd", "purpose"}


@pytest_asyncio.fixture()
async def pool():
    url = os.environ.get("POOL_SCHEMA_DATABASE_URL")
    assert url, "set POOL_SCHEMA_DATABASE_URL: these tests need a disposable Postgres (CI provides one)"
    import asyncpg
    admin = await asyncpg.connect(url)
    name = "vouchmcp_" + uuid.uuid4().hex
    await admin.execute(f'CREATE DATABASE "{name}"')
    created = await asyncpg.create_pool(url, database=name, min_size=1, max_size=3)
    try:
        async with created.acquire() as conn:
            await conn.execute((Path(__file__).resolve().parents[1] / "tank/schema.sql").read_text())
        yield created
    finally:
        await created.close()
        await admin.execute(f'DROP DATABASE "{name}"')
        await admin.close()


class People:
    def __init__(self, tenant):
        self.admin = command.Actor(tenant, "owner", False, tenant_admin=True)
        self.member = command.Actor(tenant, "member", False)
        self.now = self.admin

    async def identity(self, request=None):
        return self.now


def client_for(monkeypatch, pool, people, receipts):
    monkeypatch.setenv("VOUCH_ENABLED", "true")
    tank = types.SimpleNamespace(pool=lambda: pool, box_region=lambda: "us-east")
    monkeypatch.setattr(developer_door, "tank", lambda: tank)
    monkeypatch.setattr(command, "current_actor", lambda actor: actor)

    async def receipt(tenant_id, task, *, task_id=None, agent="trigger", **_):
        receipts.append((task, task_id, agent))
        return uuid.uuid4()

    monkeypatch.setattr(trigger_routes, "code_receipt", receipt)
    app = FastAPI()
    app.include_router(vouch.command_router)
    app.dependency_overrides[command.identity] = people.identity
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def confirmed(client, people, tool, path, body):
    """What command.card_action does after a person presses Confirm on this exact action."""
    action = command.validate_action(command.PlannedAction(tool=tool, arguments=body), people.now)
    card = uuid.uuid4()
    token = trigger_commands.CONFIRMED.set((people.now.tenant_id, people.now.user_id, card, tool, action.arguments))
    try:
        return await client.post(path, json=action.arguments), card
    finally:
        trigger_commands.CONFIRMED.reset(token)


@pytest.mark.asyncio
async def test_writes_without_a_confirmed_card_are_refused_and_change_nothing(pool, monkeypatch):
    people, receipts = People(uuid.uuid4()), []
    async with client_for(monkeypatch, pool, people, receipts) as client:
        limits = {"agent": "researcher", "monthly_budget_usd": "20", "auto_approve_usd": "10",
                  "skill_level": 2, "vendors": ["data.example"]}
        assert (await client.post("/v1/command/vouch/agent", json=limits)).status_code == 409
        assert (await client.get("/v1/command/vouch/agents")).json() == {"agents": []}
        # A card confirmed for other arguments does not cover these.
        token = trigger_commands.CONFIRMED.set((people.now.tenant_id, "owner", uuid.uuid4(), "vouch.agent.set",
                                                {**limits, "monthly_budget_usd": "2000"}))
        try:
            assert (await client.post("/v1/command/vouch/agent", json=limits)).status_code == 409
        finally:
            trigger_commands.CONFIRMED.reset(token)
        assert receipts == []


@pytest.mark.asyncio
async def test_confirmed_actions_run_with_one_receipt_each(pool, monkeypatch):
    people, receipts = People(uuid.uuid4()), []
    async with client_for(monkeypatch, pool, people, receipts) as client:
        limits = {"agent": "researcher", "monthly_budget_usd": "20", "auto_approve_usd": "10",
                  "skill_level": 2, "vendors": ["data.example"]}
        done, card = await confirmed(client, people, "vouch.agent.set", "/v1/command/vouch/agent", limits)
        assert done.status_code == 200, done.text
        assert done.json()["left_usd"] == 20.0 and done.json()["ledger_id"]
        assert receipts[-1] == ("vouch.agent.set", card, "vouch")

        people.now = people.member
        ask = {"agent": "researcher", "vendor": "data.example", "amount_usd": "12.00", "purpose": "one report"}
        assert (await client.post("/v1/command/vouch/ask", json=ask)).status_code == 409
        held, _ = await confirmed(client, people, "vouch.ask", "/v1/command/vouch/ask", ask)
        assert (held.json()["state"], held.json()["reason"]) == ("held", "Above this agent's auto-approve line")
        # Members cannot decide, even with a confirmed card.
        refused = await client.post("/v1/command/vouch/decide",
                                    json={"purchase_id": held.json()["purchase_id"], "decision": "approve", "note": ""})
        assert refused.status_code == 403
        mine = (await client.get("/v1/command/vouch/purchases", params={"state": "held"})).json()["purchases"]
        assert [p["purchase_id"] for p in mine] == [held.json()["purchase_id"]]

        people.now = people.admin
        approved, _ = await confirmed(client, people, "vouch.decide", "/v1/command/vouch/decide",
                                      {"purchase_id": held.json()["purchase_id"], "decision": "approve", "note": ""})
        assert approved.json()["state"] == "approved"

        people.now = people.member
        paid, _ = await confirmed(client, people, "vouch.receipt", "/v1/command/vouch/receipt",
                                  {"purchase_id": held.json()["purchase_id"], "paid_usd": "11.50", "reference": "inv-7"})
        assert (paid.json()["state"], paid.json()["paid_usd"]) == ("paid", 11.5)
        again, _ = await confirmed(client, people, "vouch.receipt", "/v1/command/vouch/receipt",
                                   {"purchase_id": held.json()["purchase_id"], "paid_usd": "11.50", "reference": "inv-7"})
        assert again.status_code == 409

        people.now = people.admin
        frozen, _ = await confirmed(client, people, "vouch.agent.freeze", "/v1/command/vouch/freeze",
                                    {"agent": "researcher", "frozen": True})
        assert frozen.json()["frozen"] is True
        agent = (await client.get("/v1/command/vouch/agents")).json()["agents"][0]
        assert agent["committed_this_month_usd"] == 11.5
        assert [r[0] for r in receipts] == ["vouch.agent.set", "vouch.ask", "vouch.decide", "vouch.receipt",
                                            "vouch.agent.freeze"]


@pytest.mark.asyncio
async def test_vouch_off_answers_not_found(monkeypatch):
    monkeypatch.delenv("VOUCH_ENABLED", raising=False)
    app = FastAPI()
    app.include_router(vouch.command_router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        assert (await client.get("/v1/command/vouch/purchases")).status_code == 404
