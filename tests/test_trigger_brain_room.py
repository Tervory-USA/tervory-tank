"""Trigger's brain uses the same typed room task path as the other brains."""
import json
from uuid import uuid4

import httpx
import pytest
from fastapi import APIRouter, FastAPI

import agent_tasks
from product_identity import User

KEY = "placeholder-trigger-room-key"
TENANT = str(uuid4())


class FakeTank:
    def box_region(self):
        return "us-east"

    def pool(self):
        return None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("TANK_KEY_TRIGGER", KEY)
    monkeypatch.delenv("TRIGGER_BRAIN_ENABLED", raising=False)

    async def signed(request, *, tenant_id, product, required, nonces):
        assert product == "trigger" and required
        return User(tenant_id, "user-a", "member")

    monkeypatch.setattr(agent_tasks, "signed_user", signed)
    monkeypatch.setattr(agent_tasks, "PostgresNonces", lambda pool, name: object())
    router = APIRouter()
    agent_tasks.install(router, FakeTank())
    app = FastAPI()
    app.include_router(router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank")


def task(**extra):
    return {"tenant_id": TENANT, "user_id": "user-a", "run_id": str(uuid4()), "task_key": "trigger.write",
            "input": {"messages": [{"role": "user", "content": "Draft the sale post."}]}, "recall": [], **extra}


@pytest.mark.asyncio
async def test_trigger_brain_is_off_until_its_switch(client):
    async with client as http:
        response = await http.post("/v1/agents/trigger/delegate", json=task(), headers={"X-Tank-Key": KEY})
    assert response.status_code == 409 and response.json()["detail"] == "Trigger brain is off"


@pytest.mark.asyncio
async def test_trigger_needs_its_own_room_key(client, monkeypatch):
    monkeypatch.setenv("TRIGGER_BRAIN_ENABLED", "true")
    monkeypatch.setenv("TANK_KEY_RADIX", "placeholder-radix-key")
    async with client as http:
        for key in ("", "placeholder-radix-key"):
            response = await http.post("/v1/agents/trigger/delegate", json=task(), headers={"X-Tank-Key": key})
            assert response.status_code == 401


@pytest.mark.asyncio
async def test_trigger_delegates_only_its_draft_task(client, monkeypatch):
    monkeypatch.setenv("TRIGGER_BRAIN_ENABLED", "true")
    async with client as http:
        for body in (task(task_key="trigger.other"), task(recall=[{"text": "earlier"}])):
            response = await http.post("/v1/agents/trigger/delegate", json=body, headers={"X-Tank-Key": KEY})
            assert response.status_code == 422 and response.json()["detail"] == "Invalid Trigger task"


@pytest.mark.asyncio
async def test_room_client_signs_trigger_delegate_calls(monkeypatch):
    from chassis.tank import TankClient
    from chassis.task_contract import paid_identity
    from chassis.user_assertion import HEADER, SignedUser
    seen = {}
    who, run = SignedUser(TENANT, "user-a", "member"), str(uuid4())

    def answer(request):
        seen["path"], seen["body"] = request.url.path, json.loads(request.content)
        seen["signed"] = bool(request.headers.get(HEADER))
        return httpx.Response(200, json={"result": {"content": "Draft."}, "receipt": {
            "tenant_id": TENANT, "room": "trigger", "task_type": "agent.trigger.think",
            "task_id": paid_identity(TENANT, "user-a", run), "ledger_id": str(uuid4()),
            "tokens_in": 1, "tokens_out": 2, "cost_usd": 0.001}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        data = await TankClient("http://tank:8000", KEY, "trigger", http).delegate_task(
            who, run, "trigger.write", {"messages": []}, [])
    assert seen["path"] == "/v1/agents/trigger/delegate" and seen["signed"]
    assert seen["body"]["task_key"] == "trigger.write" and data["result"]["content"] == "Draft."
