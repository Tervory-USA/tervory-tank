"""The rooms door (tank/rooms_door.py) on real Postgres: Tank orders store rooms, the server's
updater claims and reports them (ops/servers/updater.py, tests/test_servers_updater.py)."""
import os
import sys
import types
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

import rig_rooms
import rooms_door


@pytest_asyncio.fixture()
async def pool():
    url = os.environ.get("POOL_SCHEMA_DATABASE_URL")
    assert url, "set POOL_SCHEMA_DATABASE_URL: these tests need a disposable Postgres (CI provides one)"
    import asyncpg
    admin = await asyncpg.connect(url)
    name = "rooms_door_" + uuid.uuid4().hex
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


@pytest.mark.asyncio
async def test_orders_are_claimed_once_in_order_and_reports_move_the_room_on(pool):
    tenant, other = uuid.uuid4(), uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO tank.rig_rooms(tenant_id,state) VALUES($1,'creating'),($2,'creating')", tenant, other)
        first = await rooms_door.place(conn, "rig", tenant, "create")
        later = await rooms_door.place(conn, "rig", tenant, "destroy")
        theirs = await rooms_door.place(conn, "rig", other, "create")
        claimed = await rooms_door.claim(conn)
        # One open order per room at a time: the destroy waits behind the create.
        assert [o["id"] for o in claimed] == [first, theirs]
        assert claimed[0] == {"id": first, "product": "rig", "tenant_id": str(tenant), "action": "create",
                              "room": f"rig-room-{tenant}"}
        assert await rooms_door.claim(conn) == [], "a claimed order is not handed out twice"
        await rooms_door.report(conn, first, "done")
        await rooms_door.report(conn, theirs, "failed", "room did not become healthy")
        assert await conn.fetchval("SELECT state FROM tank.rig_rooms WHERE tenant_id=$1", tenant) == "created"
        assert await conn.fetchval("SELECT state FROM tank.rig_rooms WHERE tenant_id=$1", other) == "unknown"
        with pytest.raises(LookupError):
            await rooms_door.report(conn, first, "done")
        (next_order,) = await rooms_door.claim(conn)
        assert next_order["id"] == later and next_order["action"] == "destroy"
        await rooms_door.report(conn, later, "done")
        assert await conn.fetchval("SELECT state FROM tank.rig_rooms WHERE tenant_id=$1", tenant) == "destroyed"


@pytest.mark.asyncio
async def test_an_order_claimed_by_a_server_that_went_away_is_handed_out_again(pool):
    tenant = uuid.uuid4()
    async with pool.acquire() as conn:
        order = await rooms_door.place(conn, "rig", tenant, "create")
        assert [o["id"] for o in await rooms_door.claim(conn)] == [order]
        await conn.execute("UPDATE tank.room_orders SET claimed_at=now() - interval '1 hour' WHERE id=$1", order)
        assert [o["id"] for o in await rooms_door.claim(conn)] == [order]


@pytest.mark.asyncio
async def test_only_known_products_and_actions_are_ordered(pool):
    async with pool.acquire() as conn:
        with pytest.raises(ValueError):
            await rooms_door.place(conn, "rig", uuid.uuid4(), "wipe")
        with pytest.raises(ValueError):
            await rooms_door.place(conn, "tank", uuid.uuid4(), "create")
        with pytest.raises(ValueError):
            await rooms_door.report(conn, 1, "maybe")


