"""Read-only history projection. Imported role and content never enter Command's execution state."""

import asyncio
from uuid import UUID, uuid5

import command
import embedding_cache
import storage
import trigger_signin_config
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from import_archive import BLOCK_BYTES
from import_jobs import file_part, unpack
from semantic_encoder import DIMENSIONS, EMBED_MODEL_ID

ACTOR = Depends(command.identity)
router = APIRouter(prefix="/v1/command/import-library")
OWNED = """ FROM tank.assistant_import_items i JOIN tank.assistant_imports j
    ON j.id=i.import_id AND j.tenant_id=i.tenant_id
    WHERE j.tenant_id=$1 AND j.user_id=$2 AND j.issuer=$3 AND j.state='complete' AND i.kind<>'choice' """


def args(actor):
    return actor.tenant_id, actor.user_id, trigger_signin_config.issuer()


def file_index(rows):
    names = {}
    for row in rows:
        name = row["source_id"]
        info = unpack(row["data"])
        record = {
            "attachment_id": info["id"],
            "name": info.get("name", name),
            "size": info["bytes"],
            "import_id": str(row["import_id"]),
        }
        names[name] = record
        basename = name.rsplit("/", 1)[-1]
        # Resolve member names and exact provider ids without matching across tenants or archives.
        for alias in {
            basename,
            basename.split(".", 1)[0],
            basename.split("-", 2)[0] + "-" + basename.split("-", 2)[1]
            if basename.startswith("file-") and basename.count("-") >= 2
            else basename,
        }:
            names[alias] = (
                record if alias not in names or names[alias] == record else None
            )
    return names


async def history(conn, actor, thread, jid):
    files = await conn.fetch(
        "SELECT i.import_id,i.source_id,i.data"
        + OWNED
        + " AND i.import_id=$4 AND i.kind='files'",
        *args(actor),
        UUID(jid),
    )
    lookup = file_index(files)
    rows = await conn.fetch(
        "SELECT i.source_id,i.data,i.position"
        + OWNED
        + " AND i.thread_id=$4 AND i.kind='node' AND i.position IS NOT NULL ORDER BY i.position",
        *args(actor),
        thread,
    )
    result = []
    for row in rows:
        msg = unpack(row["data"])["message"]
        if not msg:
            continue
        attachments = []
        for ref in msg["files"]:
            item = lookup.get(
                ref.removeprefix("sediment://").removeprefix("file-service://")
            )
            if item and item not in attachments:
                attachments.append(item)
        result.append(
            {
                "message_id": str(uuid5(thread, row["source_id"])),
                "content": msg["text"],
                "role": msg["role"],
                "created_at": msg["created"],
                "model": msg["model"],
                "attachments": attachments,
            }
        )
    return result


@router.get("")
async def library(
    q: str = "",
    kind: str = "",
    offset: int = Query(default=0, ge=0),
    actor: command.Actor = ACTOR,
):
    vectors = (
        await asyncio.to_thread(embedding_cache.lookup, EMBED_MODEL_ID, [q], DIMENSIONS)
        if q
        else {}
    )
    # Cache misses fall back to indexed lexical search without a provider call.
    rows = await command.db().fetch(
        "SELECT i.import_id,i.kind,i.scope,i.source_id,i.text_value,i.thread_id,i.data"
        + OWNED
        + """ AND ($4='' OR i.kind=$4) AND ($5='' OR i.search @@ plainto_tsquery('simple',$5)
            OR ($7::real[] IS NOT NULL AND i.embedding IS NOT NULL AND
                (SELECT sum(a*b) FROM unnest(i.embedding,$7::real[]) AS components(a,b)) >= 0.90))
        ORDER BY (i.search @@ plainto_tsquery('simple',$5)) DESC,i.import_id,i.kind,i.scope,i.source_id
        OFFSET $6 LIMIT 100""",
        *args(actor),
        kind,
        q,
        offset,
        vectors.get(q),
    )
    return [{**dict(row), "data": unpack(row["data"])} for row in rows]


async def reviewed_notes(actor, memory_id=None):
    rows = await command.db().fetch(
        "SELECT i.data->>'memory_id' AS id,i.text_value AS text,i.kind"
        + OWNED
        + """ AND i.kind IN ('instructions','memories') AND ($4::text IS NULL OR i.data->>'memory_id'=$4)
        ORDER BY i.import_id,i.source_id""",
        *args(actor),
        memory_id,
    )
    if memory_id and not rows:
        raise HTTPException(404)
    return [{**dict(row), "review": "pending"} for row in rows]


async def change_review_note(actor, memory_id, text=None):
    ownership = """ FROM tank.assistant_imports j WHERE i.import_id=j.id AND i.tenant_id=j.tenant_id AND
        j.tenant_id=$1 AND j.user_id=$2 AND j.issuer=$3 AND j.state='complete'
        AND i.kind IN ('instructions','memories') AND i.data->>'memory_id'=$4 RETURNING i.source_id"""
    if text is None:
        sql = "DELETE FROM tank.assistant_import_items i" + ownership.replace(
            " FROM ", " USING ", 1
        )
        result = await command.db().fetchval(sql, *args(actor), memory_id)
    else:
        result = await command.db().fetchval(
            "UPDATE tank.assistant_import_items i SET text_value=$5" + ownership,
            *args(actor),
            memory_id,
            text,
        )
    if result is None:
        raise HTTPException(404)


@router.get("/{job}/files/{file_id}")
async def download(job: UUID, file_id: UUID, actor: command.Actor = ACTOR):
    row = await command.db().fetchrow(
        "SELECT i.data"
        + OWNED
        + " AND i.import_id=$4 AND i.kind='files' AND i.data->>'id'=$5",
        *args(actor),
        job,
        str(file_id),
    )
    if row is None:
        raise HTTPException(404)
    size = unpack(row["data"])["bytes"]

    async def chunks():
        store = storage.uploads()
        try:
            for offset in range(0, size, BLOCK_BYTES):
                yield await store.get(
                    str(actor.tenant_id), "uploads", file_part(job, file_id, offset)
                )
        finally:
            await store.close()

    return StreamingResponse(
        chunks(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Length": str(size),
        },
    )
