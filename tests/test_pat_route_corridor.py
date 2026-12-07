"""Review of #506, self-review (b)/(c): a CLI credential reaches the CLI corridor only.

personal_tokens.register() replaces command.identity app-wide, and on ZA the CLI
talks to the public Tank directly. This walks every route on the real Tank app and
sends a well-formed CLI token: outside the corridor no token lookup may happen and no
route may answer differently from an anonymous request except with a refusal. Synthetic token, fake database, no network.
"""
from __future__ import annotations
from trigger_signin_fakes import set_founders

import os
import re
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "postgresql://x:y@localhost/z")
os.environ.setdefault("LITELLM_MASTER_KEY", "test")
os.environ.setdefault("TANK_API_KEY", "test")

import httpx
import pytest
from fastapi.routing import APIRoute

import command
import main
import personal_tokens as pat

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000011")
SAMPLE = {"uuid.UUID": str(uuid.UUID(int=7))}
CORRIDOR = {
    ("POST", "/v1/command/exchange/imports"), ("GET", "/v1/command/exchange/imports/{job}"),
    ("GET", "/v1/command/exchange/imports/{job}/rejected"), ("POST", "/v1/command/exchange/imports/{job}/chunks"),
    ("POST", "/v1/command/exchange/imports/{job}/preview"), ("POST", "/v1/command/exchange/imports/{job}/confirm"),
    ("POST", "/v1/command/exchange/imports/{job}/undo"), ("POST", "/v1/command/exchange/exports/{name}"),
    ("GET", "/v1/command/imports/status"), ("GET", "/v1/command/imports/{job}/status"),
    ("GET", "/v1/command/imports/{job}/preview"), ("POST", "/v1/command/imports/upload"),
    ("POST", "/v1/command/imports/{job}/upload"), ("POST", "/v1/command/imports/{job}/confirm"),
    ("DELETE", "/v1/command/imports/{job}"),
    ("GET", "/v1/command/code-models"), ("GET", "/v1/command/code-sessions"),
    ("GET", "/v1/command/code-sessions/{thread_id}"), ("GET", "/v1/command/code-mcp-policy"),
    ("PUT", "/v1/command/code-mcp-policy"), ("GET", "/v1/command/code-merge"), ("PUT", "/v1/command/code-merge"), ("POST", "/v1/command/code-attachments"),
    ("POST", "/v1/command/threads/{thread_id}/code-stream"),
    ("POST", "/v1/command/complete"),
    ("GET", "/v1/command/models"), ("GET", "/v1/command/tools"), ("GET", "/v1/command/threads"),
    ("GET", "/v1/command/threads/{thread_id}"), ("GET", "/v1/command/threads/{thread_id}/events"),
    ("GET", "/v1/command/tasks/{task_id}/receipts"), ("POST", "/v1/command/threads"),
    ("POST", "/v1/command/threads/{thread_id}/code-turn"),
    ("POST", "/v1/command/threads/{thread_id}/turn"), ("POST", "/v1/command/threads/{thread_id}/actions"),
    ("POST", "/v1/command/cards/{card_id}"), ("POST", "/v1/command/build"), ("PATCH", "/v1/command/threads/{thread_id}"),
}

# Explicit window user endpoints authenticate the same CLI audience through their
# feature-owned dependency. The worker and signed-hook routes are not included.
WINDOW_CORRIDOR = {
    ('GET', '/v1/window-agents/jobs'), ('POST', '/v1/window-agents/jobs'),
    ('GET', '/v1/window-agents/jobs/{job_id}/receipt'),
    ('POST', '/v1/window-agents/jobs/{job_id}/cancel'),
    ('GET', '/v1/window-agents/vault/github'), ('POST', '/v1/window-agents/vault/github'),
    ('POST', '/v1/window-agents/reviews'), ('POST', '/v1/window-agents/webhooks'),
    # OPLI cloud sessions (tank/window_sessions.py): the owner's own session only.
    ('POST', '/v1/window-agents/sessions'), ('POST', '/v1/window-agents/jobs/{job_id}/messages'),
    ('GET', '/v1/window-agents/jobs/{job_id}/asks'), ('POST', '/v1/window-agents/jobs/{job_id}/asks/{ask_id}'),
    # OPLI training capture switch (tank/window_capture.py): tenant admins only.
    ('GET', '/v1/window-agents/training-capture'), ('PUT', '/v1/window-agents/training-capture'),
}

# Device-login routes authenticate the code, refresh token or presented credential
# themselves (tests/test_device_login.py); /revoke only revokes the token presented.
DEVICE = {("POST", "/v1/command/device/code"), ("POST", "/v1/command/device/token"),
          ("POST", "/v1/command/device/refresh"), ("POST", "/v1/command/device/revoke")}


