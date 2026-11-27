"""Preview and run registered product writes from immutable, tenant-owned job rows."""

import asyncio
import hashlib
import json
import logging
import sqlite3
from itertools import chain, islice
from tempfile import TemporaryFile
from typing import Annotated
from uuid import uuid4

from command import Actor, db, identity, unpack
from exchange_registry import access, get_kind, suggest
from fastapi import Depends, HTTPException
from storage import MAX_OBJECT_BYTES, uploads
from tenant_db import tenant_scope, tenant_transaction
from trigger_signin_config import issuer

LOG = logging.getLogger(__name__)


_SCHEMA_READY = """
    SELECT count(*) = 8 AND bool_and(relrowsecurity AND relforcerowsecurity)
      FROM pg_class
     WHERE relnamespace = to_regnamespace('tank')
       AND relname IN ('exchange_jobs', 'exchange_parts', 'exchange_rows', 'exchange_maps',
                       'exchange_exports', 'exchange_sources', 'exchange_writebacks', 'exchange_patches')
"""


async def exchange_identity(actor: Annotated[Actor, Depends(identity)]):
    with tenant_scope(actor.tenant_id):
        if not await db().fetchval(_SCHEMA_READY):
            raise HTTPException(503, "Data exchange requires tenant isolation")
    return actor


exchange_actor = Depends(exchange_identity)


async def owned(conn, actor, job, lock=False):
    query = "SELECT * FROM tank.exchange_jobs WHERE tenant_id=$1 AND id=$2 AND owner_id=$3 AND issuer=$4"
    row = await conn.fetchrow(
        query + (" FOR UPDATE" if lock else ""),
        actor.tenant_id,
        job,
        actor.user_id,
        issuer(),
    )
    if not row:
        raise HTTPException(404, "Import unavailable")
    return row


async def part(actor, job, offset, data):
    if not data or len(data) > MAX_OBJECT_BYTES:
        raise HTTPException(413, "Upload parts must contain 1 byte to 32 MiB")
    tenant = actor.tenant_id
    name = f"exchange/{job}/{offset}-{hashlib.sha256(data).hexdigest()}"
    async with tenant_transaction(db()) as conn:
        row = await owned(conn, actor, job, True)
        if offset < row["received"]:
            saved = await conn.fetchval(
                "SELECT object_name FROM tank.exchange_parts WHERE tenant_id=$1 AND job_id=$2 AND byte_offset=$3",
                tenant,
                job,
                offset,
            )
            if saved == name:
                return row["received"]
        if row["state"] != "uploading" or offset != row["received"]:
            raise HTTPException(409, "Upload offset changed")
        if offset + len(data) > row["size_bytes"]:
            raise HTTPException(413, "Part exceeds declared upload size")
        store = uploads()
        try:
            await store.put(str(tenant), "uploads", name, data)
        finally:
            await store.close()
        await conn.execute(
            "INSERT INTO tank.exchange_parts VALUES ($1,$2,$3,$4,$5)",
            tenant,
            job,
            offset,
            len(data),
            name,
        )
        return await conn.fetchval(
            "UPDATE tank.exchange_jobs SET received=received+$3 WHERE tenant_id=$1 AND id=$2 RETURNING received",
            tenant,
            job,
            len(data),
        )


async def _source(conn, job, file):
    store = uploads()
    try:
        async for part_row in conn.cursor(
            "SELECT object_name,size_bytes FROM tank.exchange_parts WHERE tenant_id=$1 AND job_id=$2 ORDER BY byte_offset",
            job["tenant_id"],
            job["id"],
        ):
            name = part_row["object_name"]
            data = await store.get(str(job["tenant_id"]), "uploads", name)
            if len(data) != part_row["size_bytes"] or not name.endswith(
                "-" + hashlib.sha256(data).hexdigest()
            ):
                raise ValueError("Upload part changed")
            file.write(data)
    finally:
        await store.close()
    if file.tell() != job["size_bytes"]:
        raise ValueError("Upload length changed")
    file.seek(0)


def classify(kind, index, source, mapping, error):
    from exchange_formats import scalar

    if error:
        return "rejected", None, None, error
    try:
        data = kind.values({k: scalar(v) for k, v in source.items()}, mapping)
        key = kind.key(data)
        seen = index.execute("INSERT OR IGNORE INTO seen VALUES (?)", (key,))
        if not seen.rowcount:
            raise ValueError("Duplicate match key in upload")
        matches = index.execute(
            "SELECT data FROM existing WHERE key=? LIMIT 2", (key,)
        ).fetchall()
        if len(matches) > 1:
            raise ValueError("Multiple existing records have this match key")
        operation, record_id = "new", None
        if matches:
            existing = json.loads(matches[0][0])
            record_id = str(existing["id"])
            operation = (
                "unchanged"
                if all(existing.get(k) == v for k, v in data.items())
                else "updated"
            )
        return operation, record_id, json.dumps(data, allow_nan=False), None
    except (TypeError, ValueError) as exc:
        return "rejected", None, None, str(exc)


