"""Skala brain corridor (tank/skala_brain_routes.py); the skala-brain service is mocked."""
import json
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

import command
import product_identity
import skala_brain_routes
import trigger_commands
from task_contract import paid_identity

TENANT = str(uuid.uuid4())
USER = "admin-1"
DRAFT = {"skill_md": "---\nname: tidy-notes\n---\nTidy notes.\n", "name": "tidy-notes", "level": "L0",
         "check": {"verdict": "pass", "block": False, "review": [], "findings": []}, "installed": False}


def receipt(run, **override):
    return {"tenant_id": TENANT, "room": "skala", "task_id": paid_identity(TENANT, USER, run),
            "task_type": "agent.skala.think", "ledger_id": str(uuid.uuid4()),
            "tokens_in": 10, "tokens_out": 20, "cost_usd": 0.004, **override}


@pytest.fixture
def corridor(monkeypatch):
    actor = SimpleNamespace(tenant_id=uuid.UUID(TENANT), user_id=USER)
    confirmed = []

    async def identity(request):
        return actor

    def confirmation(who, tool, body):
        confirmed.append((tool, body))
        if body.get("request") == "unconfirmed":
            raise skala_brain_routes.HTTPException(409, "Confirmed action required")

    @contextmanager
    def scope(who):
        assert who is actor
        yield

    monkeypatch.setattr(command, "identity", identity)
    monkeypatch.setattr(command, "require_tool", lambda who, tool: None)
    monkeypatch.setattr(trigger_commands, "confirmation", confirmation)
    monkeypatch.setattr(product_identity, "actor_scope", scope)
    monkeypatch.setattr(product_identity, "product_extensions", lambda product, base: {"product": product})
    monkeypatch.setenv("SKALA_BRAIN_ENABLED", "true")
    monkeypatch.setenv("TANK_KEY_SKALA", uuid.uuid4().hex)
    sent = []
    reply = {"make": lambda run: httpx.Response(200, json={"result": DRAFT, "receipt": receipt(run)})}

    def brain(request):
        body = json.loads(request.content)
        sent.append((request, body))
        return reply["make"](body["run_id"])

    tank = SimpleNamespace(_http=httpx.AsyncClient(transport=httpx.MockTransport(brain)))
    app = FastAPI()
    app.include_router(skala_brain_routes.build_router(tank))
    return app, sent, reply, confirmed


async def call(app, task, body):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank") as client:
        return await client.post(f"/v1/skala/brain/{task}", json=body)


@pytest.mark.asyncio
async def test_a_confirmed_draft_goes_to_skala_brain_and_comes_back_checked(corridor):
    app, sent, _, confirmed = corridor
    response = await call(app, "draft", {"request": "A skill that tidies meeting notes"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["skill_md"] == DRAFT["skill_md"] and data["installed"] is False
    assert data["status"] == "draft (pass)" and data["cost_usd"] == 0.004
    assert "not installed" in data["summary"]
    assert confirmed == [("skala.brain.draft", {"request": "A skill that tidies meeting notes"})]
    request, body = sent[0]
    assert request.url.host == "skala-brain" and request.url.params["tenant_id"] == TENANT
    assert request.url.params["user_id"] == USER and request.headers["X-Tank-Key"]
    assert body["task_key"] == "skala.draft" and body["input"] == {"request": "A skill that tidies meeting notes"}


@pytest.mark.asyncio
async def test_improve_sends_the_skill_text(corridor):
    app, sent, _, _ = corridor
    response = await call(app, "improve", {"skill_md": DRAFT["skill_md"], "request": "Shorter"})
    assert response.status_code == 200
    assert sent[0][1]["task_key"] == "skala.improve"
    assert sent[0][1]["input"] == {"skill_md": DRAFT["skill_md"], "request": "Shorter"}


@pytest.mark.asyncio
async def test_refusals_happen_before_the_brain(corridor, monkeypatch):
    app, sent, _, _ = corridor
    assert (await call(app, "draft", {"request": "unconfirmed"})).status_code == 409
    assert (await call(app, "draft", {"request": "x", "model": "other"})).status_code == 422
    assert (await call(app, "install", {"request": "x"})).status_code == 404
    monkeypatch.setenv("SKALA_BRAIN_ENABLED", "false")
    off = await call(app, "draft", {"request": "x"})
    assert off.status_code == 409 and off.json()["detail"] == "Skala brain is off"
    monkeypatch.setenv("SKALA_BRAIN_ENABLED", "true")
    monkeypatch.delenv("TANK_KEY_SKALA")
    assert (await call(app, "draft", {"request": "x"})).status_code == 503
    assert sent == []


@pytest.mark.asyncio
async def test_a_receipt_for_another_run_or_tenant_is_refused(corridor):
    app, _, reply, _ = corridor
    reply["make"] = lambda run: httpx.Response(200, json={"result": DRAFT, "receipt": receipt(str(uuid.uuid4()))})
    assert (await call(app, "draft", {"request": "x"})).status_code == 502
    reply["make"] = lambda run: httpx.Response(200, json={"result": DRAFT, "receipt": receipt(run, tenant_id=str(uuid.uuid4()))})
    assert (await call(app, "draft", {"request": "x"})).status_code == 502


@pytest.mark.asyncio
async def test_a_refused_paid_draft_still_shows_its_receipt(corridor):
    app, _, reply, _ = corridor
    reply["make"] = lambda run: httpx.Response(422, json={"detail": {"message": "The draft held a credential.", "receipt": receipt(run)}})
    response = await call(app, "draft", {"request": "x"})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["message"] == "The draft held a credential." and detail["receipt"]["cost_usd"] == 0.004
    reply["make"] = lambda run: httpx.Response(500, json={"detail": "boom"})
    assert (await call(app, "draft", {"request": "x"})).json()["detail"] == "Skala task unavailable"
