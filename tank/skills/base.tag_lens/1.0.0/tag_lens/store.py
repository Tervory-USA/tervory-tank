"""Tag Lens uses Base's existing PostgreSQL tasks and dated records; no new schema."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
import json
import uuid

from .parser import changes
from .public_http import domain_name

KIND = "base.tag_lens"


def decoded(value):
    return json.loads(value) if isinstance(value, str) else value


class BaseStore:
    def __init__(self, pool, tenant_id):
        self.pool, self.tenant_id = pool, uuid.UUID(str(tenant_id))
        self._connection = ContextVar("tag_lens_connection", default=None)

    @asynccontextmanager
    async def _host_lock(self, conn, host):
        # Session lock releases after this hop; do not hold multiple host locks
        # until the outer record transaction commits (redirects can cross hosts).
        key = "tag-lens:host:" + host
        await conn.execute("SELECT pg_advisory_lock(hashtextextended($1,0))", key)
        try:
            await asyncio.sleep(1)
            yield
        finally:
            await conn.execute("SELECT pg_advisory_unlock(hashtextextended($1,0))", key)

    @asynccontextmanager
    async def host_slot(self, host):
        # Reuse the active record connection so concurrent workers cannot exhaust
        # a pool waiting for a second connection. Pool reset releases session
        # locks too if a connection dies or a transaction is aborted.
        active = self._connection.get()
        if active is not None:
            async with self._host_lock(active, host):
                yield
        else:
            async with self.pool.acquire() as conn:
                async with self._host_lock(conn, host):
                    yield

    async def enqueue(self, domains, run_id=None):
        domains = list(dict.fromkeys(domain_name(domain) for domain in domains))
        if not domains:
            raise ValueError("Provide at least one company domain.")
        run_id = uuid.UUID(str(run_id)) if run_id else uuid.uuid4()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", "tag-lens:run:" + str(run_id))
                old = await conn.fetchrow("SELECT tenant_id,task_type,input FROM agent_base.tasks WHERE id=$1 AND tenant_id=$2", run_id, self.tenant_id)
                if old:
                    if old["tenant_id"] != self.tenant_id or old["task_type"] != KIND or decoded(old["input"]) != {"domains": domains}:
                        raise ValueError("Run identity does not match this tenant and domain list.")
                    return str(run_id)
                inserted = await conn.fetchval("""INSERT INTO agent_base.tasks(id,tenant_id,task_type,title,input)
                    VALUES($1,$2,$3,'Tag Lens',$4::jsonb) ON CONFLICT(id) DO NOTHING RETURNING id""", run_id, self.tenant_id, KIND, json.dumps({"domains": domains}))
                if not inserted:
                    raise ValueError("Run identity does not match this tenant and domain list.")
                await conn.executemany("""INSERT INTO agent_base.records(tenant_id,task_id,batch,raw)
                    VALUES($1,$2,$3,$4::jsonb)""", [(self.tenant_id, run_id, KIND, json.dumps({"domain": domain})) for domain in domains])
        return str(run_id)

    async def _latest(self, conn, domain):
        row = await conn.fetchrow("""SELECT profile,passes FROM agent_base.records
            WHERE tenant_id=$1 AND batch=$2 AND raw->>'domain'=$3 AND status='done'
              AND profile ? 'tracking_fingerprint'
            ORDER BY updated_at DESC,id DESC LIMIT 1""", self.tenant_id, KIND, domain)
        return {"record": decoded(row["profile"])["tracking_fingerprint"], "changes": decoded(row["passes"])["changes"]} if row else {"record": None, "changes": None}

    async def get_tracking_fingerprint(self, domain):
        """Tiger calls this bound method; the tenant is fixed by authenticated setup."""
        async with self.pool.acquire() as conn:
            return await self._latest(conn, domain_name(domain))

    async def step(self, run_id, collect):
        run_id = uuid.UUID(str(run_id))
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                if not await conn.fetchval("SELECT 1 FROM agent_base.tasks WHERE tenant_id=$1 AND id=$2 AND task_type=$3", self.tenant_id, run_id, KIND):
                    raise ValueError("Tag Lens run not found for this tenant.")
                row = await conn.fetchrow("""SELECT id,raw FROM agent_base.records
                    WHERE tenant_id=$1 AND task_id=$2 AND batch=$3 AND status='queued'
                    ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1""", self.tenant_id, run_id, KIND)
                if not row:
                    return False
                domain = decoded(row["raw"])["domain"]
                # Serialize histories for a domain even when different batches overlap.
                await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", "tag-lens:domain:" + str(self.tenant_id) + ":" + domain)
                previous = await self._latest(conn, domain)
                token = self._connection.set(conn)
                try:
                    record = await collect(domain)
                finally:
                    self._connection.reset(token)
                diff = changes(previous["record"], record)
                await conn.execute("""UPDATE agent_base.records SET status='done',profile=$4::jsonb,passes=$5::jsonb,
                    updated_at=clock_timestamp() WHERE tenant_id=$1 AND task_id=$2 AND id=$3 AND batch=$6""",
                    self.tenant_id, run_id, row["id"], json.dumps({"tracking_fingerprint": record}), json.dumps({"changes": diff}), KIND)
                # Cancellation/process death rolls the record back to queued. A committed
                # result is never fetched again on resume; no lease or reset is necessary.
                return True

    async def status(self, run_id):
        run_id = uuid.UUID(str(run_id))
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                if not await conn.fetchval("SELECT 1 FROM agent_base.tasks WHERE tenant_id=$1 AND id=$2 AND task_type=$3", self.tenant_id, run_id, KIND):
                    raise ValueError("Tag Lens run not found for this tenant.")
                rows = await conn.fetch("""SELECT raw,profile,passes,status FROM agent_base.records
                    WHERE tenant_id=$1 AND task_id=$2 AND batch=$3 ORDER BY created_at,id""", self.tenant_id, run_id, KIND)
                done = all(row["status"] == "done" for row in rows)
                if done:
                    await conn.execute("""UPDATE agent_base.tasks SET status='done',finished_at=coalesce(finished_at,now())
                        WHERE tenant_id=$1 AND id=$2 AND task_type=$3""", self.tenant_id, run_id, KIND)
                return {"run_id": str(run_id), "status": "done" if done else "queued", "pending": sum(row["status"] != "done" for row in rows),
                        "records": [{**decoded(row["profile"])["tracking_fingerprint"], "changes": decoded(row["passes"])["changes"]}
                                    for row in rows if row["status"] == "done"]}
