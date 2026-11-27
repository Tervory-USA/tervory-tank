"""Offline normal-route import using a disposable Postgres instance and private fake R2."""

import asyncio
import base64
import hashlib
import importlib.util
import multiprocessing
import os
import resource
import signal
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import asyncpg
import command
import httpx
import import_api
import import_history
import import_jobs
import personal_tokens
import pgserver
import pytest
import pytest_asyncio
import pytest_socket
import trigger_signin_config
from command_tools import workspace
from fastapi import FastAPI, HTTPException
from import_archive import BLOCK_BYTES
from tenant_db import (
    TenantContextMiddleware,
    TenantPool,
    bind_tenant_endpoints,
    tenant_scope,
)

ROOT = Path(__file__).resolve().parents[1]
fixture_spec = importlib.util.spec_from_file_location(
    "assistant_fixture",
    ROOT / "tests/fixtures/assistant_import/assistant_export_fixture.py",
)
fixture = importlib.util.module_from_spec(fixture_spec)
fixture_spec.loader.exec_module(fixture)


class Objects:
    def __init__(self, root):
        self.root = root
        root.mkdir(exist_ok=True)

    def key(self, tenant, category, name):
        return (
            self.root
            / hashlib.sha256(repr((tenant, category, name)).encode()).hexdigest()
        )

    async def put(self, tenant, category, name, data):
        with NamedTemporaryFile(dir=self.root, delete=False) as temporary:
            temporary.write(data)
        os.replace(temporary.name, self.key(tenant, category, name))

    async def get(self, tenant, category, name):
        return self.key(tenant, category, name).read_bytes()

    async def delete(self, tenant, category, name):
        self.key(tenant, category, name).unlink(missing_ok=True)

    async def close(self):
        pass


def unexpected_provider(*args, **kwargs):
    pytest.fail("Import attempted model inference")


def worker_process(database, root, tenant, job):
    import main
    import semantic_encoder

    pytest_socket.socket_allow_hosts(
        ["127.0.0.1", "localhost", "::1"], allow_unix_socket=True
    )
    main.run_route = unexpected_provider
    semantic_encoder.LocalEncoder._embed = unexpected_provider

    async def run():
        async with asyncpg.create_pool(
            database, min_size=1, max_size=5, server_settings={"role": "import_client"}
        ) as pool:
            await import_jobs.run_one(TenantPool(pool), Objects(root), tenant, job)

    asyncio.run(run())


def rss_kib(pid):
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return 0


@pytest.fixture
def database():
    with TemporaryDirectory(prefix="import-db-", dir="/tmp") as directory:
        server = pgserver.get_server(Path(directory) / "pg", cleanup_mode="delete")
        try:
            yield server.get_uri()
        finally:
            server.cleanup()


