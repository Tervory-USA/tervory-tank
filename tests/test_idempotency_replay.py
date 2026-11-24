"""Idempotency-Key replay proofs: real HTTP (uvicorn on loopback), a disposable
PostgreSQL database and a fake model call that writes a real ledger row.

The database comes from POOL_SCHEMA_DATABASE_URL / RLS_TEST_DATABASE_URL (CI's
throwaway service); without one, a private cluster is started with initdb.
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import httpx
import pytest
import pytest_asyncio
import uvicorn
from fastapi import FastAPI
from trigger_signin_fakes import set_founders

import command
import idempotency
from tenant_db import TenantPool, tenant_scope

ROOT = Path(__file__).resolve().parents[1]
TENANT = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
OTHER = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
KEY = "workspace-queue-7f3c2d"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(scope="module")
def server_url():
    """A throwaway Postgres server URL (superuser on loopback)."""
    for name in ("POOL_SCHEMA_DATABASE_URL", "RLS_TEST_DATABASE_URL"):
        if os.environ.get(name):
            yield os.environ[name]
            return
    found = shutil.which("initdb") or next(iter(sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"), reverse=True)), None)
    assert found, "Set POOL_SCHEMA_DATABASE_URL or install PostgreSQL server binaries (initdb) for this proof"
    bindir = Path(found).parent
    parent = tempfile.mkdtemp(prefix="tank-idem-pg-")
    data = os.path.join(parent, "data")
    port = _free_port()
    user = "postgres"
    as_user = []
    if os.geteuid() == 0:
        # initdb refuses root; run the disposable cluster as nobody.
        os.chmod(parent, 0o777)
        as_user = ["runuser", "-u", "nobody", "--"]
    subprocess.run([*as_user, str(bindir / "initdb"), "-D", data, "-U", user, "-A", "trust"], check=True, capture_output=True)
    proc = subprocess.Popen([*as_user, str(bindir / "postgres"), "-D", data, "-p", str(port), "-k", data,
                             "-c", "listen_addresses=127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        url = f"postgresql://{user}@127.0.0.1:{port}/postgres"
        for _ in range(100):
            if subprocess.run([str(bindir / "pg_isready"), "-h", "127.0.0.1", "-p", str(port)], capture_output=True).returncode == 0:
                break
            import time
            time.sleep(0.1)
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=30)
        shutil.rmtree(parent, ignore_errors=True)


def _dsn(url: str, database: str, user: str | None = None) -> str:
    parts = urlsplit(url)
    netloc = f"{user}@{parts.hostname}:{parts.port or 5432}" if user else parts.netloc
    return urlunsplit((parts.scheme, netloc, "/" + database, "", ""))


@pytest_asyncio.fixture
async def database(server_url):
    admin = await asyncpg.connect(server_url)
    name = "idem_" + uuid.uuid4().hex
    await admin.execute(f'CREATE DATABASE "{name}"')
    raw = await asyncpg.create_pool(_dsn(server_url, name), min_size=1, max_size=8)
    try:
        schema = (ROOT / "tank/schema.sql").read_text()
        async with raw.acquire() as conn:
            await conn.execute(schema)
            await conn.execute(schema)  # Idempotent reapplication.
            from savings_defaults import initialize
            await initialize(conn)
        yield SimpleNamespace(raw=raw, pool=TenantPool(raw), name=name, url=server_url)
    finally:
        if command._background:
            await asyncio.gather(*command._background, return_exceptions=True)
        await raw.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


class FakeModel:
    """Stands in for the paid router call: counts calls and writes the ledger row run_route would."""

    def __init__(self, pool, delay: float = 0.0):
        self.pool, self.delay, self.calls = pool, delay, 0

    async def __call__(self, actor, messages, *args, **kwargs):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        ledger_id = uuid.uuid4()
        async with self.pool.raw.acquire() as conn:
            await conn.execute("""INSERT INTO tank.ledger(id,tenant_id,agent,task_type,model,tokens_in,tokens_out,cost_usd)
                VALUES($1,$2,'orchestrator','command.turn','fixture-model',10,20,0.02)""", ledger_id, actor.tenant_id)
        return SimpleNamespace(ledger_id=ledger_id, content="A measured answer " + str(self.calls))


@pytest_asyncio.fixture
async def tank(database, monkeypatch):
    runtime = SimpleNamespace(TANK_API_KEY="dummy-workspace-key", box_region=lambda: "us-east",
                              _storage_mask=lambda value: value, model_call_refusal=lambda *a, **k: None,
                              list_models=AsyncMock(return_value=[]), pool=lambda: database.pool)
    monkeypatch.setitem(sys.modules, "main", runtime)
    set_founders(monkeypatch, "founder")
    monkeypatch.setattr(command, "db", lambda: database.raw)
    model = FakeModel(database)
    monkeypatch.setattr(command, "route_turn", model)
    app = FastAPI()
    app.include_router(command.router)
    assert set(idempotency.bind(app)) >= {("POST", "/v1/command/threads"), ("POST", "/v1/command/threads/{thread_id}/turn")}
    app.add_middleware(idempotency.IdempotencyMiddleware)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
    serving = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.01)
    assert server.started
    headers = {"x-tank-key": runtime.TANK_API_KEY, "x-tervory-tenant": str(TENANT), "x-tervory-user": "founder"}
    client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=headers, timeout=30, trust_env=False)
    try:
        yield SimpleNamespace(client=client, model=model, db=database, url=f"http://127.0.0.1:{port}", headers=headers)
    finally:
        await client.aclose()
        server.should_exit = True
        await serving


async def _thread(tank, tenant=TENANT) -> str:
    reply = await tank.client.post("/v1/command/threads", json={}, headers={"x-tervory-tenant": str(tenant)})
    assert reply.status_code == 200, reply.text
    return reply.json()["thread_id"]


async def _ledger_rows(tank) -> int:
    return await tank.db.raw.fetchval("SELECT count(*) FROM tank.ledger WHERE task_type='command.turn'")


async def _thread_state(tank, thread: str) -> dict:
    return json.loads(await tank.db.raw.fetchval("SELECT state FROM tank.command_threads WHERE thread_id=$1", uuid.UUID(thread)))


async def _key_rows(tank) -> list:
    return await tank.db.raw.fetch("SELECT * FROM tank.idempotency_keys ORDER BY created_at")


def _turn(text="Price the order") -> dict:
    return {"text": text}


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", [None, "", "TRUE", "1", "yes", "on"])
async def test_unset_or_non_literal_setting_keeps_main_behaviour(tank, monkeypatch, setting):
    if setting is None:
        monkeypatch.delenv(idempotency.SETTING, raising=False)
    else:
        monkeypatch.setenv(idempotency.SETTING, setting)
    assert idempotency.enabled() is False
    thread = await _thread(tank)
    first = await tank.client.post(f"/v1/command/threads/{thread}/turn", json=_turn(), headers={"Idempotency-Key": KEY})
    second = await tank.client.post(f"/v1/command/threads/{thread}/turn", json=_turn(), headers={"Idempotency-Key": KEY})
    plain = await tank.client.post(f"/v1/command/threads/{thread}/turn", json=_turn())
    # Exactly main: every delivery runs, the header is ignored, nothing is stored.
    assert [r.status_code for r in (first, second, plain)] == [200, 200, 200]
    assert tank.model.calls == 3
    assert await _ledger_rows(tank) == 3
    assert all(idempotency.REPLAYED_HEADER.lower() not in r.headers for r in (first, second, plain))
    assert first.headers["content-type"] == plain.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert "A measured answer 1" in first.text and "A measured answer 2" in second.text
    assert await _key_rows(tank) == []
    # An invalid key is not even looked at while off.
    bad = await tank.client.post("/v1/command/threads", json={}, headers={"Idempotency-Key": "bad key with spaces"})
    assert bad.status_code == 200


@pytest.mark.asyncio
async def test_sequential_duplicate_runs_once_and_replays_stored_result(tank, monkeypatch):
    monkeypatch.setenv(idempotency.SETTING, "true")
    thread = await _thread(tank)
    route = f"/v1/command/threads/{thread}/turn"
    first = await tank.client.post(route, json=_turn(), headers={"Idempotency-Key": KEY})
    second = await tank.client.post(route, json=_turn(), headers={"Idempotency-Key": KEY})
    assert first.status_code == second.status_code == 200
    assert second.content == first.content
    assert second.headers[idempotency.REPLAYED_HEADER] == "true"
    assert idempotency.REPLAYED_HEADER.lower() not in first.headers
    assert second.headers["content-type"] == first.headers["content-type"]
    # One paid call, one ledger row, one receipt and one user message.
    assert tank.model.calls == 1
    assert await _ledger_rows(tank) == 1
    state = await _thread_state(tank, thread)
    assert sum(m["role"] == "user" for m in state["messages"]) == 1
    assert len({r["ledger_id"] for r in state["receipts"]}) == len(state["receipts"]) == 1
    rows = await _key_rows(tank)
    assert len(rows) == 1 and rows[0]["status"] == "done" and rows[0]["response_status"] == 200
    assert KEY not in json.dumps([dict(r) for r in rows], default=str)  # only the hash is stored
    # JSON routes replay byte for byte too.
    made = [await tank.client.post("/v1/command/threads", json={"title": "Quote"}, headers={"Idempotency-Key": "thread-1"})
            for _ in range(3)]
    assert len({r.json()["thread_id"] for r in made}) == 1
    assert await tank.db.raw.fetchval("SELECT count(*) FROM tank.command_threads WHERE title='Quote'") == 1


@pytest.mark.asyncio
async def test_concurrent_duplicates_run_once_others_get_retry_hint(tank, monkeypatch):
    monkeypatch.setenv(idempotency.SETTING, "true")
    tank.model.delay = 1.0
    thread = await _thread(tank)
    route = f"/v1/command/threads/{thread}/turn"
    replies = await asyncio.gather(*[tank.client.post(route, json=_turn(), headers={"Idempotency-Key": KEY}) for _ in range(5)])
    ran = [r for r in replies if r.status_code == 200]
    waiting = [r for r in replies if r.status_code == 409]
    assert len(ran) == 1 and len(waiting) == 4
    for reply in waiting:
        assert reply.json()["detail"]["code"] == "idempotency_request_in_progress"
        assert reply.headers["retry-after"] == str(idempotency.RETRY_AFTER_SECONDS)
        assert reply.json()["detail"]["retry_after_seconds"] == idempotency.RETRY_AFTER_SECONDS
    assert tank.model.calls == 1
    later = await tank.client.post(route, json=_turn(), headers={"Idempotency-Key": KEY})
    assert later.status_code == 200 and later.content == ran[0].content
    assert later.headers[idempotency.REPLAYED_HEADER] == "true"
    assert tank.model.calls == 1 and await _ledger_rows(tank) == 1
    # Concurrent JSON creates as well.
    made = await asyncio.gather(*[tank.client.post("/v1/command/threads", json={"title": "Race"}, headers={"Idempotency-Key": "race"})
                                  for _ in range(6)])
    assert await tank.db.raw.fetchval("SELECT count(*) FROM tank.command_threads WHERE title='Race'") == 1
    assert {r.status_code for r in made} <= {200, 409}


@pytest.mark.asyncio
async def test_timeout_after_commit_then_replay_returns_stored_result(tank, monkeypatch):
    monkeypatch.setenv(idempotency.SETTING, "true")
    tank.model.delay = 1.0
    thread = await _thread(tank)
    route = f"/v1/command/threads/{thread}/turn"
    # The queue's deadline fires while Tank is mid-answer (heartbeats keep the
    # stream alive, so this is a whole-call deadline) and the connection drops.
    impatient = httpx.AsyncClient(base_url=tank.url, headers=tank.headers, timeout=30, trust_env=False)
    try:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.4):
                async with impatient.stream("POST", route, json=_turn(), headers={"Idempotency-Key": KEY}) as response:
                    async for _ in response.aiter_bytes():
                        pass
    finally:
        await impatient.aclose()
    # Tank keeps working for a caller that will replay, and stores the result.
    for _ in range(100):
        rows = await _key_rows(tank)
        if rows and rows[0]["status"] != "running":
            break
        await asyncio.sleep(0.05)
    assert rows[0]["status"] == "done"
    replay = await tank.client.post(route, json=_turn(), headers={"Idempotency-Key": KEY})
    assert replay.status_code == 200
    assert replay.headers[idempotency.REPLAYED_HEADER] == "true"
    assert "A measured answer 1" in replay.text and "event: receipt" in replay.text
    assert tank.model.calls == 1 and await _ledger_rows(tank) == 1
    state = await _thread_state(tank, thread)
    assert state["active_turn"] is None and state["messages"][-1]["content"] == "A measured answer 1"


@pytest.mark.asyncio
async def test_same_key_different_body_is_409(tank, monkeypatch):
    monkeypatch.setenv(idempotency.SETTING, "true")
    thread = await _thread(tank)
    route = f"/v1/command/threads/{thread}/turn"
    assert (await tank.client.post(route, json=_turn("one"), headers={"Idempotency-Key": KEY})).status_code == 200
    other = await tank.client.post(route, json=_turn("two"), headers={"Idempotency-Key": KEY})
    assert other.status_code == 409
    assert other.json()["detail"]["code"] == "idempotency_key_reused"
    assert tank.model.calls == 1 and await _ledger_rows(tank) == 1
    # A different route is a different scope; an invalid key is refused before any work.
    assert (await tank.client.post("/v1/command/threads", json={}, headers={"Idempotency-Key": KEY})).status_code == 200
    bad = await tank.client.post("/v1/command/threads", json={}, headers={"Idempotency-Key": "bad key"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "idempotency_key_invalid"


@pytest.mark.asyncio
async def test_tenant_and_user_isolation(tank, monkeypatch):
    monkeypatch.setenv(idempotency.SETTING, "true")
    body = {"title": "Same body"}
    a = await tank.client.post("/v1/command/threads", json=body, headers={"Idempotency-Key": KEY})
    b = await tank.client.post("/v1/command/threads", json=body, headers={"Idempotency-Key": KEY, "x-tervory-tenant": str(OTHER)})
    c = await tank.client.post("/v1/command/threads", json=body, headers={"Idempotency-Key": KEY, "x-tervory-user": "client"})
    assert {a.status_code, b.status_code, c.status_code} == {200}
    # Another tenant's (or user's) key never matches: each ran and owns its own thread.
    assert len({a.json()["thread_id"], b.json()["thread_id"], c.json()["thread_id"]}) == 3
    assert all(idempotency.REPLAYED_HEADER.lower() not in r.headers for r in (a, b, c))
    rows = await _key_rows(tank)
    assert sorted((str(r["tenant_id"]), r["user_id"]) for r in rows) == sorted(
        [(str(TENANT), "founder"), (str(OTHER), "founder"), (str(TENANT), "client")])
    again = await tank.client.post("/v1/command/threads", json=body, headers={"Idempotency-Key": KEY, "x-tervory-tenant": str(OTHER)})
    assert again.json()["thread_id"] == b.json()["thread_id"]


@pytest.mark.asyncio
async def test_expiry_lost_process_and_failed_store(tank, monkeypatch):
    monkeypatch.setenv(idempotency.SETTING, "true")
    first = await tank.client.post("/v1/command/threads", json={}, headers={"Idempotency-Key": KEY})
    await tank.db.raw.execute("UPDATE tank.idempotency_keys SET expires_at=now()-interval '1 second'")
    fresh = await tank.client.post("/v1/command/threads", json={}, headers={"Idempotency-Key": KEY})
    assert fresh.status_code == 200 and fresh.json()["thread_id"] != first.json()["thread_id"]
    # A process that died mid-action leaves a stale running claim: never re-run.
    await tank.db.raw.execute("UPDATE tank.idempotency_keys SET status='running',lease_until=now()-interval '1 second'")
    lost = await tank.client.post("/v1/command/threads", json={}, headers={"Idempotency-Key": KEY})
    assert lost.status_code == 409 and lost.json()["detail"]["code"] == "idempotency_outcome_unknown"
    assert "retry-after" not in lost.headers
    assert await tank.db.raw.fetchval("SELECT count(*) FROM tank.command_threads") == 2
    rows = await _key_rows(tank)
    assert rows[0]["expires_at"] - rows[0]["created_at"] >= __import__("datetime").timedelta(hours=71)


def test_ttl_setting(monkeypatch):
    monkeypatch.delenv(idempotency.TTL_SETTING, raising=False)
    assert idempotency.ttl_hours() == 72
    for raw, expected in (("24", 24), ("", 72), ("0", 72), ("721", 72), ("soon", 72), ("720", 720)):
        monkeypatch.setenv(idempotency.TTL_SETTING, raw)
        assert idempotency.ttl_hours() == expected


@pytest.mark.asyncio
async def test_rls_follows_rollout_and_isolates_tenants(server_url, monkeypatch):
    """schema.sql's block enables RLS on the key table once tenant RLS is live."""
    admin = await asyncpg.connect(server_url)
    name, role = "idem_rls_" + uuid.uuid4().hex, "idem_tenant_" + uuid.uuid4().hex[:12]
    await admin.execute(f'CREATE DATABASE "{name}"')
    await admin.execute(f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS')
    owner = await asyncpg.connect(_dsn(server_url, name))
    tenant_pool = None
    try:
        schema = (ROOT / "tank/schema.sql").read_text()
        await owner.execute(schema)
        assert not await owner.fetchval("SELECT relrowsecurity FROM pg_class WHERE oid='tank.idempotency_keys'::regclass")
        await owner.execute("ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY")
        await owner.execute(schema)
        assert await owner.fetchval("SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid='tank.idempotency_keys'::regclass")
        await owner.execute(f'GRANT USAGE ON SCHEMA tank TO "{role}"')
        await owner.execute(f'GRANT SELECT,INSERT,UPDATE,DELETE ON tank.idempotency_keys TO "{role}"')
        tenant_pool = await asyncpg.create_pool(_dsn(server_url, name, role), min_size=1, max_size=2)
        scoped = TenantPool(tenant_pool)
        monkeypatch.setitem(sys.modules, "main", SimpleNamespace(pool=lambda: scoped))
        pending = idempotency.Pending(key=KEY, method="POST", path="/v1/command/threads", request_hash="a" * 64)
        claim = await idempotency._claim(pending, TENANT, "founder", "POST /v1/command/threads")
        assert isinstance(claim, idempotency.Claim)
        await idempotency._settle(claim, (200, [(b"content-type", b"application/json")], b'{"ok":true}'))
        with tenant_scope(OTHER):
            assert await scoped.fetchval("SELECT count(*) FROM tank.idempotency_keys") == 0
            mine = await idempotency._claim(pending, OTHER, "founder", "POST /v1/command/threads")
            assert isinstance(mine, idempotency.Claim)  # never A's stored result
        with tenant_scope(TENANT):
            assert await scoped.fetchval("SELECT count(*) FROM tank.idempotency_keys") == 1
            replay = await idempotency._claim(pending, TENANT, "founder", "POST /v1/command/threads")
            assert replay[0] == 200 and replay[2] == b'{"ok":true}'
        with tenant_scope(None):
            assert await scoped.fetchval("SELECT count(*) FROM tank.idempotency_keys") == 0
    finally:
        if tenant_pool is not None:
            await tenant_pool.close()
        await owner.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.execute(f'DROP ROLE IF EXISTS "{role}"')
        await admin.close()


@pytest.mark.asyncio
async def test_room_calls_carry_a_derived_key_and_providers_never_do(monkeypatch):
    import product_identity
    monkeypatch.setenv("AGENT_RIG_URL", "http://agent-rig:8000")
    seen = []

    def handler(request):
        seen.append((request.url.host, request.headers.get("idempotency-key")))
        return httpx.Response(200, json={})

    claim = idempotency.Claim(TENANT, "founder", "POST /v1/command/cards/x", "c" * 64, "d" * 64)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                 event_hooks={"request": [product_identity.request_hook]}) as client:
        await client.post("http://agent-rig:8000/quotes", json={})  # no claim: unchanged
        with idempotency.active(claim):
            await client.post("http://agent-rig:8000/quotes", json={})
            await client.post("http://agent-rig:8000/quotes", json={})
            await client.post("http://agent-rig:8000/cart/add", json={})
            await client.post("https://api.provider.invalid/v1/chat/completions", json={})
            await client.post("http://agent-rig:8000/quotes", json={}, headers={"Idempotency-Key": "call-site-own"})
        with idempotency.active(idempotency.Claim(TENANT, "founder", "POST /v1/command/cards/x", "c" * 64, "d" * 64)):
            await client.post("http://agent-rig:8000/quotes", json={})
    keys = [key for _, key in seen]
    assert keys[0] is None
    assert len({keys[1], keys[2], keys[3]}) == 3 and all(uuid.UUID(k) for k in keys[1:4])
    assert seen[4] == ("api.provider.invalid", None)
    assert keys[5] == "call-site-own"
    assert keys[6] == keys[1]  # stable across a replay of the same claim


def test_every_covered_route_is_guarded_on_the_real_app():
    from test_agent_chassis import TANK
    bound = set(idempotency.bind(TANK.app))
    assert bound == set(idempotency.COVERED), sorted(set(idempotency.COVERED) - bound)
    assert any(m.cls is idempotency.IdempotencyMiddleware for m in TANK.app.user_middleware)
