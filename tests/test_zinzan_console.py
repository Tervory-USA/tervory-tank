"""Zin.Zan console Dot analytics (Figma page 20, frame E): totals, grouping, tenant isolation.

A disposable PostgreSQL cluster holds the room's events table exactly as
tervory-zinzan video_events.PgEvents creates it (app.tenant_id RLS policy), read
through Tank's TenantPool as a role without BYPASSRLS.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

import command
import zinzan_console
from tenant_db import TenantPool, bind_tenant_endpoints, tenant_scope
import test_idempotency_replay as disposable_postgres

ROOT = Path(__file__).resolve().parents[1]
A = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
B = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
ROOM_TABLE = """CREATE SCHEMA IF NOT EXISTS agent_rig;
CREATE TABLE IF NOT EXISTS agent_rig.video_shop_events (
    tenant_id uuid NOT NULL, id uuid NOT NULL, video_id text NOT NULL, type text NOT NULL,
    moment text, sku text, at timestamptz NOT NULL, received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(tenant_id, id));
ALTER TABLE agent_rig.video_shop_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY video_shop_events_tenant ON agent_rig.video_shop_events
    USING (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)
    WITH CHECK (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid);"""
# The module-scoped throwaway Postgres server and DSN helper from the idempotency proof.
server_url = disposable_postgres.server_url
_dsn = disposable_postgres._dsn
ZERO = {"views": 0, "dots_shown": 0, "taps": 0, "adds_to_cart": 0, "checkouts": 0, "orders": 0,
        "first_tap_to_order_ms": None}


@pytest_asyncio.fixture
async def room(server_url):
    admin = await asyncpg.connect(server_url)
    name, role = "zinzan_" + uuid.uuid4().hex, "zinzan_tenant_" + uuid.uuid4().hex[:12]
    await admin.execute(f'CREATE DATABASE "{name}"')
    await admin.execute(f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS')
    owner = await asyncpg.connect(_dsn(server_url, name))
    pool = None
    try:
        pool = await asyncpg.create_pool(_dsn(server_url, name, role), min_size=1, max_size=2)
        yield SimpleNamespace(owner=owner, role=role, pool=TenantPool(pool))
    finally:
        if pool is not None:
            await pool.close()
        await owner.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.execute(f'DROP ROLE IF EXISTS "{role}"')
        await admin.close()


async def create_room_table(room):
    await room.owner.execute(ROOM_TABLE)
    await room.owner.execute(f'GRANT USAGE ON SCHEMA agent_rig TO "{room.role}"')
    await room.owner.execute(f'GRANT SELECT ON agent_rig.video_shop_events TO "{room.role}"')


async def add(room, tenant, video, kind, sku=None, count=1):
    # The owner writes as the room does, with the tenant set for the RLS check.
    async with room.owner.transaction():
        await room.owner.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
        for _ in range(count):
            await room.owner.execute("""INSERT INTO agent_rig.video_shop_events(tenant_id,id,video_id,type,moment,sku,at)
                VALUES($1,$2,$3,$4,NULL,$5,now())""", tenant, uuid.uuid4(), video, kind, sku)


def client(room, actor):
    app = FastAPI()
    app.include_router(zinzan_console.build_router(SimpleNamespace(pool=lambda: room.pool)))
    app.dependency_overrides[command.identity] = lambda: actor
    bind_tenant_endpoints(app)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank")


def actor(tenant):
    return command.Actor(tenant, "user-" + str(tenant)[-2:], False)


@pytest.mark.asyncio
async def test_starts_at_zero_before_the_room_has_any_events(room):
    async with client(room, actor(A)) as http:
        for by in ("video", "product"):
            response = await http.get("/v1/access/zinzan/analytics", params={"by": by})
            assert response.status_code == 200
            assert response.headers["cache-control"] == "private, no-store"
            assert response.json() == {"by": by, "totals": ZERO, "rows": []}
    await create_room_table(room)
    async with client(room, actor(A)) as http:
        assert (await http.get("/v1/access/zinzan/analytics")).json() == {"by": "video", "totals": ZERO, "rows": []}


@pytest.mark.asyncio
async def test_totals_per_video_and_per_product(room):
    await create_room_table(room)
    await add(room, A, "draft-one", "video_view", count=3)
    await add(room, A, "draft-one", "dot_shown", "SKU-1", count=4)
    await add(room, A, "draft-one", "dot_tap", "SKU-1", count=2)
    await add(room, A, "draft-one", "add_to_cart", "SKU-1")
    await add(room, A, "draft-two", "video_view")
    await add(room, A, "draft-two", "dot_tap", "SKU-2")
    await add(room, A, "draft-two", "checkout_started", None)
    async with client(room, actor(A)) as http:
        videos = (await http.get("/v1/access/zinzan/analytics", params={"by": "video"})).json()
        products = (await http.get("/v1/access/zinzan/analytics", params={"by": "product"})).json()
    totals = {**ZERO, "views": 4, "dots_shown": 4, "taps": 3, "adds_to_cart": 1, "checkouts": 1}
    assert videos["totals"] == totals and products["totals"] == totals
    assert videos["rows"] == [
        {"key": "draft-one", **ZERO, "views": 3, "dots_shown": 4, "taps": 2, "adds_to_cart": 1},
        {"key": "draft-two", **ZERO, "views": 1, "taps": 1, "checkouts": 1},
    ]
    # A checkout from the product list has no SKU and belongs to no product row.
    assert products["rows"] == [
        {"key": "SKU-1", **ZERO, "dots_shown": 4, "taps": 2, "adds_to_cart": 1},
        {"key": "SKU-2", **ZERO, "taps": 1},
    ]


@pytest.mark.asyncio
async def test_each_tenant_sees_only_its_own_events(room):
    await create_room_table(room)
    await add(room, A, "draft-a", "video_view", count=5)
    await add(room, B, "draft-b", "video_view", count=2)
    async with client(room, actor(A)) as http:
        mine = (await http.get("/v1/access/zinzan/analytics")).json()
    async with client(room, actor(B)) as http:
        theirs = (await http.get("/v1/access/zinzan/analytics")).json()
    assert mine["totals"]["views"] == 5 and [row["key"] for row in mine["rows"]] == ["draft-a"]
    assert theirs["totals"]["views"] == 2 and [row["key"] for row in theirs["rows"]] == ["draft-b"]
    # The policy, not only the WHERE clause, keeps tenants apart.
    with tenant_scope(B):
        assert await room.pool.raw.fetchval("SELECT count(*) FROM agent_rig.video_shop_events") == 0
        async with room.pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM agent_rig.video_shop_events WHERE tenant_id=$1", A) == 0
    with tenant_scope(None):
        async with room.pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM agent_rig.video_shop_events") == 0


@pytest.mark.asyncio
async def test_unknown_grouping_is_refused(room):
    async with client(room, actor(A)) as http:
        assert (await http.get("/v1/access/zinzan/analytics", params={"by": "buyer"})).status_code == 422


@pytest.mark.asyncio
async def test_workspace_identity_is_required(monkeypatch):
    monkeypatch.setitem(sys.modules, "main", SimpleNamespace(TANK_API_KEY="placeholder-key"))
    app = FastAPI()
    app.include_router(zinzan_console.build_router(SimpleNamespace(pool=lambda: None)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank") as http:
        response = await http.get("/v1/access/zinzan/analytics", headers={"x-tervory-tenant": str(A)})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_dealer_no_reply_time_is_each_tenants_own(room):
    schema = (ROOT / "tank/schema.sql").read_text()
    await room.owner.execute(schema)
    await room.owner.execute("ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY")
    await room.owner.execute(schema)  # Joins the tenant-RLS rollout, as the other tenant tables do.
    assert await room.owner.fetchval(
        "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid='tank.zinzan_settings'::regclass")
    await room.owner.execute(f'GRANT USAGE ON SCHEMA tank TO "{room.role}"')
    await room.owner.execute(f'GRANT SELECT,INSERT,UPDATE ON tank.zinzan_settings TO "{room.role}"')
    async with client(room, actor(A)) as http:
        assert (await http.get("/v1/access/zinzan/settings")).json() == {"no_reply_hours": 48, "set": False}
        saved = await http.post("/v1/access/zinzan/settings", json={"no_reply_hours": 72})
        assert saved.status_code == 200 and saved.json() == {"no_reply_hours": 72, "set": True}
        assert (await http.get("/v1/access/zinzan/settings")).json() == {"no_reply_hours": 72, "set": True}
        for bad in ({"no_reply_hours": 0}, {"no_reply_hours": 721}, {"no_reply_hours": 72, "tenant_id": str(B)}, {}):
            assert (await http.post("/v1/access/zinzan/settings", json=bad)).status_code == 422, bad
    async with client(room, actor(B)) as http:
        assert (await http.get("/v1/access/zinzan/settings")).json() == {"no_reply_hours": 48, "set": False}
        assert (await http.post("/v1/access/zinzan/settings", json={"no_reply_hours": 6})).json()["no_reply_hours"] == 6
    async with client(room, actor(A)) as http:
        assert (await http.get("/v1/access/zinzan/settings")).json() == {"no_reply_hours": 72, "set": True}
    with tenant_scope(None):
        async with room.pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM tank.zinzan_settings") == 0
    with tenant_scope(B):
        async with room.pool.acquire() as conn:
            assert await conn.fetchval("SELECT no_reply_hours FROM tank.zinzan_settings WHERE tenant_id=$1", A) is None
            assert await conn.execute("UPDATE tank.zinzan_settings SET no_reply_hours=1 WHERE tenant_id=$1", A) == "UPDATE 0"


@pytest.mark.asyncio
async def test_console_link_is_a_one_use_edge_assertion_for_admins(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from command_tools._user_assertion import verify_assertion

    monkeypatch.setenv("TANK_KEY_RIG", "rig-placeholder")
    monkeypatch.delenv("ZINZAN_CONSOLE_ORIGIN", raising=False)
    app = FastAPI()
    app.include_router(zinzan_console.build_router(SimpleNamespace(pool=lambda: None)))
    member, admin = actor(A), command.Actor(A, "admin-user", False, tenant_admin=True)
    for who, status in ((member, 403), (admin, 200)):
        app.dependency_overrides[command.identity] = lambda who=who: who
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank") as http:
            response = await http.post("/v1/access/zinzan/console-link")
        assert response.status_code == status
    body = response.json()
    url = urlsplit(body["url"])
    assert (url.scheme, url.netloc, url.path, url.query) == ("https", "zinzan.tervory.com", "/console", "")
    assert response.headers["cache-control"] == "private, no-store" and body["expires_in"] == 60
    fragment = parse_qs(url.fragment)
    seen = set()

    async def once(tenant, nonce, expires):
        fresh = nonce not in seen
        seen.add(nonce)
        return fresh

    user = await verify_assertion(fragment["a"][0], key="rig-placeholder", product="rig", tenant_id=fragment["t"][0],
                                  method="POST", target="/v1/zinzan/console/session", body=b"", consume_nonce=once)
    assert (user.tenant_id, user.user_id, user.role) == (str(A), "admin-user", "admin")
    with pytest.raises(PermissionError):
        await verify_assertion(fragment["a"][0], key="rig-placeholder", product="rig", tenant_id=fragment["t"][0],
                               method="POST", target="/v1/zinzan/console/session", body=b"", consume_nonce=once)
    monkeypatch.setenv("ZINZAN_CONSOLE_ORIGIN", "http://zinzan.test")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank") as http:
        assert (await http.post("/v1/access/zinzan/console-link")).status_code == 503


class FakeVault:
    """tank.vault_items for one test: the row the claim route reads and writes."""

    def __init__(self):
        self.rows = {}

    def acquire(self):
        vault = self

        class Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def fetchval(self, sql, tenant, name, *rest):
                if sql.startswith("SELECT"):
                    return vault.rows.get((tenant, name))
                return vault.rows.setdefault((tenant, name), rest[1])

        return Conn()


@pytest.mark.asyncio
async def test_shopify_claim_keeps_store_keys_in_rig_vault_and_signs_the_edge_call(monkeypatch):
    import base64
    import json
    from command_tools._user_assertion import verify_assertion

    monkeypatch.setenv("TANK_KEY_RIG", "rig-placeholder")
    monkeypatch.setenv("TANK_VAULT_KEY", base64.b64encode(b"k" * 32, altchars=b"-_").decode())
    monkeypatch.delenv("ZINZAN_CONSOLE_ORIGIN", raising=False)
    store, sent, answers = FakeVault(), [], [200, 200, 403, 409]

    async def edge(request: httpx.Request):
        sent.append(request)
        return httpx.Response(answers[len(sent) - 1], json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(edge), **kw))
    app = FastAPI()
    app.include_router(zinzan_console.build_router(SimpleNamespace(pool=lambda: store)))
    claim = {"shop": "fixture-shop.myshopify.com", "claim": "c" * 43}

    async def post(who, body=claim):
        app.dependency_overrides[command.identity] = lambda: who
        async with real(transport=httpx.ASGITransport(app=app), base_url="http://tank") as http:
            return await http.post("/v1/access/zinzan/shopify/claim", json=body)

    assert (await post(actor(A))).status_code == 403 and not sent
    admin = command.Actor(A, "admin-user", False, tenant_admin=True)
    assert (await post(admin, {**claim, "shop": "evil.example.com"})).status_code == 422 and not sent
    first = await post(admin)
    assert first.status_code == 200 and first.json() == {"connected": True, "shop": claim["shop"]}
    assert (await post(admin)).status_code == 200
    one, two = sent
    assert str(one.url) == "https://zinzan.tervory.com/v1/zinzan/admin/shopify/claim" and one.method == "PUT"
    body = json.loads(one.content)
    assert set(body) == {"shop", "claim", "publishable_key"} and body["publishable_key"].startswith("rk_pub_")
    admin_key = one.headers["x-rig-key"]
    assert admin_key.startswith("rk_admin_") and one.headers["x-tervory-tenant"] == str(A)
    # The same keys on every claim: the edge only accepts the admin key it already holds.
    assert two.headers["x-rig-key"] == admin_key and json.loads(two.content) == body
    assert list(store.rows) == [(A, "zinzan_store_keys")] and admin_key not in store.rows[(A, "zinzan_store_keys")]

    async def once(tenant, nonce, expires):
        return True

    user = await verify_assertion(one.headers["x-tervory-user-assertion"], key="rig-placeholder", product="rig",
                                  tenant_id=str(A), method="PUT", target="/v1/zinzan/admin/shopify/claim",
                                  body=one.content, consume_nonce=once)
    assert user.role == "admin"
    assert (await post(admin)).status_code == 410
    assert (await post(admin)).status_code == 409
