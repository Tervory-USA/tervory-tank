"""Vouch (tank/vouch.py) on real Postgres: agent limits, holds, decisions and one receipt per purchase."""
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
import vouch


@pytest_asyncio.fixture()
async def pool():
    url = os.environ.get("POOL_SCHEMA_DATABASE_URL")
    assert url, "set POOL_SCHEMA_DATABASE_URL: these tests need a disposable Postgres (CI provides one)"
    import asyncpg
    admin = await asyncpg.connect(url)
    name = "vouch_" + uuid.uuid4().hex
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
    """Who command.identity says is signed in; tests switch between admin and member."""

    def __init__(self, tenant):
        self.admin = command.Actor(tenant, "owner", False, tenant_admin=True)
        self.member = command.Actor(tenant, "member", False)
        self.now = self.admin

    async def identity(self, request=None):
        return self.now


def app_for(monkeypatch, pool, people):
    monkeypatch.setenv("VOUCH_ENABLED", "true")
    tank = types.SimpleNamespace(pool=lambda: pool, box_region=lambda: "us-east")
    monkeypatch.setattr(developer_door, "tank", lambda: tank)
    original = command.identity
    # vouch.caller looks command.identity up when called; route dependencies were bound at import.
    monkeypatch.setattr(command, "identity", people.identity)
    app = FastAPI()
    app.include_router(vouch.router)
    app.include_router(developer_door.router)
    app.dependency_overrides[original] = people.identity
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def buy(agent="researcher", vendor="data.example", amount="5.00", purpose="one report"):
    return {"agent": agent, "vendor": vendor, "amount_usd": amount, "purpose": purpose}


@pytest.mark.asyncio
async def test_small_purchases_go_through_and_the_rest_wait_for_a_person(pool, monkeypatch):
    people = People(uuid.uuid4())
    async with app_for(monkeypatch, pool, people) as client:
        limits = {"monthly_budget_usd": "20", "auto_approve_usd": "10", "skill_level": 2, "vendors": ["Data.Example"]}
        set_up = await client.put("/v1/vouch/agents/researcher", json=limits)
        assert set_up.status_code == 200, set_up.text
        assert set_up.json()["vendors"] == ["data.example"] and set_up.json()["left_usd"] == 20.0

        people.now = people.member
        small = (await client.post("/v1/vouch/purchases", json=buy())).json()
        assert small["state"] == "approved"
        big = (await client.post("/v1/vouch/purchases", json=buy(amount="12"))).json()
        assert (big["state"], big["reason"]) == ("held", "Above this agent's auto-approve line")
        new_vendor = (await client.post("/v1/vouch/purchases", json=buy(vendor="maps.example"))).json()
        assert (new_vendor["state"], new_vendor["reason"]) == ("held", "Vendor not on this agent's list")
        nobody = (await client.post("/v1/vouch/purchases", json=buy(agent="stranger"))).json()
        assert nobody["state"] == "refused"

        # A member cannot decide their own hold.
        assert (await client.post(f"/v1/vouch/purchases/{big['purchase_id']}/decision",
                                  json={"decision": "approve"})).status_code == 403
        people.now = people.admin
        approved = (await client.post(f"/v1/vouch/purchases/{big['purchase_id']}/decision",
                                      json={"decision": "approve"})).json()
        assert approved["state"] == "approved" and approved["decided_by"] == "owner"
        again = await client.post(f"/v1/vouch/purchases/{big['purchase_id']}/decision", json={"decision": "refuse"})
        assert again.status_code == 409
        vendor_ok = (await client.post(f"/v1/vouch/purchases/{new_vendor['purchase_id']}/decision",
                                       json={"decision": "approve_vendor"})).json()
        assert vendor_ok["state"] == "approved"
        assert (await client.get("/v1/vouch/agents")).json()["agents"][0]["vendors"] == ["data.example", "maps.example"]

        # 5 + 12 + 5 = 22 is committed against a 20 budget (a person approved past it); the next ask waits.
        over = (await client.post("/v1/vouch/purchases", json=buy(amount="1"))).json()
        assert (over["state"], over["reason"]) == ("held", "Over this month's budget")

        # One receipt per purchase, never more than approved.
        assert (await client.post(f"/v1/vouch/purchases/{small['purchase_id']}/receipt",
                                  json={"paid_usd": "6", "reference": "inv-1"})).status_code == 409
        paid = (await client.post(f"/v1/vouch/purchases/{small['purchase_id']}/receipt",
                                  json={"paid_usd": "4.50", "reference": "inv-1"})).json()
        assert (paid["state"], paid["paid_usd"], paid["reference"]) == ("paid", 4.5, "inv-1")
        assert (await client.post(f"/v1/vouch/purchases/{small['purchase_id']}/receipt",
                                  json={"paid_usd": "4.50", "reference": "inv-1"})).status_code == 409
        cancelled = (await client.post(f"/v1/vouch/purchases/{vendor_ok['purchase_id']}/cancel")).json()
        assert cancelled["state"] == "cancelled"
        # Paid counts what was paid; cancelled counts nothing: 4.50 + 12.
        agent = (await client.get("/v1/vouch/agents")).json()["agents"][0]
        assert agent["committed_this_month_usd"] == 16.5 and agent["left_usd"] == 3.5

        held = (await client.get("/v1/vouch/purchases", params={"state": "held"})).json()["purchases"]
        assert [p["purchase_id"] for p in held] == [over["purchase_id"]]
        frozen = (await client.post(f"/v1/vouch/purchases/{over['purchase_id']}/decision",
                                    json={"decision": "freeze", "note": "too much this month"})).json()
        assert frozen["state"] == "refused" and frozen["reason"].endswith("too much this month")
        assert (await client.post("/v1/vouch/purchases", json=buy(amount="1"))).json()["reason"] == "This agent is frozen"
        thawed = await client.put("/v1/vouch/agents/researcher/frozen", json={"frozen": False})
        assert thawed.json()["frozen"] is False