@pytest.mark.asyncio
async def test_on_the_servers_onboarding_a_store_orders_its_room(pool, monkeypatch):
    from command import Actor
    tenant = uuid.uuid4()
    monkeypatch.setenv("ROOMS_DOOR", "servers")
    monkeypatch.delenv("RIG_LIFECYCLE_KEY", raising=False)
    receipts = []

    async def receipt(tenant_id, tool, **_):
        receipts.append(tool)
        return uuid.uuid4()

    import command
    import trigger_commands
    import trigger_routes
    monkeypatch.setattr(command, "require_tool", lambda actor, tool: None)
    monkeypatch.setattr(trigger_commands, "confirmation", lambda actor, tool, body: None)
    monkeypatch.setattr(trigger_routes, "code_receipt", receipt)
    monkeypatch.setitem(sys.modules, "main", types.SimpleNamespace(box_region=lambda: "us-east"))
    actor = Actor(tenant, "store-owner", True)
    app = FastAPI()
    rig_rooms.register(app, lambda: actor, lambda: pool)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        answer = await client.post("/rig/rooms/onboard", json={})
        assert answer.status_code == 200, answer.text
        assert answer.json()["status"] == "creating"
        again = await client.post("/rig/rooms/onboard", json={})
        assert again.status_code == 409
        listed = await client.post("/rig/rooms/list", json={})
        assert listed.json()["rooms"][0]["state"] == "creating"
    async with pool.acquire() as conn:
        (claimed,) = await rooms_door.claim(conn)
        assert claimed["action"] == "create" and claimed["tenant_id"] == str(tenant)
        await rooms_door.report(conn, claimed["id"], "done")
        assert await rig_rooms.endpoint(pool, actor) == f"http://rig-room-{tenant}:8003"
    assert receipts == ["rig.store.onboard", "rig.rooms.list"]


@pytest.mark.asyncio
async def test_enforce_room_orders_move_autumbras_own_record(pool):
    tenant = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO tank.autumbra_enforce_rooms(tenant_id, state) VALUES($1, 'creating')", tenant)
        order = await rooms_door.place(conn, "autumbra", tenant, "create")
        (claimed,) = await rooms_door.claim(conn)
        assert claimed["room"] == f"autumbra-enforce-{tenant}" and claimed["product"] == "autumbra"
        await rooms_door.report(conn, order, "done")
        assert await conn.fetchval("SELECT state FROM tank.autumbra_enforce_rooms WHERE tenant_id=$1", tenant) == "created"


@pytest.mark.asyncio
async def test_on_the_servers_the_founder_orders_a_clients_enforce_room(pool, monkeypatch):
    import admin
    import command
    import ghost_routes
    import trigger_commands
    import trigger_routes
    from command import Actor
    client, founder = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setenv("ROOMS_DOOR", "servers")
    receipts = []

    async def receipt(tenant_id, tool, **_):
        receipts.append(tool)
        return uuid.uuid4()

    async def identity(request):
        return Actor(founder, "founder", True)

    async def room(*args, **kwargs):
        raise AssertionError("on the servers no lifecycle room is called")

    monkeypatch.setattr(command, "identity", identity)
    monkeypatch.setattr(command, "require_tool", lambda actor, tool: None)
    monkeypatch.setattr(trigger_commands, "confirmation", lambda actor, tool, body: None)
    monkeypatch.setattr(trigger_routes, "code_receipt", receipt)
    monkeypatch.setattr(ghost_routes, "call_room", room)
    monkeypatch.setattr(ghost_routes, "runtime", lambda: types.SimpleNamespace(pool=lambda: pool))
    app = FastAPI()
    app.include_router(ghost_routes.router)
    app.dependency_overrides[admin.require_admin] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client_http:
        made = await client_http.post("/v1/ghost/autumbra/enforce/create", json={"tenant_id": str(client)})
        assert made.status_code == 200, made.text
        assert made.json()["status"] == "creating" and made.json()["name"] == f"autumbra-enforce-{client}"
        again = await client_http.post("/v1/ghost/autumbra/enforce/create", json={"tenant_id": str(client)})
        assert again.status_code == 409
        early = await client_http.post("/v1/ghost/autumbra/enforce/destroy", json={"tenant_id": str(client)})
        assert early.status_code == 409, "a room still being made is not removed"
        async with pool.acquire() as conn:
            (claimed,) = await rooms_door.claim(conn)
            await rooms_door.report(conn, claimed["id"], "done")
        listed = await client_http.get("/v1/ghost/autumbra/enforce/list", headers={"X-Tervory-Tenant": str(founder)})
        assert listed.json()["rooms"][0]["state"] == "created"
        gone = await client_http.post("/v1/ghost/autumbra/enforce/destroy", json={"tenant_id": str(client)})
        assert gone.status_code == 200 and gone.json()["status"] == "destroying"
        async with pool.acquire() as conn:
            (claimed,) = await rooms_door.claim(conn)
            assert claimed["action"] == "destroy"
            await rooms_door.report(conn, claimed["id"], "done")
        back = await client_http.post("/v1/ghost/autumbra/enforce/create", json={"tenant_id": str(client)})
        assert back.status_code == 200, "a destroyed room can be made again"
    assert receipts == ["autumbra.enforce.create", "autumbra.enforce.list", "autumbra.enforce.destroy",
                        "autumbra.enforce.create"]