@pytest_asyncio.fixture
async def service(database, monkeypatch, tmp_path):
    ddl = (ROOT / "tank/schema.sql").read_text()
    conn = await asyncpg.connect(database)
    await conn.execute("CREATE SCHEMA tank")
    await conn.execute(
        "CREATE TABLE "
        + "tank.command_threads ("
        + ddl.split("CREATE TABLE IF NOT EXISTS tank.command_threads (", 1)[1].split(
            ");", 1
        )[0]
        + ")"
    )
    await conn.execute(
        "ALTER TABLE tank.command_threads ADD COLUMN trigger_signin_issuer text NOT NULL DEFAULT ''"
    )
    await conn.execute("ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY")
    await conn.execute("""CREATE POLICY tenant_access ON tank.command_threads USING
        (tenant_id=nullif(current_setting('app.tenant_id',true),'')::uuid)""")
    await conn.execute(
        ddl.split("-- BEGIN assistant_import\n", 1)[1].split(
            "-- END assistant_import", 1
        )[0]
    )
    await conn.execute("""CREATE TABLE tank.personal_tokens(token_id uuid DEFAULT gen_random_uuid(),tenant_id uuid,region text,
        token_hash text,revoked_at timestamptz,audience text,trigger_signin bool,expires_at timestamptz,user_id text,client_id text,
        name text,identity_tenant_admin bool,trigger_signin_issuer text,last_used_at timestamptz DEFAULT now())""")
    await conn.execute("CREATE ROLE import_client")
    await conn.execute("GRANT USAGE ON SCHEMA tank TO import_client")
    await conn.execute(
        "GRANT SELECT,INSERT,DELETE,UPDATE ON ALL TABLES IN SCHEMA tank TO import_client"
    )
    tokens = []
    tenant = UUID(int=203)
    for who, audience, fill in [
        (tenant, "cli", "a"),
        (tenant, "mcp", "b"),
        (UUID(int=204), "cli", "c"),
    ]:
        token = f"tv1.za.{who.hex}." + fill * 43
        await conn.execute(
            """INSERT INTO tank.personal_tokens(tenant_id,region,token_hash,audience,trigger_signin,
            user_id,identity_tenant_admin,trigger_signin_issuer) VALUES($1,'za',$2,$3,true,'reader',false,'https://auth.tervory.com')""",
            who,
            personal_tokens.digest(token),
            audience,
        )
        tokens.append({"Authorization": "Bearer " + token})
    await conn.close()
    raw = await asyncpg.create_pool(
        database, min_size=1, max_size=5, server_settings={"role": "import_client"}
    )
    pool = TenantPool(raw)
    objects = Objects(tmp_path / "objects")
    monkeypatch.setattr(command, "db", lambda: pool)
    monkeypatch.setattr(import_api.storage, "uploads", lambda: objects)
    import main
    import semantic_encoder

    monkeypatch.setattr(main, "run_route", unexpected_provider)
    monkeypatch.setattr(semantic_encoder.LocalEncoder, "_embed", unexpected_provider)
    monkeypatch.setattr(main, "box_region", lambda: "za")

    async def actor(verified):
        return verified

    async def fresh():
        pass

    monkeypatch.setattr(command, "authorized_actor", actor)
    monkeypatch.setattr(trigger_signin_config, "refresh", fresh)
    app = FastAPI()
    app.add_middleware(TenantContextMiddleware)
    app.include_router(import_api.router)
    app.include_router(import_history.router)
    app.dependency_overrides[command.identity] = personal_tokens.identity
    bind_tenant_endpoints(app)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            yield client, tokens, pool, objects, tenant
    finally:
        await raw.close()


