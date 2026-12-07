"""Tank for developers (tank/developer_door.py) on real Postgres: keys, budgets, the receipt feed."""
import os
import types
import uuid
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

import command
import developer_door


@pytest_asyncio.fixture()
async def pool():
    url = os.environ.get("POOL_SCHEMA_DATABASE_URL")
    assert url, "set POOL_SCHEMA_DATABASE_URL: these tests need a disposable Postgres (CI provides one)"
    import asyncpg
    admin = await asyncpg.connect(url)
    name = "developer_door_" + uuid.uuid4().hex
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


class Engine:
    """Stands in for main: each call writes one ledger row at the given cost."""

    def __init__(self, pool, cost):
        self.db, self.cost, self.calls = pool, cost, []

    def pool(self):
        return self.db

    @staticmethod
    def box_region():
        return "us-east"

    RouteRequest = staticmethod(lambda **fields: types.SimpleNamespace(**fields))
    Message = staticmethod(lambda **fields: types.SimpleNamespace(**fields))

    async def run_route(self, request):
        self.calls.append(request)
        async with self.db.acquire() as conn:
            ledger = await conn.fetchval(
                "INSERT INTO tank.ledger(tenant_id,agent,task_type,model,tokens_in,tokens_out,cost_usd) "
                "VALUES($1,'tier0',$2,'some-model',10,5,$3) RETURNING id",
                request.tenant_id, request.task_type, self.cost)
        return types.SimpleNamespace(ledger_id=ledger, content="hello", escalation=[], finish_reason="stop",
                                     tokens_in=10, tokens_out=5)


def door(monkeypatch, pool, actor, cost=Decimal("0.40")):
    monkeypatch.setenv("DEVELOPER_DOOR_ENABLED", "true")
    engine = Engine(pool, cost)
    monkeypatch.setattr(developer_door, "tank", lambda: engine)
    app = FastAPI()
    app.include_router(developer_door.router)
    app.dependency_overrides[command.identity] = lambda: actor
    return engine, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
async def test_a_key_calls_tank_within_its_budget_and_sees_its_receipts(pool, monkeypatch):
    tenant = uuid.uuid4()
    engine, client = door(monkeypatch, pool, command.Actor(tenant, "owner", False, tenant_admin=True))
    async with client:
        assert (await client.post("/v1/developer/keys", json={"name": "a", "monthly_budget_usd": 0})).status_code == 422
        made = await client.post("/v1/developer/keys", json={"name": "my app", "monthly_budget_usd": "1.00"})
        assert made.status_code == 201, made.text
        key = made.json()["key"]
        assert key.startswith(f"tvd1.us-east.{tenant.hex}.") and made.headers["cache-control"] == "no-store"
        async with pool.acquire() as conn:
            stored = await conn.fetchval("SELECT key_hash FROM tank.developer_keys")
        assert stored == developer_door.digest(key) and key not in stored

        auth = {"Authorization": f"Bearer {key}"}
        for _ in range(3):
            answer = await client.post("/v1/developer/route", headers=auth,
                                       json={"messages": [{"role": "user", "content": "hi"}]})
            assert answer.status_code == 200, answer.text
        assert answer.json()["content"] == "hello"
        assert answer.json()["budget"] == {"monthly_budget_usd": 1.0, "spent_this_month_usd": 1.2, "left_usd": 0.0}
        assert [c.task_type for c in engine.calls] == ["tier0.answer"] * 3
        assert all(c.tenant_id == tenant for c in engine.calls)

        # The month's budget is used up: refused before anything reaches the engine.
        refused = await client.post("/v1/developer/route", headers=auth,
                                    json={"messages": [{"role": "user", "content": "hi"}]})
        assert refused.status_code == 402 and len(engine.calls) == 3

        feed = (await client.get("/v1/developer/receipts", headers=auth)).json()
        assert len(feed["receipts"]) == 3 and {r["cost_usd"] for r in feed["receipts"]} == {0.4}
        later = await client.get("/v1/developer/receipts", headers=auth,
                                 params={"after": feed["receipts"][1]["at"]})
        assert len(later.json()["receipts"]) == 1

        key_id = made.json()["key_id"]
        raised = await client.put(f"/v1/developer/keys/{key_id}/budget", json={"monthly_budget_usd": "5"})
        assert raised.json()["left_usd"] == 3.8
        assert (await client.post("/v1/developer/route", headers=auth,
                                  json={"task": "draft", "messages": [{"role": "user", "content": "hi"}]})).status_code == 200
        assert engine.calls[-1].task_type == "tier0.draft"

        assert (await client.delete(f"/v1/developer/keys/{key_id}")).status_code == 204
        gone = await client.post("/v1/developer/route", headers=auth,
                                 json={"messages": [{"role": "user", "content": "hi"}]})
        assert gone.status_code == 401
        listed = (await client.get("/v1/developer/keys")).json()
        assert listed[0]["revoked_at"] is not None and "key" not in listed[0]


@pytest.mark.asyncio
async def test_keys_cannot_pick_a_model_or_reach_another_tenant(pool, monkeypatch):
    tenant = uuid.uuid4()
    engine, client = door(monkeypatch, pool, command.Actor(tenant, "owner", False, tenant_admin=True))
    async with client:
        key = (await client.post("/v1/developer/keys", json={"name": "a", "monthly_budget_usd": 10})).json()["key"]
        auth = {"Authorization": f"Bearer {key}"}
        for extra in ({"model": "x"}, {"tenant_id": str(uuid.uuid4())}, {"agent": "zenas"}):
            sent = await client.post("/v1/developer/route", headers=auth,
                                     json={"messages": [{"role": "user", "content": "hi"}], **extra})
            assert sent.status_code == 422
        # The same secret under another tenant's id matches nothing.
        forged = key.replace(tenant.hex, uuid.uuid4().hex)
        assert (await client.get("/v1/developer/receipts", headers={"Authorization": f"Bearer {forged}"})).status_code == 401
        for bad in ("", "Bearer nope", f"Basic {key}"):
            assert (await client.get("/v1/developer/receipts", headers={"Authorization": bad})).status_code == 401
        assert engine.calls == []


@pytest.mark.asyncio
async def test_only_a_tenant_admin_manages_keys_and_the_door_is_shut_by_default(pool, monkeypatch):
    tenant = uuid.uuid4()
    _, client = door(monkeypatch, pool, command.Actor(tenant, "member", False))
    async with client:
        assert (await client.post("/v1/developer/keys", json={"name": "a", "monthly_budget_usd": 1})).status_code == 403
        monkeypatch.delenv("DEVELOPER_DOOR_ENABLED")
        assert (await client.get("/v1/developer/keys")).status_code == 404
        assert (await client.post("/v1/developer/route", json={})).status_code == 404
