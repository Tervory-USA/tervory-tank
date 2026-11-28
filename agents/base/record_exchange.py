"""Transactional import of Base's raw records. Enrichment remains a separate run."""
import hashlib
import json
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from room import INSERT_RECORD


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    batch: str = Field(min_length=1, max_length=120)
    raw: dict


class Mutation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: UUID
    import_id: UUID
    row_number: int = Field(gt=0)
    record_id: UUID | None = None
    values: Record | None = None
    undo: bool = False


async def snapshot(conn, tenant, ident):
    return await conn.fetchval("""SELECT to_jsonb(r)::text FROM agent_base.records r
        WHERE tenant_id=$1 AND id=$2 FOR UPDATE""", tenant, ident)


async def mutate(pool, body):
    tenant, job, n = body.tenant_id, body.import_id, body.row_number
    digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1::uuid::text || ':' || $2::uuid::text || ':' || $3::bigint::text, 0))",
            tenant, job, n,
        )
        if not await conn.fetchval("SELECT to_regclass('agent_base.record_exchange') IS NOT NULL"):
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('agent_base.record_exchange',0))")
            await conn.execute(Path(__file__).with_name("exchange.sql").read_text())
            if not await conn.fetchval("SELECT to_regclass('agent_base.record_exchange') IS NOT NULL"):
                raise HTTPException(503, "Base import requires tenant isolation")
        receipt = await conn.fetchrow("SELECT * FROM agent_base.record_exchange WHERE tenant_id=$1 AND import_id=$2 AND row_number=$3",
                                      tenant, job, n)
        if body.undo:
            if receipt is None or body.record_id != receipt["record_id"] or body.values is not None:
                raise HTTPException(409, "Import record unavailable")
            if receipt["undone"]:
                return {"id": body.record_id}
            current = await snapshot(conn, tenant, body.record_id)
            if current != receipt["after_value"]:
                raise HTTPException(409, "Record changed since import")
            before = receipt["before_value"]
            if before is None:
                await conn.execute("DELETE FROM agent_base.records WHERE tenant_id=$1 AND id=$2", tenant, body.record_id)
            else:
                await conn.execute("""UPDATE agent_base.records r SET batch=b.batch,raw=b.raw,profile=b.profile,
                    passes=b.passes,confidence=b.confidence,status=b.status,error=b.error,updated_at=b.updated_at
                    FROM jsonb_populate_record(NULL::agent_base.records,$3::jsonb) b
                    WHERE r.tenant_id=$1 AND r.id=$2""", tenant, body.record_id, before)
            await conn.execute("UPDATE agent_base.record_exchange SET undone=true WHERE tenant_id=$1 AND import_id=$2 AND row_number=$3", tenant, job, n)
            return {"id": body.record_id}
        if receipt:
            if receipt["undone"] or receipt["digest"] != digest:
                raise HTTPException(409, "Import row changed")
            return {"id": receipt["record_id"]}
        values = body.values
        if values is None or (body.record_id and body.record_id != values.id):
            raise HTTPException(422, "Invalid Base record")
        before = await snapshot(conn, tenant, values.id)
        if bool(before) != bool(body.record_id):
            raise HTTPException(409, "Base record changed")
        if before is None:
            await conn.execute(INSERT_RECORD, tenant, None, values.batch, json.dumps(values.raw), values.id, "imported")
        else:
            saved = json.loads(before)
            if saved["task_id"] and saved["status"] in {"queued", "running"}:
                raise HTTPException(409, "Base record is being enriched")
            await conn.execute("""UPDATE agent_base.records SET batch=$3, raw=$4::jsonb,profile='{}',passes='{}',
                confidence=0,status='imported',error=NULL,updated_at=now() WHERE tenant_id=$1 AND id=$2""",
                               tenant, values.id, values.batch, json.dumps(values.raw))
        await conn.execute("""INSERT INTO agent_base.record_exchange(tenant_id,import_id,row_number,record_id,digest,before_value,after_value)
            VALUES($1,$2,$3,$4,$5,$6,$7)""", tenant, job, n, values.id, digest, before, await snapshot(conn, tenant, values.id))
        return {"id": values.id}
