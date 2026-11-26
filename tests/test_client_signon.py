"""Exercise the real HTTP identity boundary, grant routes and disposable Postgres."""
import json
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

import client_signon
import command
from test_command import TENANT, OTHER

pytest_plugins = ("test_command",)
from trigger_signin_fakes import ORG, native_provider
from trigger_signin_guard import TriggerSigninMiddleware


@pytest_asyncio.fixture
async def signon(monkeypatch, command_pool, runtime):
    # The existing Command fixtures install the same isolated schema and native identity configuration.
    pool, environment = command_pool, runtime
    provider = native_provider(monkeypatch, {ORG: str(TENANT), "99999": str(OTHER)})
    version = json.loads((Path(__file__).parent / "fixtures/client_signon/terms.json").read_text())["version"]
    monkeypatch.setenv("CLIENT_SIGNON_TERMS_VERSION", version)
    monkeypatch.setattr(command, "db", lambda: pool)
    monkeypatch.setattr(client_signon, "db", lambda: pool)
    app = FastAPI()
    app.include_router(command.router)
    app.include_router(client_signon.router)
    app.add_middleware(TriggerSigninMiddleware)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                                 headers={"x-tank-key": environment.TANK_API_KEY}) as client:
        def native(subject="client", tenant=TENANT, role="org_admin", verified=True):
            provider.claims["email_verified"] = verified
            return provider.workspace_headers(subject, tenant, role)
        yield client, native, version


@pytest.mark.asyncio
async def test_activation_and_founder_controls(signon):
    client, native, version = signon
    path = "/v1/workspace/signon/products"
    customer, founder, other = native(), native("founder"), native(tenant=OTHER)
    choice = {"products": ["zinzan"], "terms_version": version, "accepted": True}

    catalogue = (await client.get(path, headers=customer)).json()["products"]
    assert catalogue[0]["agent"] == "zinzan"
    assert all(product["self_serve"] and not product["active"] for product in catalogue)
    for headers, body in [(native(verified=False), choice), (customer, {**choice, "accepted": False}),
                          (customer, {**choice, "terms_version": ""}), (native(role="member"), choice)]:
        assert (await client.post(path, headers=headers, json=body)).status_code == 403
    assert not any(p["active"] for p in (await client.get(path, headers=customer)).json()["products"])
    assert (await client.post(path, headers=customer, json=choice)).json() == {"active": ["zinzan"]}
    both = {**choice, "products": ["zinzan", "rig"]}
    assert (await client.post(path, headers=customer, json=both)).json() == {"active": ["rig", "zinzan"]}
    assert not any(p["active"] for p in (await client.get(path, headers=other)).json()["products"])
    grant = "/v1/command/squads/zinzan"
    assert (await client.put(grant, headers=customer, json={"enabled": False})).status_code == 403
    assert (await client.put(grant, headers=founder, json={"enabled": False})).json()["changed"]
    assert (await client.post(path, headers=customer, json=choice)).json()["detail"] == "signon.founder_revoked"
    assert (await client.put(path + "/zinzan", headers=founder, json={"self_serve": False})).status_code == 200
    assert (await client.post(path, headers=other, json=both)).json()["detail"] == "signon.invite_only"
    assert not any(p["active"] for p in (await client.get(path, headers=other)).json()["products"])
    assert (await client.put(grant, headers=founder, json={"enabled": True})).json()["changed"]
    hold = "/v1/workspace/signon/suspension"
    assert (await client.put(hold, headers=founder, json={"suspended": True})).status_code == 200
    assert (await client.post(path, headers=customer, json=both)).json()["detail"] == "signon.organisation_suspended"
    events = (await client.get("/v1/workspace/signon/events", headers=founder)).json()
    assert any(e["event"] == "product_choice" and e["products"] == ["rig", "zinzan"] and
               e["terms_version"] == version and e["actor"] == "client" and e["decision"] == "active"
               and e["happened_at"] for e in events)
