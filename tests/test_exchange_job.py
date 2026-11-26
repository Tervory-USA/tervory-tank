import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import asyncpg
import command
import exchange_crm
import exchange_jobs as jobs
import exchange_routes as routes
import exchange_sync as sync
import httpx
import pgserver
import pytest
from exchange_registry import get_kind
from fastapi import FastAPI, HTTPException
from tenant_db import TenantPool, bind_tenant_endpoints, tenant_scope

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio
async def test_upload_preview_confirm_restart_undo_and_rls(tmp_path, monkeypatch):
    server = pgserver.get_server(tmp_path / "pg", cleanup_mode="delete")
    dsn = server.get_uri()
    setup = await asyncpg.connect(dsn)
    ddl = (
        (ROOT / "tank/schema.sql")
        .read_text()
        .split(
            "-- Tenant-scoped data exchange jobs, immutable preview rows and reusable column maps.",
            1,
        )[1]
        .split("-- End of data exchange schema.", 1)[0]
    )
    await setup.execute(
        "CREATE SCHEMA tank; CREATE TABLE tank.command_threads (tenant_id uuid)"
    )
    await setup.execute(ddl)
    assert not await setup.fetchval(jobs._SCHEMA_READY)
    assert not await setup.fetchval(
        "SELECT to_regclass('tank.exchange_jobs') IS NOT NULL"
    )
    await setup.execute((ROOT / "db/migrations/tenant_rls/tank.sql").read_text())
    assert await setup.fetchval(jobs._SCHEMA_READY)
    await setup.execute(ddl)
    await setup.execute(
        "CREATE ROLE exchange_test LOGIN; GRANT USAGE ON SCHEMA tank TO exchange_test; GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA tank TO exchange_test"
    )
    raw = await asyncpg.create_pool(dsn, user="exchange_test", min_size=1, max_size=4)
    pool = TenantPool(raw)
    actor = command.Actor(uuid4(), str(uuid4()), True, tenant_admin=True)
    tenant = actor.tenant_id
    other = command.Actor(uuid4(), str(uuid4()), True, tenant_admin=True)
    caller = [actor]
    data = (ROOT / "tests/fixtures/exchange/job_input.csv").read_bytes()
    existing = json.loads(
        (ROOT / "tests/fixtures/exchange/existing_contacts.json").read_text()
    )
    for row in existing:
        row["id"] = str(uuid4())
    committed = {}
    original = [dict(r) for r in existing]
    blobs = {}

    class Store:
        async def close(self):
            pass

        async def put(self, t, cat, name, contents):
            blobs[t, cat, name] = contents

        async def get(self, t, cat, name):
            return blobs[t, cat, name]

    async def auth(a, mode):
        return a

    async def records(a):
        for row in existing:
            yield row

    stop = [True]
    refuse = set()

    async def write(a, job, n, entry, undo):
        if str(job) in refuse:
            raise HTTPException(409, "Contact changed")
        if undo:
            ident, before = committed[job, n]
            existing[:] = [r for r in existing if r["id"] != ident]
            if before:
                existing.append(before)
            return ident
        if (job, n) not in committed:
            ident = str(entry["record_id"] or uuid4())
            before = next((r.copy() for r in existing if r["id"] == ident), None)
            existing[:] = [r for r in existing if r["id"] != ident]
            existing.append({"id": ident, **entry["values"]})
            committed[job, n] = ident, before
            if stop and stop.pop():
                raise asyncio.CancelledError()
        return committed[job, n][0]

    kind = replace(get_kind("contacts"), authorize=auth, records=records, write=write)
    monkeypatch.setattr(exchange_crm, "registrations", lambda: [kind])
    monkeypatch.setattr(jobs, "uploads", Store)
    for module in [jobs, routes, sync]:
        monkeypatch.setattr(module, "db", lambda: pool)
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(sync.router)
    app.dependency_overrides[command.identity] = lambda: caller[0]
    bind_tenant_endpoints(app)
    prefix = "/v1/command/exchange"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        start = await api.post(
            prefix + "/imports",
            json={"kind": "contacts", "format": "csv", "size": len(data)},
        )
        assert start.status_code == 201, start.text
        job = start.json()["id"]
        url = prefix + "/imports/" + job
        for offset, block in [(0, data[:15]), (0, data[:15]), (15, data[15:])]:
            assert (
                await api.put(url + "/parts", params={"offset": offset}, content=block)
            ).is_success
        p = await api.post(url + "/preview", json={})
        assert p.is_success, p.text
        suggested = p.json()["metadata"]["mapping"]
        edited = {**suggested, "Memo": "description"}
        q = (await api.post(url + "/preview", json={"mapping": edited})).json()
        assert (
            await api.post(url + "/confirm", json={"version": p.json()["version"]})
        ).status_code == 409
        assert {c["operation"]: c["n"] for c in q["counts"]} == {
            "new": 1,
            "updated": 1,
            "unchanged": 1,
            "rejected": 2,
        }
        rejects = (await api.get(url + "/rejected")).json()
        assert [r["row_number"] for r in rejects] == [4, 5] and all(
            r["reason"] for r in rejects
        )
        with tenant_scope(tenant):
            assert not await jobs.step(pool, tenant, job)
        assert existing == original
        caller[0] = other
        assert (await api.get(url)).status_code == 404
        assert (
            await api.post(url + "/undo", json={"version": q["version"]})
        ).status_code == 404
        with tenant_scope(other.tenant_id):
            for name in ("jobs", "parts", "rows", "maps"):
                assert (
                    await pool.fetchval(f"SELECT count(*) FROM tank.exchange_{name}")
                    == 0
                )
        caller[0] = actor
        assert (
            await api.post(url + "/confirm", json={"version": q["version"]})
        ).status_code == 202
        with tenant_scope(tenant):
            with pytest.raises(asyncio.CancelledError):
                await jobs.step(pool, tenant, job)
            while await jobs.step(pool, tenant, job):
                continue
        assert len(existing) == 3
        assert (await api.get(url)).json()["state"] == "complete"
        caller[0] = replace(actor, tenant_admin=False)
        assert (await api.get(prefix + "/exports/contacts")).status_code == 403
        caller[0] = actor
        exported = await api.post(
            prefix + "/exports/contacts",
            json={"format": "json", "filters": {"description": "create"}},
        )
        assert exported.is_success and len(exported.json()) == 1
        with tenant_scope(tenant):
            assert (
                await pool.fetchval(
                    "SELECT row_count FROM tank.exchange_exports WHERE complete"
                )
                == 1
            )
        assert (
            await api.post(url + "/undo", json={"version": q["version"]})
        ).status_code == 202
        with tenant_scope(tenant):
            while await jobs.step(pool, tenant, job):
                continue
        assert sorted(existing, key=lambda r: r["id"]) == sorted(
            original, key=lambda r: r["id"]
        )
        connection = uuid4()
        remote = existing[0].copy()
        calls = []

        @asynccontextmanager
        async def connector_client(actor, link):
            assert actor.tenant_id == tenant and link == connection
            yield object(), "hubspot"

        async def pull(api, vendor):
            yield "1001", {k: remote[k] for k in ("first_name", "last_name", "email")}
            yield (
                "1002",
                {
                    **{k: existing[1][k] for k in ("first_name", "email")},
                    "last_name": remote["last_name"],
                },
            )

        async def push(api, vendor, remote_id, changes):
            calls.append((remote_id, changes))

        monkeypatch.setattr(sync, "client", connector_client)
        monkeypatch.setattr(sync, "contacts", pull)
        monkeypatch.setattr(sync, "patch_contact", push)
        link = await api.post(prefix + f"/connections/{connection}/imports")
        assert link.status_code == 201, link.text
        sync_id = link.json()["id"]
        sync_url = prefix + "/imports/" + sync_id
        q = (await api.post(sync_url + "/preview", json={})).json()
        assert q["totals"]["unchanged"] == q["totals"]["updated"] == 1
        refuse.add(sync_id)
        await api.post(sync_url + "/confirm", json={"version": q["version"]})
        with tenant_scope(tenant):
            assert await jobs.step(pool, tenant, sync_id)
            assert not await jobs.step(pool, tenant, sync_id)
        existing[0]["last_name"] = existing[1]["last_name"]
        proposal = (await api.post(sync_url + "/writeback")).json()
        assert proposal["changes"] == 1 and not calls
        approve = sync_url + "/writeback/" + proposal["run"] + "/confirm"
        caller[0] = other
        assert (await api.post(approve)).status_code == 404
        caller[0] = actor
        assert (await api.post(approve)).is_success
        assert (await api.post(approve)).is_success
        assert calls == [("1001", {"last_name": existing[1]["last_name"]})]
        tables = (
            "jobs",
            "parts",
            "rows",
            "maps",
            "exports",
            "sources",
            "writebacks",
            "patches",
        )
        for table in tables:
            assert await setup.fetchval(
                "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid=$1::regclass",
                "tank.exchange_" + table,
            )
            with tenant_scope(other.tenant_id):
                assert (
                    await pool.fetchval(f"SELECT count(*) FROM tank.exchange_{table}")
                    == 0
                )
            with tenant_scope(tenant):
                assert (
                    await pool.fetchval(f"SELECT count(*) FROM tank.exchange_{table}")
                    > 0
                )
    await raw.close()
    await setup.close()