@pytest.mark.asyncio
async def test_below_skill_level_two_every_purchase_waits(pool, monkeypatch):
    people = People(uuid.uuid4())
    async with app_for(monkeypatch, pool, people) as client:
        await client.put("/v1/vouch/agents/drafter", json={"monthly_budget_usd": "100", "auto_approve_usd": "50",
                                                           "skill_level": 1, "vendors": ["data.example"]})
        asked = (await client.post("/v1/vouch/purchases", json=buy(agent="drafter", amount="0.01"))).json()
        assert (asked["state"], asked["reason"]) == ("held", "Above this agent's auto-approve line")


@pytest.mark.asyncio
async def test_a_developer_key_asks_and_sees_only_its_own_purchases(pool, monkeypatch):
    tenant = uuid.uuid4()
    people = People(tenant)
    monkeypatch.setenv("DEVELOPER_DOOR_ENABLED", "true")
    async with app_for(monkeypatch, pool, people) as client:
        await client.put("/v1/vouch/agents/bot", json={"monthly_budget_usd": "10", "auto_approve_usd": "5",
                                                       "skill_level": 3, "vendors": ["data.example"]})
        key = (await client.post("/v1/developer/keys", json={"name": "app", "monthly_budget_usd": 5})).json()
        auth = {"Authorization": f"Bearer {key['key']}"}
        mine = (await client.post("/v1/vouch/purchases", headers=auth, json=buy(agent="bot"))).json()
        assert mine["state"] == "approved" and mine["requested_by"] == f"key:{key['key_id']}"
        people.now = people.member
        theirs = (await client.post("/v1/vouch/purchases", json=buy(agent="bot", amount="1"))).json()
        listed = (await client.get("/v1/vouch/purchases", headers=auth)).json()["purchases"]
        assert [p["purchase_id"] for p in listed] == [mine["purchase_id"]]
        # Another caller's purchase is not found, so it cannot be settled from here.
        stolen = await client.post(f"/v1/vouch/purchases/{theirs['purchase_id']}/receipt", headers=auth,
                                   json={"paid_usd": "1", "reference": "x"})
        assert stolen.status_code == 404
        forged = {"Authorization": "Bearer " + key["key"].replace(tenant.hex, uuid.uuid4().hex)}
        assert (await client.post("/v1/vouch/purchases", headers=forged, json=buy(agent="bot"))).status_code == 401


@pytest.mark.asyncio
async def test_vouch_is_shut_by_default(pool, monkeypatch):
    people = People(uuid.uuid4())
    async with app_for(monkeypatch, pool, people) as client:
        monkeypatch.delenv("VOUCH_ENABLED")
        assert (await client.get("/v1/vouch/agents")).status_code == 404
        assert (await client.post("/v1/vouch/purchases", json=buy())).status_code == 404
