"""Workspace bootstrap exemptions at the outer Tank request boundary."""
import sys
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request

import request_identity

SERVICE_CALLS = (
    ("GET", "/v1/trigger-signin/config"),
    ("POST", "/v1/mobile/session/exchange"),
    ("POST", "/v1/mobile/session/resolve"),
    ("POST", "/v1/workspace/registration"),
)


@pytest.fixture
def boundary(monkeypatch):
    monkeypatch.setenv("TANK_REQUIRE_ASSERTION", "true")
    monkeypatch.setenv("TANK_KEY_RIG", "fixture-room")
    monkeypatch.setitem(sys.modules, "main", SimpleNamespace(TANK_API_KEY="fixture-workspace"))
    app = FastAPI()
    app.add_middleware(request_identity.AssertionMiddleware)

    async def endpoint(request: Request):
        assert request_identity.accepted.get() is None
        assert not hasattr(request.state, "tank_signed_actor")
        return {"body": (await request.body()).decode()}

    for method, path in SERVICE_CALLS:
        app.add_api_route(path, endpoint, methods=[method])
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://offline")


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", SERVICE_CALLS)
async def test_service_only_boundary(boundary, method, path):
    master = {"X-Tank-Key": "fixture-workspace"}
    body = b'{"code":"fixture"}' if method == "POST" else b""
    async with boundary as client:
        response = await client.request(method, path, headers=master, content=body)
        assert response.status_code == 200
        assert response.json() == {"body": body.decode()}
        for name in ("x-tervory-user", "x-tervory-admin", "x-tervory-role", "x-tervory-tenant",
                     "x-tenant-id", "x-tervory-user-assertion", "x-mobile-session", "x-trigger-signin-token"):
            for value in ("planted", ""):
                response = await client.request(method, path, headers=master | {name: value})
                assert response.status_code == 403, name
        for name in ("tenant", "tenant_id", "tenantId"):
            assert (await client.request(method, path, headers=master, params={name: ""})).status_code == 403
            assert (await client.request(method, path, headers=master, json={"items": [{name: None}]})).status_code == 403
        assert (await client.request(method, path, headers=master, content=b'{"a":{"tenant":"a"},"a":0}')).status_code == 403
        assert (await client.request(method, path, headers={"X-Tank-Key": "fixture-room"})).status_code == 401
        assert (await client.post("/v1/mobile/handshake", headers=master)).status_code == 401
        assert (await client.request("PUT", path, headers=master)).status_code == 401
        assert (await client.request(method, path + "/child", headers=master)).status_code == 401
        assert (await client.request(method, path + "/", headers=master)).status_code == 401
        assert (await client.request(method, path.replace("/v1/", "/%761/"), headers=master)).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("role,listed,allowed", [
    ("founder", True, True),
    ("founder", False, False),
    ("member", True, False),
    ("org:admin", True, False),
])
async def test_gold_founder_access_needs_registry_and_signed_role(monkeypatch, role, listed, allowed):
    from uuid import UUID
    from fastapi import HTTPException
    from command_tools._user_assertion import SignedUser
    from gold import require_reviewer
    from trigger_signin_fakes import set_founders

    tenant = UUID(int=1)
    monkeypatch.setenv("TANK_API_KEY", "fixture-workspace")
    monkeypatch.setenv("TANK_REQUIRE_ASSERTION", "true")
    set_founders(monkeypatch, "subject" if listed else "another")
    token = request_identity.accepted.set(SignedUser(str(tenant), "subject", role))
    try:
        if allowed:
            reviewer = await require_reviewer("fixture-workspace", "subject", tenant, "org:admin")
            assert reviewer.founder
        else:
            with pytest.raises(HTTPException) as refused:
                await require_reviewer("fixture-workspace", "subject", tenant, "org:admin")
            assert refused.value.status_code == 404
    finally:
        request_identity.accepted.reset(token)