@pytest.mark.asyncio
async def test_a_client_connects_cloudflare_and_its_enforce_room_gets_its_site_and_token(pool, monkeypatch):
    # The connect flow end to end, offline: Workspace connect (Cloudflare answered by a mock), the
    # sealed token in the client's own ghost.vault, the founder's Enforce room order, and the order
    # the room server claims carrying that client's site and token, and no other client's.
    import base64
    import json

    import autumbra_connect
    import command
    from fastapi import APIRouter
    from fastapi.responses import JSONResponse

    monkeypatch.setenv("ROOMS_DOOR", "servers")
    monkeypatch.setenv("TANK_VAULT_KEY", base64.urlsafe_b64encode(b"k" * 32).decode())
    client, other = uuid.uuid4(), uuid.uuid4()
    token = "cf-Placeholder_token.123"

    def cloudflare(request):
        assert request.method == "GET" and request.headers["Authorization"] == "Bearer " + token
        if request.url.path.endswith("/zones"):
            return httpx.Response(200, json={"success": True, "result": [{"id": "a" * 32, "name": "shop.example"}]})
        return httpx.Response(200, json={"success": True, "result": {"status": "active"}})

    tank = types.SimpleNamespace(_http=httpx.AsyncClient(transport=httpx.MockTransport(cloudflare)), pool=lambda: pool)
    actor = types.SimpleNamespace(tenant_id=client, founder=False, tenant_admin=True)

    async def identity(request):
        return actor

    async def authorize(request, vault, tenant_id):
        return actor.tenant_id, "ghost", "owner"

    async def body(request):
        return await request.json()

    async def save(owner, vault, kind, name, meta, encrypted=None):
        # The same row vault_routes.save writes.
        async with pool.acquire() as conn:
            await conn.execute("INSERT INTO tank.vault_items(tenant_id,vault,kind,name,metadata,sealed) "
                               "VALUES($1,$2,$3,$4,$5::jsonb,$6) ON CONFLICT(tenant_id,vault,kind,name) "
                               "DO UPDATE SET metadata=excluded.metadata,sealed=excluded.sealed",
                               owner, vault, kind, name, json.dumps(meta), encrypted)

    monkeypatch.setattr(command, "identity", identity)
    app, router = FastAPI(), APIRouter()
    autumbra_connect.register(router, tank, authorize, body, save, JSONResponse)
    app.include_router(router)
    data = {"tenant_id": str(client), "name": "CLOUDFLARE_EDGE", "token": token, "zone_name": "shop.example",
            "zone_id": "a" * 32, "permissions": autumbra_connect.PERMISSIONS, "specific_zone_only": True}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as http:
        first = await http.post("/ghost.vault/autumbra/connect/cloudflare", json=data)
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "awaiting_enforce_room" and token not in first.text
        async with pool.acquire() as conn:
            await conn.execute("INSERT INTO tank.autumbra_enforce_rooms(tenant_id, state) VALUES($1,'creating'),($2,'creating')",
                               client, other)
            await rooms_door.place(conn, "autumbra", client, "create")
            await rooms_door.place(conn, "autumbra", other, "create")
            orders = {o["tenant_id"]: o for o in await rooms_door.claim(conn)}
            assert orders[str(client)]["settings"] == {"AUTUMBRA_ROOM_SITE": "shop.example", "AUTUMBRA_ROOM_EDGE_TOKEN": token}
            assert "settings" not in orders[str(other)], "a client without a connection gets no edge token"
            for order in orders.values():
                await rooms_door.report(conn, order["id"], "done")
        # Connecting again while the room runs orders it again, so it restarts with the new token.
        again = await http.post("/ghost.vault/autumbra/connect/cloudflare", json=data)
        assert again.json()["status"] == "enforce_room_updating"
        async with pool.acquire() as conn:
            (refresh,) = await rooms_door.claim(conn)
            assert refresh["tenant_id"] == str(client) and refresh["action"] == "create"
            assert refresh["settings"]["AUTUMBRA_ROOM_EDGE_TOKEN"] == token
    await tank._http.aclose()
