"""Shared brain-room fixtures: a fake Tank corridor and a fake Docker topology.

Used by tests/room_brains (every room's standby brain). Tiger's own copies moved with
tests/tiger_brain/test_tg3.py to Tervory-AI/tervory-tiger.
"""
import importlib.util
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import agent_skills
import httpx
import pytest
from fastapi import FastAPI
from test_agent1_brain_route import Pool

TENANT = UUID("11111111-1111-4111-8111-111111111111")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def corridor(monkeypatch):
    # Corridor protocol fixtures configure admission explicitly; default Ask,
    # durable cards and master precedence use real SQL in test_paid_steps.py.
    import paid_steps
    async def checkpoint(key, invoke):
        return await invoke()
    async def configured_admission(*args, **kwargs):
        await agent_skills.controls.refuse_paid(task=args[1], path="paid_steps")
    monkeypatch.setattr(paid_steps,"checkpoint",checkpoint)
    monkeypatch.setattr(paid_steps,"model_admission",configured_admission)
    keys = {room: "placeholder-" + room + "-key" for room in ("base", "rig", "tiger")}
    for room, key in keys.items():
        monkeypatch.setenv("TANK_KEY_" + room.upper(), key)
    pool = Pool()
    monkeypatch.setattr(agent_skills.controls, "db", lambda: pool)
    policy = AsyncMock(return_value={"model": "placeholder-serving", "baseline_model": "placeholder-baseline",
                                   "rung": 1, "priority": "standard", "max_tokens_out": 100})
    roster = AsyncMock(return_value=[{"model_name": name, "model_info": {"input_cost_per_token": .001, "output_cost_per_token": .002}}
                                    for name in ("placeholder-serving", "placeholder-baseline")])
    tank = SimpleNamespace(pool=lambda: pool, load_policy=policy, _roster_models=roster,
        box_region=lambda: "us-east", model_call_refusal=Mock(return_value=None),
        graduate=SimpleNamespace(router_cannot_serve=lambda model: False),
        LITELLM_URL="http://placeholder-gateway", LITELLM_MASTER_KEY="placeholder-gateway-key")
    app = FastAPI()
    app.include_router(agent_skills.build_router(tank))
    original = httpx.AsyncClient
    sent = []
    def gateway(request):
        sent.append(request)
        return httpx.Response(200, headers={"x-litellm-response-cost": "0.01", "x-litellm-model-group": "placeholder-serving"}, json={
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "placeholder response"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    monkeypatch.setattr(agent_skills.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(gateway)))
    return SimpleNamespace(app=app, tank=tank, pool=pool, sent=sent, keys=keys, client=original)


def topology(room):
    names = ["placeholder-" + part for part in ("room", "brain", "sandbox", "browser", "gateway")]
    services = ["agent-" + room, room + "-brain", room + "-sandbox", room + "-browser", room + "-browser-gateway"]
    corridor, sandbox_net, browser_net = "tervory-gw-" + room, "placeholder_sandbox", "placeholder_browser"
    memberships = [[corridor], [corridor, sandbox_net], [sandbox_net], [browser_net], [corridor, browser_net]]
    rows = {}
    for name, service, networks in zip(names, services, memberships):
        rows[name] = {"Id": name, "State": {"Health": {"Status": "healthy"}},
            "Config": {"Labels": {"com.docker.compose.service": service}, "Env": []}, "Mounts": [],
            "HostConfig": {"Privileged": False, "CapAdd": [], "NetworkMode": "private", "PidMode": "", "PortBindings": {},
                           "ReadonlyRootfs": True, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"], "Tmpfs": {"/work": ""}},
            "NetworkSettings": {"Networks": {net: {"IPAddress": "10.0.0.2"} for net in networks}}}
    nets = {net: {"Internal": net != corridor, "Containers": {name: {} for name, row in rows.items() if net in row["NetworkSettings"]["Networks"]}}
            for net in (corridor, sandbox_net, browser_net)}
    return names, rows, nets