@pytest.mark.asyncio
async def test_normal_routes_restart_search_delete_and_scope(
    service, tmp_path, monkeypatch, database
):
    client, tokens, pool, objects, tenant = service
    path = tmp_path / "export.zip"
    fixture.build(path, 100000)
    base = "/v1/command/imports"
    stats = path.stat()
    with path.open("rb") as f:
        start = {
            "bytes": stats.st_size,
            "source": "auto",
            "sha256": hashlib.file_digest(f, "sha256").hexdigest(),
        }

    async def call(method, route, body=None, which=0):
        return await client.request(
            method, base + route, json=body, headers=tokens[which]
        )

    tick = time.perf_counter()
    response = await call("POST", "/upload", start)
    assert response.status_code == 200, response.text
    job = UUID(response.json()["id"])
    target = f"/{job}"
    select = {"selection": dict.fromkeys(import_jobs.KINDS)}
    with path.open("rb") as f:
        offset = 0
        while data := f.read(BLOCK_BYTES):
            part = {
                "position": offset,
                "data": base64.b64encode(data).decode(),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            res = await call("POST", target + "/upload", part)
            assert res.status_code == 200, res.text
            offset += len(data)
    for method, route, body in [
        ("POST", "/upload", start),
        ("POST", target + "/upload", part),
        ("GET", "/status", None),
        ("GET", target + "/preview", None),
        ("GET", target + "/status", None),
        ("POST", target + "/confirm", select),
        ("DELETE", target, None),
    ]:
        assert (await call(method, route, body, 1)).status_code == 401
        if route.startswith(target):
            assert (await call(method, route, body, 2)).status_code == 404
    assert (await call("GET", "/status", which=2)).json() == []
    assert (await call("POST", target + "/confirm", select)).status_code == 409
    await import_jobs.run_one(pool, objects, tenant, job)
    preview = (await call("GET", target + "/preview")).json()
    assert (
        preview["state"] == "preview"
        and preview["preview"]["counts"]["messages"] == 100000
    )
    menu = (await call("GET", target + "/preview?category=files")).json()["choices"]
    assert menu == [{"id": fixture.FILE_ID + ".dat", "label": "画像.png"}]
    assert (await call("GET", target + "/preview?category=files&offset=1")).json()[
        "choices"
    ] == []
    assert (
        await call("POST", target + "/confirm", {"selection": {"files": ["unknown"]}})
    ).status_code == 422
    select["selection"]["files"] = [menu[0]["id"]]
    assert (await call("POST", target + "/confirm", select)).json()[
        "state"
    ] == "confirmed"
    worker = multiprocessing.get_context("spawn").Process(
        target=worker_process, args=(database, objects.root, tenant, job)
    )
    worker.start()
    combined_peak = 0
    directory = import_jobs.staging_path(job)
    try:
        with tenant_scope(tenant):
            async with asyncio.timeout(120):
                while worker.is_alive():
                    combined_peak = max(
                        combined_peak, rss_kib(os.getpid()) + rss_kib(worker.pid)
                    )
                    checkpoint = await pool.fetchval(
                        "SELECT processed FROM tank.assistant_imports WHERE id=$1", job
                    )
                    if checkpoint >= 50000:
                        break
                    await asyncio.sleep(0.01)
        assert worker.is_alive() and 50000 <= checkpoint < 100001
        worker.kill()
        await asyncio.to_thread(worker.join, 10)
        assert worker.exitcode == -signal.SIGKILL
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
        worker.close()
    assert (directory / "archive.zip").is_file() and (
        directory / "preview.sqlite"
    ).is_file()
    # PostgreSQL may still be finishing a batch when the OS reaps the client.
    # Start the normal polling worker, which claims the job once that lock is released.
    async with asyncpg.create_pool(database, min_size=1, max_size=1) as admin:
        runtime = SimpleNamespace(_admin_pool=admin, pool=lambda: pool)
        recovery = asyncio.create_task(import_jobs.loop(runtime))
        try:
            async with asyncio.timeout(120):
                while True:
                    if recovery.done():
                        await recovery
                    finished = (await call("GET", target + "/status")).json()
                    if finished["state"] != "confirmed":
                        break
                    await asyncio.sleep(0.05)
        finally:
            recovery.cancel()
            with pytest.raises(asyncio.CancelledError):
                await recovery
    assert not directory.exists()
    assert finished["state"] == "complete" and finished["processed"] == 100001
    elapsed = time.perf_counter() - tick
    print(
        f"100000 messages, upload to persisted completion including restart: {elapsed:.2f}s, {100000 / elapsed:.0f} messages/s, "
        f"SIGKILL after {checkpoint} committed records, peak observed combined Python RSS "
        f"{max(combined_peak, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) / 1024:.1f} MiB"
    )
    assert (await call("POST", "/upload", start)).json()["id"] == str(job)
    assert (await call("POST", target + "/confirm", select)).json() == finished
    await import_jobs.run_one(pool, objects, tenant, job)
    assert len((await call("GET", "/status")).json()) == 1
    with tenant_scope(tenant):
        assert (
            await pool.fetchval(
                "SELECT count(*) FROM tank.assistant_import_items WHERE kind='node'"
            )
            == 100001
        )
        assert (
            await pool.fetchval(
                "SELECT count(*) FROM tank.assistant_import_items WHERE search @@ plainto_tsquery('simple','café')"
            )
            == 1
        )
        actor = command.Actor(tenant, "reader", False)
        found_threads = await command.list_threads("café", actor)
        assert [row["title"] for row in found_threads] == ["History"]
        found_items = await import_history.library(
            q="café", kind="node", offset=0, actor=actor
        )
        assert (
            len(found_items) == 1
            and found_items[0]["data"]["message"]["model"] == "archived-model-name"
        )
        memory = AsyncMock()
        memory.records.return_value = []
        monkeypatch.setattr(workspace, "_require_memory", lambda _main: memory)
        view = workspace.MemoryView(task_key="import_review")
        monkeypatch.setenv("WORKSPACE_MEMORY_ENABLED", "false")
        assert (await workspace._run_memory_view(actor, view, None))["memories"] == []
        monkeypatch.setenv("WORKSPACE_MEMORY_ENABLED", "true")
        notes = (await workspace._run_memory_view(actor, view, None))["memories"]
        assert len(notes) == 2 and all(note["review"] == "pending" for note in notes)
        edit = workspace.MemoryEdit(
            memory_id=notes[0]["id"], text=notes[0]["text"] + "!"
        )
        result = await workspace._run_memory_edit(actor, edit, None)
        assert result["updated"] and result["review"] == "pending"
        assert (await import_history.reviewed_notes(actor, notes[0]["id"]))[0][
            "text"
        ] == edit.text
        memory.remember.assert_not_awaited()
        archive_files = await import_history.library(
            q="", kind="files", offset=0, actor=actor
        )
        assert (
            len(archive_files) == 1 and archive_files[0]["data"]["name"] == "画像.png"
        )
        fid = UUID(archive_files[0]["data"]["id"])
        download = await import_history.download(job, fid, actor)
        assert (
            hashlib.sha256(
                b"".join([part async for part in download.body_iterator])
            ).hexdigest()
            == archive_files[0]["data"]["sha256"]
        )
        with pytest.raises(HTTPException) as denied:
            await import_history.download(
                job, fid, command.Actor(tenant, "another-user", False)
            )
        assert denied.value.status_code == 404
        assert not await import_history.reviewed_notes(
            command.Actor(tenant, "another-user", False)
        )
        assert (
            await pool.fetchval(
                "SELECT count(*) FROM tank.command_threads WHERE title='History'"
            )
            == 1
        )
        assert (
            await pool.fetchval(
                "SELECT count(*) FROM tank.assistant_import_items WHERE kind IN ('memories','instructions') AND data->>'review'='pending'"
            )
            == 2
        )
        assert (
            await pool.fetchval(
                "SELECT count(*) FROM tank.assistant_import_items WHERE kind='node' AND position IS NULL"
            )
            == 1
        )
    assert (await call("DELETE", target)).status_code == 200
    await import_jobs.run_one(pool, objects, tenant, job)
    assert not any(objects.root.iterdir())
    assert (await call("GET", target + "/status")).status_code == 404
    with tenant_scope(tenant):
        assert not await pool.fetchval("SELECT count(*) FROM tank.command_threads")
        assert not await pool.fetchval(
            "SELECT count(*) FROM tank.assistant_import_items"
        )


@pytest.mark.asyncio
async def test_delete_discards_archived_title_but_keeps_new_turn(service):
    _, _, pool, store, tenant = service
    with tenant_scope(tenant):
        row = await pool.fetchrow(
            """INSERT INTO tank.assistant_imports
            (tenant_id,user_id,issuer,source,bytes,sha256,state)
            VALUES($1,'reader','https://auth.tervory.com','auto',1,$2,'deleting') RETURNING *""",
            tenant,
            "0" * 64,
        )
        thread = UUID(int=456)
        title = "Imported title"
        state = {
            "import_id": str(row["id"]),
            "messages": [{"role": "user", "content": "New turn"}],
        }
        await pool.execute(
            """INSERT INTO tank.command_threads(thread_id,tenant_id,user_id,title,state,seq)
            VALUES($1,$2,'reader',$3,$4::jsonb,1)""",
            thread,
            tenant,
            title,
            import_jobs.encode(state),
        )
        await pool.execute(
            import_jobs.ITEM_SQL,
            tenant,
            row["id"],
            "conversations",
            "",
            "c",
            thread,
            None,
            title,
            "{}",
        )
        directory = import_jobs.staging_path(row["id"])
        directory.mkdir()
        (directory / "archive.zip").touch()
        await import_jobs.run_one(pool, store, tenant, row["id"])
        assert not directory.exists()
        kept = await pool.fetchrow(
            "SELECT title,state FROM tank.command_threads WHERE thread_id=$1", thread
        )
        assert kept["title"] == "New turn"
        assert import_jobs.unpack(kept["state"]) == {"messages": state["messages"]}
        assert not await pool.fetchval(
            "SELECT count(*) FROM tank.assistant_import_items"
        )
