"""Offline benchmark of the complete preview over a new, empty Base dataset."""

import asyncio
import csv
import json
import resource
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import exchange_jobs as jobs
import pgserver
from command import Actor
from exchange_registry import get_kind
from exchange_routes import Mapping
from tenant_db import TenantPool, tenant_scope


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data = root / "records.csv"
        with data.open("w", newline="") as f:
            out = csv.writer(f)
            out.writerow(["id", "batch", "raw"])
            for i in range(1_000_000):
                out.writerow(
                    [str(UUID(int=i + 1)), "benchmark", json.dumps({"number": i})]
                )
        server = pgserver.get_server(root / "pg", cleanup_mode="delete")
        native = await asyncpg.create_pool(server.get_uri(), min_size=1, max_size=4)
        ddl = (
            (Path(__file__).resolve().parents[2] / "tank/schema.sql")
            .read_text()
            .split(
                "-- Tenant-scoped data exchange jobs, immutable preview rows and reusable column maps.",
                1,
            )[1]
            .split("-- End of data exchange schema.", 1)[0]
        )
        await native.execute(
            "CREATE SCHEMA tank; CREATE TABLE tank.command_threads (tenant_id uuid); ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY"
        )
        await native.execute(ddl)
        await native.execute(
            "CREATE ROLE preview_user LOGIN; GRANT USAGE ON SCHEMA tank TO preview_user; GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA tank TO preview_user"
        )
        scoped = await asyncpg.create_pool(
            server.get_uri(), user="preview_user", min_size=1, max_size=4
        )
        pool = TenantPool(scoped)
        actor = Actor(uuid4(), str(uuid4()), False, tenant_admin=True)
        job = uuid4()

        class Disk:
            async def put(self, tenant, category, name, raw):
                (root / name.split("/")[-1]).write_bytes(raw)

            async def get(self, tenant, category, name):
                return (root / name.split("/")[-1]).read_bytes()

            async def close(self):
                pass

        async def authorize(identity, mode):
            return identity

        async def records(identity):
            for row in ():
                yield row

        base = replace(get_kind("records"), authorize=authorize, records=records)
        jobs.uploads = Disk
        jobs.db = lambda: pool
        jobs.get_kind = lambda name: base
        with tenant_scope(actor.tenant_id):
            await pool.execute(
                "INSERT INTO tank.exchange_jobs(tenant_id,id,owner_id,kind,format,size_bytes) VALUES ($1,$2,$3,'records','csv',$4)",
                actor.tenant_id,
                job,
                actor.user_id,
                data.stat().st_size,
            )
            offset = 0
            start = time.perf_counter()
            with data.open("rb") as f:
                while chunk := f.read(512 * 1024):
                    offset = await jobs.part(actor, job, offset, chunk)
            uploaded = time.perf_counter()
            result = await jobs.preview(actor, job, Mapping())
            end = time.perf_counter()
        assert result["totals"] == {
            "new": 1_000_000,
            "updated": 0,
            "unchanged": 0,
            "rejected": 0,
        }
        print(
            json.dumps(
                {
                    "rows": 1_000_000,
                    "bytes": offset,
                    "upload_seconds": uploaded - start,
                    "preview_seconds": end - uploaded,
                    "preview_rows_per_second": round(1_000_000 / (end - uploaded)),
                    "peak_application_rss_mib": resource.getrusage(
                        resource.RUSAGE_SELF
                    ).ru_maxrss
                    / 1024,
                }
            )
        )
        await scoped.close()
        await native.close()


if __name__ == "__main__":
    asyncio.run(main())
