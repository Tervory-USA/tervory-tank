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
    roster = (await client.get("/v1/command/squads?catalogue=true", headers=founder)).json()
    assert {entry["agent"] for entry in roster} == command.SQUADS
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


@pytest.mark.asyncio
async def test_store_status_requires_grant_and_reads_own_receipt(signon, command_pool, monkeypatch):
    import access
    import uuid
    client, native, version = signon
    fixture = json.loads((Path(__file__).parent / "fixtures/client_signon/store.json").read_text())
    store = fixture["site"]

    async def saved(actor, operation, data):
        assert operation == "commerce-connect" and data == {}
        return {"platform": fixture["platform"], "site": store}

    monkeypatch.setattr(access, "rig_request", saved)
    path = "/v1/workspace/signon/store-status"
    assert (await client.get(path, headers=native())).status_code == 403
    choice = {"products": ["zinzan"], "accepted": True, "terms_version": version}
    for tenant, receipt in [(TENANT, fixture["accepted"]), (OTHER, fixture["rejected"])]:
        assert (await client.post("/v1/workspace/signon/products", headers=native(tenant=tenant), json=choice)).is_success
        await command_pool.execute("""INSERT INTO tank.access_feed_batches(tenant_id,id,distributor,site,source,row_count,rig_summary)
            VALUES($1,$2,$3,$4,$3,$5,$6::jsonb)""", tenant, uuid.uuid4(), fixture["source"], store,
            receipt["added"] + receipt["updated"], json.dumps(receipt))
    for tenant, receipt, status in [(TENANT, fixture["accepted"], "done"), (OTHER, fixture["rejected"], "needs_attention")]:
        reply = await client.get(path, headers=native(tenant=tenant))
        assert reply.json() == {"store": store, "catalogue": status, "connection": "connected", "counts": receipt}
    assert (await client.get(path, headers=native(role="member"))).status_code == 403


@pytest.mark.asyncio
async def test_registration_storage_after_rls_rollout(command_pool):
    import signon_registration as registration
    fixture = json.loads((Path(__file__).parent / "fixtures/client_signon/registration.json").read_text())
    key = fixture["policy"]["CLIENT_SIGNON_RATE_KEY"].encode()
    contact = registration.Contact(**fixture["admin"])
    import ipaddress
    owner = await registration.reserve(command_pool, key, contact, ipaddress.ip_address(fixture["addresses"][0]), (2, 3, 300))
    schema = (Path(__file__).resolve().parents[1] / "tank/schema.sql").read_text()
    async with command_pool.acquire() as conn, conn.transaction():
        await conn.execute("ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY")
        await conn.execute(schema)
        await conn.execute("CREATE ROLE signon_isolation_fixture NOLOGIN NOBYPASSRLS")
        await conn.execute("GRANT USAGE ON SCHEMA tank TO signon_isolation_fixture")
        await conn.execute("GRANT SELECT ON tank.signon_attempts,tank.signon_registrations TO signon_isolation_fixture")
        await conn.execute("SET LOCAL ROLE signon_isolation_fixture")
        for tenant, reservations, buckets in [(OTHER, 0, 0), (owner["workspace_id"], 1, 0), (registration.PLATFORM, 1, 3)]:
            await conn.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
            assert await conn.fetchval("SELECT count(*) FROM tank.signon_registrations") == reservations
            assert await conn.fetchval("SELECT count(*) FROM tank.signon_attempts") == buckets
        await conn.execute("RESET ROLE")
        await conn.execute("REVOKE ALL ON tank.signon_attempts,tank.signon_registrations FROM signon_isolation_fixture")
        await conn.execute("REVOKE USAGE ON SCHEMA tank FROM signon_isolation_fixture")
        await conn.execute("DROP ROLE signon_isolation_fixture")


@pytest.mark.asyncio
async def test_profile_answers_switch_on_matching_plugins(signon, command_pool):
    client, native, version = signon
    path = "/v1/workspace/signon/profile"
    customer, founder, other = native(), native("founder"), native(tenant=OTHER)
    answers = {"ships_across_states": True, "sells_regulated": False, "store_checkout_charges_tax": True}
    assert (await client.put(path, headers=native(role="member"), json=answers)).status_code == 403
    assert (await client.put(path, headers=customer, json={**answers, "ships_across_states": "yes"})).status_code == 422
    assert (await client.put(path, headers=customer, json={**answers, "group_owned": True})).status_code == 422
    choice = {"products": ["rig"], "terms_version": version, "accepted": True}
    assert (await client.post("/v1/workspace/signon/products", headers=customer, json=choice)).is_success
    installs = "SELECT count(*) FROM tank.plugin_installs WHERE tenant_id=$1 AND plugin_id='tax-across-states'"
    # A client site stops at add to cart: its checkout handles tax, so the tax plugin never installs.
    client_site = (await client.put(path, headers=customer, json=answers)).json()
    assert client_site["installed"] == [] and client_site["waiting"] == []
    group = "/v1/workspace/signon/group-site"
    assert (await client.put(group, headers=customer, json={"group_owned": True})).status_code == 403
    # On a group site the plugin waits until the skill is approved, then installs.
    marked = (await client.put(group, headers=founder, json={"group_owned": True})).json()
    assert marked["group_owned"] and marked["waiting"] == [{"name": "tax-across-states", "version": "1.0.0"}]
    await command_pool.execute("INSERT INTO tank.skills(id,version,agent,state) VALUES('tax.sales_use','1.0.0','tank','approved') "
                               "ON CONFLICT DO NOTHING")
    second = (await client.put(path, headers=customer, json=answers)).json()
    assert second["installed"] == [{"name": "tax-across-states", "version": "1.0.0"}] and second["waiting"] == []
    assert await command_pool.fetchval(installs, TENANT) == 1 and await command_pool.fetchval(installs, OTHER) == 0
    # Saying no later keeps the install: removal is always an explicit plugins.remove.
    off = (await client.put(path, headers=customer, json={**answers, "ships_across_states": False})).json()
    assert off["installed"] == [] and await command_pool.fetchval(installs, TENANT) == 1
    assert (await client.get(path, headers=customer)).json() == {**answers, "ships_across_states": False, "group_owned": True}
    assert (await client.get(path, headers=other)).json() == {
        "ships_across_states": False, "sells_regulated": False, "store_checkout_charges_tax": False, "group_owned": False}