async def preview(actor, job_id, options):
    from exchange_formats import read_rows, scalar

    async with tenant_transaction(db()) as conn:
        job = await owned(conn, actor, job_id, True)
        if (
            job["state"] not in {"uploading", "preview"}
            or job["received"] != job["size_bytes"]
        ):
            raise HTTPException(409, "Import is not ready for preview")
        kind = get_kind(job["kind"])
        await access(actor, kind, "import")
        with TemporaryFile() as file:
            await _source(conn, job, file)
            with read_rows(
                file,
                job["format"],
                encoding=options.encoding,
                delimiter=options.delimiter,
                expanded_limit=MAX_OBJECT_BYTES if job["format"] == "xlsx" else None,
            ) as (info, rows):
                sample = list(islice(rows, 32))
                good = [row for row, error in sample if error is None]
                key = json.dumps(sorted({k for row in good for k in row}))
                saved = await conn.fetchval(
                    "SELECT mapping FROM tank.exchange_maps WHERE tenant_id=$1 AND owner_id=$2 AND kind=$3 AND headers=$4 AND issuer=$5",
                    actor.tenant_id,
                    actor.user_id,
                    kind.name,
                    key,
                    issuer(),
                )
                mapping = options.mapping
                if mapping is None:
                    mapping = unpack(saved) if saved else suggest(kind, good)
                if (
                    set(mapping) - set(json.loads(key))
                    or set(mapping.values()) - kind.fields.keys()
                    or len(mapping) != len(set(mapping.values()))
                ):
                    raise ValueError("Invalid column mapping")
                info.update(mapping=mapping, columns=json.loads(key))
                index = sqlite3.connect("")
                try:
                    index.executescript(
                        "CREATE TABLE existing(key TEXT,data TEXT); CREATE INDEX by_key ON existing(key); CREATE TABLE seen(key TEXT PRIMARY KEY)"
                    )
                    async for record in kind.records(actor):
                        try:
                            match = kind.key(record)
                        except ValueError:
                            continue
                        index.execute(
                            "INSERT INTO existing VALUES (?,?)",
                            (match, json.dumps(record, default=scalar)),
                        )
                    await conn.execute(
                        "DELETE FROM tank.exchange_rows WHERE tenant_id=$1 AND job_id=$2",
                        actor.tenant_id,
                        job_id,
                    )
                    batch = []
                    for number, (source, error) in enumerate(chain(sample, rows), 1):
                        op, record_id, data, reason = classify(
                            kind, index, source, mapping, error
                        )
                        if kind.validate_remote and op != "rejected":
                            try:
                                await kind.validate_remote(actor, json.loads(data))
                            except HTTPException as exc:
                                if exc.status_code not in {400, 422}:
                                    raise
                                op, record_id, data, reason = (
                                    "rejected",
                                    None,
                                    None,
                                    str(exc.detail),
                                )
                        batch.append(
                            (
                                actor.tenant_id,
                                job_id,
                                number,
                                op,
                                record_id,
                                data,
                                reason,
                            )
                        )
                        if len(batch) == 1024:
                            await _save_rows(conn, batch)
                            batch.clear()
                    if batch:
                        await _save_rows(conn, batch)
                finally:
                    index.close()
        await conn.execute(
            "INSERT INTO tank.exchange_maps VALUES ($1,$2,$3,$4,$5::jsonb,$6) ON CONFLICT (tenant_id,owner_id,kind,headers,issuer) DO UPDATE SET mapping=excluded.mapping",
            actor.tenant_id,
            actor.user_id,
            kind.name,
            key,
            json.dumps(mapping),
            issuer(),
        )
        await conn.execute(
            "UPDATE tank.exchange_jobs SET state='preview', version=$3, meta=$4::jsonb WHERE tenant_id=$1 AND id=$2",
            actor.tenant_id,
            job_id,
            uuid4(),
            json.dumps(info),
        )
    return await progress(actor, job_id)


async def _save_rows(conn, rows):
    await conn.executemany(
        "INSERT INTO tank.exchange_rows(tenant_id,job_id,row_number,operation,record_id,payload,reason) VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7)",
        rows,
    )