def endpoints(routes=None, prefix=""):
    """Every (method, path) on the real app, through FastAPI's nested included routers."""
    for route in main.app.routes if routes is None else routes:
        if isinstance(route, APIRoute):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                yield method, prefix + route.path
        elif hasattr(route, "include_context"):
            context = route.include_context
            yield from endpoints(context.included_router.routes, prefix + context.prefix)


def concrete(path: str) -> str:
    path = path.replace("/exchange/exports/{name}", "/exchange/exports/contacts")
    return re.sub(r"\{[^}]+\}", str(uuid.UUID(int=7)), path)


@pytest.fixture
def lookups(monkeypatch):
    seen = []

    class Conn:
        async def fetchrow(self, sql, *args):
            if "tank.personal_tokens" in sql:
                seen.append(sql)
                # A valid, unrevoked CLI credential for an ordinary member.
                return {"token_id": uuid.uuid4(), "user_id": "customer", "stale": False,
                        "trigger_signin_issuer": "https://auth.tervory.com"}
            raise AssertionError("no other database work past the corridor check")

        async def fetch(self, *_):
            return []

        async def fetchval(self, *_):
            return None

        async def execute(self, *_):
            return None

    @asynccontextmanager
    async def acquire():
        yield Conn()

    monkeypatch.setattr(command, "db", lambda: SimpleNamespace(acquire=acquire))
    monkeypatch.setattr(main, "box_region", lambda: "za")
    set_founders(monkeypatch, "founder")
    return seen


def test_corridor_list_matches_the_workspace_proxy_plus_founder_roster():
    source = open("workspace/lib/tank.ts").read()
    assert "GET: new RegExp(`^(tools|code-mcp-policy|code-merge|code-models|code-sessions|code-sessions/${id}|threads|threads/${id}(/events)?|tasks/${id}/receipts)$`)" in source
    assert "POST: new RegExp(`^(code-attachments|complete|threads|threads/${id}/(turn|actions|code-turn|code-stream)|cards/${id}|build)$`)" in source
    assert "PATCH: new RegExp(`^threads/${id}$`)" in source
    assert "PUT: /^code-(mcp-policy|merge)$/" in source
    routes = set(endpoints())
    assert CORRIDOR | WINDOW_CORRIDOR <= routes
    for method, path in CORRIDOR:
        assert pat.cli_route(SimpleNamespace(method=method, url=SimpleNamespace(path=concrete(path))))


@pytest.mark.asyncio
async def test_every_tank_route_outside_the_cli_corridor_refuses_a_cli_token(lookups):
    token = f"tv1.za.{TENANT.hex}." + "x" * 43
    transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
    checked = []
    async with httpx.AsyncClient(transport=transport, base_url="http://za.tervory.com") as client:
        for method, path in sorted(set(endpoints())):
            if (method, path) in CORRIDOR | WINDOW_CORRIDOR or (method, path) in DEVICE:
                continue
            before = len(lookups)
            response = await client.request(method, concrete(path), json={},
                                            headers={"Authorization": f"Bearer {token}"})
            assert len(lookups) == before, (method, path)
            # The token adds nothing: the answer is a refusal, or exactly what the same
            # request gets with no credential at all (public routes such as /health).
            anonymous = await client.request(method, concrete(path), json={})
            if response.status_code != anonymous.status_code:
                assert response.status_code in {401, 403, 404}, (method, path, response.status_code)
            assert token not in response.text
            checked.append((method, path))
    # Includes the routes that use command.identity outside the corridor.
    paths = {p for _, p in checked}
    for path in ("/v1/command/squads", "/v1/command/repo/file", "/v1/command/attachments/{attachment_id}",
                 "/v1/command/threads/{thread_id}/attachments", "/v1/command/builds/{build_id}/followups",
                 "/v1/personal-tokens", "/v1/personal-tokens/{token_id}"):
        assert path in paths, path
    assert len(checked) > 50


@pytest.mark.asyncio
async def test_corridor_routes_do_look_the_token_up(lookups):
    token = f"tv1.za.{TENANT.hex}." + "x" * 43
    transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://za.tervory.com") as client:
        response = await client.get("/v1/command/models", headers={"Authorization": f"Bearer {token}"})
    assert len(lookups) == 1
    assert response.status_code == 404  # a customer's token: the roster is founder-only


@pytest.mark.asyncio
async def test_each_explicit_window_user_route_authenticates_cli_audience(lookups):
    token = f"tv1.za.{TENANT.hex}." + "x" * 43
    transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://za.tervory.com") as client:
        for method, path in sorted(WINDOW_CORRIDOR):
            before = len(lookups)
            await client.request(method, concrete(path), json={}, headers={"Authorization": f"Bearer {token}"})
            assert len(lookups) == before + 1, (method, path)
