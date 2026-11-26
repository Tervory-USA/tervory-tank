from contextlib import asynccontextmanager
import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from fastapi import FastAPI
import jwt
import httpx
import pytest
import pytest_asyncio
import yaml

import test_command
from tenant_db import TenantPool
import trigger_crm
import trigger_customer_widget as widget
from trigger_customer_config import ISSUER, WORDING_KEYS, key_digest
from trigger_signin_fakes import Provider

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = json.loads((ROOT / "tests/fixtures/trigger_customer/clients.json").read_text())
FIRST, SECOND = CLIENTS
SITE = CLIENTS[FIRST]["origins"][0]
TENANT = UUID(CLIENTS[FIRST]["tenant_id"])
PATH = "/v1/customer-widget/"
command_pool = test_command.command_pool


@pytest_asyncio.fixture
async def api():
    app = FastAPI()
    app.include_router(widget.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as client:
        yield client


@pytest.fixture
def settings(monkeypatch):
    monkeypatch.setenv("TRIGGER_CUSTOMER_WIDGET_CLIENTS", json.dumps({key_digest(k): v for k, v in CLIENTS.items()}))
    monkeypatch.setenv("TRIGGER_CUSTOMER_WIDGET_WORDING", json.dumps({str(TENANT): {k: k for k in WORDING_KEYS}}))


@pytest.fixture
def provider(monkeypatch):
    issuer = Provider()
    issuer.claims.update(iss=ISSUER, aud=CLIENTS[FIRST]["client_id"], auth_time=issuer.claims["iat"])
    monkeypatch.setattr(widget, "JWKS", jwt.PyJWKClient(ISSUER + "/oauth/v2/keys"))
    monkeypatch.setattr(widget.JWKS, "fetch_data", lambda: {"keys": issuer.keys})
    return issuer


@pytest.mark.asyncio
async def test_no_settings_never_start_pool_or_reach_database_or_crm(api, monkeypatch):
    import main
    for name in (ROOT / ".env.example").read_text().splitlines():
        if name.startswith("TRIGGER_CUSTOMER_"):
            monkeypatch.delenv(name.split("=")[0], raising=False)
    def unexpected(*args, **kwargs):
        pytest.fail("Disabled customer widget accessed an external service")
    monkeypatch.setattr(main, "pool", unexpected)
    monkeypatch.setattr(widget, "verified", unexpected)
    monkeypatch.setattr(trigger_crm, "sync_customer_contact", unexpected)
    for op in ["config", "session", "consent", "withdraw"]:
        result = await api.request("GET" if op == "config" else "POST", PATH + FIRST + "/" + op)
        assert result.status_code == 503 and "not configured" in result.json()["detail"]
    compose = yaml.safe_load((ROOT / "ops/trigger-signin/compose.customers.yml").read_text())
    assert all(s["profiles"] == ["customers"] for s in compose["services"].values())
    for path in ("docker-compose.yml", "docker-compose.za.yml", "ops/trigger-signin/docker-compose.yml",
                 "ops/servers/docker-compose.production.yml"):
        assert "compose.customers.yml" not in (ROOT / path).read_text()
    staff = yaml.safe_load((ROOT / "ops/trigger-signin/docker-compose.yml").read_text())
    assert set(compose["services"]).isdisjoint(staff["services"])
    assert all("name" not in mount for mount in compose["volumes"].values())


@pytest.mark.asyncio
async def test_exact_origins_and_required_wording(api, settings, monkeypatch):
    for origin in CLIENTS[FIRST]["origins"]:
        config = await api.get(PATH + FIRST + "/config", headers={"Origin": origin})
        assert config.status_code == 200 and config.headers["Access-Control-Allow-Origin"] == origin
    for origin in [None, "null", SITE + ".foreign.invalid", SITE + ":443", CLIENTS[SECOND]["origins"][0]]:
        assert (await api.get(PATH + FIRST + "/config", headers={"Origin": origin} if origin else {})).status_code == 403
    for missing in WORDING_KEYS:
        monkeypatch.setenv("TRIGGER_CUSTOMER_WIDGET_WORDING", json.dumps({str(TENANT): {k: k for k in WORDING_KEYS if k != missing}}))
        response = await api.get(PATH + FIRST + "/config", headers={"Origin": SITE})
        assert response.json()["wording"] == {}
        assert (await api.post(PATH + FIRST + "/consent", headers={"Origin": SITE})).status_code == 503


@pytest.mark.asyncio
async def test_customer_token_bound_to_issuer_audience_and_organisation(api, settings, provider):
    def headers(token, origin=SITE):
        return {"Origin": origin, "Authorization": "Bearer " + token}
    for token in [Provider().token(), provider.token(exp=0), provider.token(iss="https://auth.tervory.com"),
                  provider.token(aud=CLIENTS[SECOND]["client_id"]), provider.token(azp=CLIENTS[SECOND]["client_id"]),
                  provider.token(**{widget.ORG_CLAIM: CLIENTS[SECOND]["organization_id"]})]:
        assert (await api.post(PATH + FIRST + "/session", headers=headers(token), json={})).status_code == 401
    assert (await api.post(PATH + SECOND + "/session", headers=headers(provider.token(), CLIENTS[SECOND]["origins"][0]),
                           json={})).status_code == 401


async def enable_customer_rls(pool):
    # Existing installations enable RLS on command_threads during their rollout.
    # Reapplying the production schema must extend that rollout to the widget.
    await pool.execute("ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY")
    await pool.execute((ROOT / "tank/schema.sql").read_text())


@pytest_asyncio.fixture
async def customer_role_pool(command_pool):
    role = "customer_widget_" + uuid4().hex
    await command_pool.execute(f"CREATE ROLE {role}")
    try:
        await command_pool.execute(f"GRANT USAGE ON SCHEMA tank TO {role}")
        await command_pool.execute(f"GRANT SELECT, INSERT, UPDATE ON tank.customer_signins, "
                                   f"tank.customer_login_events, tank.customer_consent_events TO {role}")

        class RestrictedPool:
            @asynccontextmanager
            async def acquire(self):
                async with command_pool.acquire() as conn, conn.transaction():
                    await conn.execute(f"SET LOCAL ROLE {role}")
                    yield conn

        yield TenantPool(RestrictedPool())
    finally:
        await command_pool.execute(f"DROP OWNED BY {role}")
        await command_pool.execute(f"DROP ROLE {role}")


@pytest.mark.asyncio
async def test_consent_lifecycle_and_audit(api, settings, provider, command_pool, customer_role_pool, monkeypatch):
    import main
    monkeypatch.setattr(main, "pool", lambda: customer_role_pool)
    monkeypatch.setattr(main, "box_region", lambda: "us-east")
    for client in CLIENTS.values():
        await command_pool.execute("INSERT INTO tank.tenants VALUES ($1,'us-east','test',now())", UUID(client["tenant_id"]))
    monkeypatch.setenv("TRIGGER_CUSTOMER_CRM_ENABLED", "1")
    monkeypatch.setattr(trigger_crm, "binding", lambda actor: ("http://crm.invalid", "", str(actor.tenant_id)))
    contacts = {}
    async def receive(tenant, subject, claims):
        # Separate checkout observes the already committed audit at the instant of the write.
        assert await command_pool.fetchval("SELECT count(*) FROM tank.customer_consent_events WHERE tenant_id=$1 AND choice='yes'", tenant)
        contacts[tenant, subject] = claims
    sync = AsyncMock(side_effect=receive)
    monkeypatch.setattr(trigger_crm, "sync_customer_contact", sync)
    headers = {"Origin": SITE, "Authorization": "Bearer " + provider.token(), "User-Agent": "widget-test"}
    async def send(op, body):
        return await api.post(PATH + FIRST + "/" + op, headers=headers, json=body)
    yes = {"consent": True, "consent_version": "consent_version"}
    assert (await send("session", {})).status_code == 503
    assert (await send("consent", yes)).status_code == 503
    assert await command_pool.fetchval("SELECT count(*) FROM tank.customer_signins") == 0
    sync.assert_not_awaited()
    await enable_customer_rls(command_pool)
    assert (await send("session", {})).json() == {"choice": None}
    sync.assert_not_awaited()
    assert (await send("consent", {**yes, "tenant_id": CLIENTS[SECOND]["tenant_id"]})).status_code == 422
    assert (await send("consent", {**yes, "time": "browser"})).status_code == 422
    assert (await send("consent", {**yes, "consent_version": "obsolete"})).status_code == 409
    start = await command_pool.fetchval("SELECT clock_timestamp()")
    assert (await send("consent", {**yes, "consent": False})).json() == {"choice": "no"}
    assert (await send("session", {})).json() == {"choice": "no"}
    sync.assert_not_awaited()
    assert (await send("consent", yes)).json() == {"choice": "yes"}
    assert (await send("consent", {**yes, "marketing": True})).json() == {"choice": "yes"}
    assert sync.await_count == 2 and len(contacts) == 1
    assert (await send("withdraw", {})).json() == {"choice": "withdrawn"}
    assert (await send("session", {})).json() == {"choice": "withdrawn"}
    assert (await send("withdraw", {})).json() == {"choice": "withdrawn"}
    assert (await send("consent", yes)).status_code == 409
    assert sync.await_count == 2
    records = await command_pool.fetch("SELECT * FROM tank.customer_consent_events ORDER BY decided_at")
    assert [r["choice"] for r in records] == ["no", "yes", "yes", "withdrawn"]
    assert [r["marketing"] for r in records] == [False, False, True, False]
    end = await command_pool.fetchval("SELECT clock_timestamp()")
    for row in records:
        assert start <= row["decided_at"] <= end
        assert row["tenant_id"] == TENANT and row["user_id"] == "customer:" + provider.claims["sub"]
        assert row["consent_version"] == yes["consent_version"] and row["user_agent"] == headers["User-Agent"]
        assert row["ip_class"] == "private"
    assert await command_pool.fetchval("SELECT count(*) FROM tank.customer_login_events") == 1
    from case_study_sources import trigger
    from case_study_templates import empty_figures
    from datetime import timedelta
    for item, expected in ((CLIENTS[FIRST], 1), (CLIENTS[SECOND], 0)):
        figures = empty_figures("trigger", start.date(), end.date())
        await trigger(command_pool, UUID(item["tenant_id"]), "us-east", start-timedelta(days=1), end, figures)
        counts = [figures[k] for k in ("trigger.customer_signups", "trigger.customer_signins", "trigger.customer_contacts_created")]
        assert [row["value"] for row in counts] == [expected] * 3
        assert all(set(row) == {"id","unit","type","value","source","status"} for row in counts)


@pytest.mark.asyncio
async def test_rls_refuses_another_clients_reads_and_writes(command_pool):
    import asyncpg
    await enable_customer_rls(command_pool)
    for item in CLIENTS.values():
        tenant = UUID(item["tenant_id"])
        await command_pool.execute("INSERT INTO tank.tenants VALUES ($1,'us-east','test',now())", tenant)
        await command_pool.execute("INSERT INTO tank.customer_signins(tenant_id,user_id,region) VALUES($1,'customer:test','us-east')", tenant)
    async with command_pool.acquire() as conn, conn.transaction():
        # Exercise FORCE RLS as an unprivileged login, including on a direct SQL write.
        role = "customer_rls_" + uuid4().hex
        await conn.execute(f"CREATE ROLE {role}")
        await conn.execute(f"GRANT USAGE ON SCHEMA tank TO {role}")
        await conn.execute(f"GRANT SELECT, INSERT, UPDATE ON tank.customer_signins,tank.customer_consent_events,tank.customer_login_events TO {role}")
        await conn.execute(f"SET LOCAL ROLE {role}")
        await conn.execute("SELECT set_config('app.tenant_id',$1,true)", str(TENANT))
        assert await conn.fetchval("SELECT count(*) FROM tank.customer_signins") == 1
        assert await conn.fetchval("SELECT tenant_id FROM tank.customer_signins") == TENANT
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with conn.transaction():
                await conn.execute("""INSERT INTO tank.customer_consent_events
                    (tenant_id,user_id,choice,consent_version,marketing,ip_class,user_agent)
                    VALUES($1,'customer:test','yes','test',false,'private','test')""", UUID(CLIENTS[SECOND]["tenant_id"]))
        await conn.execute("RESET ROLE")
        await conn.execute(f"DROP OWNED BY {role}")
        await conn.execute(f"DROP ROLE {role}")


def test_customer_provision_keeps_organisation_assets_and_callback_origins_scoped(tmp_path, monkeypatch):
    import importlib
    monkeypatch.syspath_prepend(str(ROOT / "ops/trigger-signin"))
    setup = importlib.import_module("customer_setup")
    from unittest.mock import Mock
    home = tmp_path / str(TENANT)
    home.mkdir()
    # The source tree already ships logo and font assets. The upload must
    # preserve the exact file bytes chosen by the organisation.
    logo = (ROOT / "workspace/public/brand/tervory-logo.png").read_bytes()
    font = (ROOT / "workspace/app/fonts/Inter-latin.woff2").read_bytes()
    (home / "original.png").write_bytes(logo)
    (home / "original.woff2").write_bytes(font)
    monkeypatch.setenv("TRIGGER_CUSTOMER_LOKD_ORIGINS", json.dumps({
        "production": [SITE], "test": [CLIENTS[FIRST]["origins"][1]]}))
    org = CLIENTS[FIRST]["organization_id"]
    monkeypatch.setattr(setup, "reserved_organisation", lambda api, tenant, issuer, ledger: org)
    apps = []
    uploads = []
    def native(method, path, *, headers, json=None, files=None):
        assert headers == {"x-zitadel-orgid": org}
        if path.endswith("/orgs/me"):
            return {"org": {"name": "Client"}}
        if path.endswith("/_preview"):
            return {"policy": {"isDefault": not bool(apps)}}
        if files:
            uploads.append((path, files["file"][1]))
        if path.endswith("/projects/_search"):
            return {"result": [{"id": "project", "details": {"resourceOwner": org}}]}
        if path.endswith("/apps/_search"):
            return {"result": apps}
        if path.endswith("/apps/oidc"):
            apps.append({"oidcConfig": {**json, "clientId": "widget-1"}})
            return {"clientId": "widget-1"}
        return {}
    spec = {"name": "Client", "origins_setting": "TRIGGER_CUSTOMER_LOKD_ORIGINS",
            "colours": {k: "#ffffff" for k in ("primaryColor", "backgroundColor", "fontColor")},
            "logo": {"file": "original.png", "mime": "image/png"},
            "font": {"file": "original.woff2", "mime": "font/woff2"}}
    api = Mock(request=native)
    for _ in range(2):
        assert setup.configure_client(api, tmp_path, str(TENANT), spec, brand_root=tmp_path) == CLIENTS[FIRST]
    assert len(apps) == 1
    app = apps[0]["oidcConfig"]
    assert app["authMethodType"] == "OIDC_AUTH_METHOD_TYPE_NONE"
    assert app["grantTypes"] == ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"]
    assert app["redirectUris"] == [origin + "/" for origin in CLIENTS[FIRST]["origins"]]
    assert len(uploads) == 5
    assert all(data == (font if path.endswith("/font") else logo) for path, data in uploads)