async def progress(actor, job_id):
    async with tenant_transaction(db()) as conn:
        job = await owned(conn, actor, job_id)
        await access(actor, get_kind(job["kind"]), "import")
        counts = await conn.fetch(
            "SELECT operation,state,count(*) AS n FROM tank.exchange_rows WHERE tenant_id=$1 AND job_id=$2 GROUP BY operation,state",
            actor.tenant_id,
            job_id,
        )
    totals = dict.fromkeys(("new", "updated", "unchanged", "rejected"), 0)
    for count in counts:
        totals[count["operation"]] += count["n"]
    return {
        "totals": totals,
        "id": job_id,
        "kind": job["kind"],
        "state": job["state"],
        "received": job["received"],
        "size": job["size_bytes"],
        "format": job["format"],
        "version": job["version"],
        "metadata": unpack(job["meta"]),
        "error": job["error"],
        "counts": [dict(c) for c in counts],
    }


async def confirm(actor, job_id, version, undo):
    async with tenant_transaction(db()) as conn:
        job = await owned(conn, actor, job_id, True)
        actor = await access(actor, get_kind(job["kind"]), "import")
        if job["version"] != version:
            raise HTTPException(409, "Preview changed")
        state = job["state"]
        target = "undoing" if undo else "running"
        if state in {target, "undone" if undo else "complete"}:
            return
        allowed = {"complete", "undo_failed"} if undo else {"preview", "failed"}
        if state not in allowed:
            raise HTTPException(409, "Import state changed")
        await conn.execute(
            "UPDATE tank.exchange_jobs SET state=$3,error=NULL,approved_admin=$4,approved_founder=$5 WHERE tenant_id=$1 AND id=$2",
            actor.tenant_id,
            job_id,
            target,
            actor.tenant_admin,
            actor.founder,
        )


async def step(pool, tenant, job_id):
    async with tenant_transaction(pool) as conn:
        job = await conn.fetchrow(
            "SELECT * FROM tank.exchange_jobs WHERE tenant_id=$1 AND id=$2 AND state IN ('running','undoing') FOR UPDATE SKIP LOCKED",
            tenant,
            job_id,
        )
        if not job:
            return False
        undo = job["state"] == "undoing"
        direction = "DESC" if undo else "ASC"
        row = await conn.fetchrow(
            "SELECT * FROM tank.exchange_rows WHERE tenant_id=$1 AND job_id=$2 AND operation IN ('new','updated') AND state=$3 ORDER BY row_number "
            + direction
            + " LIMIT 1",
            tenant,
            job_id,
            "applied" if undo else "pending",
        )
        if not row:
            await conn.execute(
                "UPDATE tank.exchange_jobs SET state=$3 WHERE tenant_id=$1 AND id=$2",
                tenant,
                job_id,
                "undone" if undo else "complete",
            )
            return False
        kind = get_kind(job["kind"])
        actor = Actor(
            tenant,
            job["owner_id"],
            job["approved_founder"],
            tenant_admin=job["approved_admin"],
        )
        from trigger_signin_config import _issuer

        context = _issuer.set(job["issuer"])
        try:
            actor = await access(actor, kind, "import")
            ident = await kind.write(
                actor,
                job_id,
                row["row_number"],
                {**row, "values": unpack(row["payload"])},
                undo,
            )
        except Exception as exc:
            if (
                not undo
                and isinstance(exc, HTTPException)
                and exc.status_code in {409, 422}
            ):
                await conn.execute(
                    """UPDATE tank.exchange_rows SET operation='rejected',reason=$4
                    WHERE tenant_id=$1 AND job_id=$2 AND row_number=$3""",
                    tenant,
                    job_id,
                    row["row_number"],
                    "Product refused the confirmed row",
                )
                return True
            # Never persist upstream bodies or connection settings.
            await conn.execute(
                "UPDATE tank.exchange_jobs SET state=$3,error=$4 WHERE tenant_id=$1 AND id=$2",
                tenant,
                job_id,
                "undo_failed" if undo else "failed",
                f"Row {row['row_number']}: {type(exc).__name__}",
            )
            return False
        finally:
            _issuer.reset(context)
        await conn.execute(
            "UPDATE tank.exchange_rows SET state=$4,record_id=$5 WHERE tenant_id=$1 AND job_id=$2 AND row_number=$3",
            tenant,
            job_id,
            row["row_number"],
            "undone" if undo else "applied",
            str(ident),
        )
        return True


async def loop(tank):
    while True:
        jobs = []
        try:
            with tenant_scope(None, administrative=True):
                if not await tank.pool().fetchval(_SCHEMA_READY):
                    await asyncio.sleep(30)
                    continue
                jobs = await tank.pool().fetch(
                    "SELECT tenant_id,id FROM tank.exchange_jobs WHERE state IN ('running','undoing') ORDER BY created_at"
                )
            for job in jobs:
                with tenant_scope(job["tenant_id"]):
                    await step(tank.pool(), job["tenant_id"], job["id"])
        except Exception as exc:
            LOG.warning("Exchange worker failed: %s", type(exc).__name__)
            await asyncio.sleep(1)
        await asyncio.sleep(0 if jobs else 1)
