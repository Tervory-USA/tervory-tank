"""Workspace and OPLI use the same tenant- and user-owned import operations."""

import base64
import binascii
from typing import Literal
from uuid import UUID

import command
import storage
import trigger_signin_config
from fastapi import APIRouter, Depends, HTTPException, Query
from import_archive import BLOCK_BYTES, ImportFormatError
from import_engine import encode
from import_jobs import unpack
from import_upload import Owner, Uploads
from pydantic import Field
from tenant_db import tenant_scope

ACTOR = Depends(command.identity)
router = APIRouter(prefix="/v1/command/imports")
Category = Literal["conversations", "files", "projects", "instructions", "memories"]
Source = Literal["auto", "chatgpt", "claude", "gemini", "copilot", "grok"]


class Start(command.Body):
    source: Source = "auto"
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    bytes: int = Field(gt=0)


class Part(command.Body):
    position: int = Field(ge=0)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    data: str = Field(max_length=4 * ((BLOCK_BYTES + 2) // 3))


class Selection(command.Body):
    # null selects all items in a category. An omitted category is excluded.
    selection: dict[
        Category,
        list[str] | None,
    ]


def owner(actor):
    return Owner(actor.tenant_id, actor.user_id, trigger_signin_config.issuer())


def status(row):
    return {
        key: row[key]
        for key in ("id", "source", "state", "received", "bytes", "processed", "reason")
    }


@router.post("/upload")
async def start(body: Start, actor: command.Actor = ACTOR):
    try:
        return await Uploads(command.db(), None, owner(actor)).start(
            body.source, body.sha256, body.bytes
        )
    except ImportFormatError as error:
        raise HTTPException(422, str(error)) from None


@router.post("/{job}/upload")
async def append(job: UUID, body: Part, actor: command.Actor = ACTOR):
    try:
        data = base64.b64decode(body.data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "Invalid upload encoding") from None
    try:
        store = storage.uploads()
        try:
            received = await Uploads(command.db(), store, owner(actor)).append(
                job, body.position, data, body.sha256
            )
            return {"received": received}
        finally:
            await store.close()
    except LookupError:
        raise HTTPException(404, "Import not found") from None
    except ImportFormatError as error:
        raise HTTPException(409, str(error)) from None
    except storage.StorageError as error:
        raise HTTPException(503, str(error)) from None


@router.get("/status")
async def list_jobs(actor: command.Actor = ACTOR):
    who = owner(actor)
    with tenant_scope(who.tenant):
        rows = await command.db().fetch(
            """SELECT id,source,state,received,bytes,processed,reason FROM tank.assistant_imports
            WHERE tenant_id=$1 AND user_id=$2 AND issuer=$3 ORDER BY created_at DESC""",
            who.tenant,
            who.user,
            who.issuer,
        )
    return [status(row) for row in rows]


async def owned(conn, actor, job, *, lock=False):
    who = owner(actor)
    row = await conn.fetchrow(
        "SELECT * FROM tank.assistant_imports WHERE tenant_id=$1 AND user_id=$2 AND issuer=$3 AND id=$4"
        + (" FOR UPDATE" if lock else ""),
        who.tenant,
        who.user,
        who.issuer,
        job,
    )
    if row is None:
        raise HTTPException(404, "Import not found")
    return row


@router.get("/{job}/status")
async def get_status(job: UUID, actor: command.Actor = ACTOR):
    return status(await owned(command.db(), actor, job))


@router.get("/{job}/preview")
async def get_preview(
    job: UUID,
    category: Category | None = None,
    offset: int = Query(default=0, ge=0),
    actor: command.Actor = ACTOR,
):
    row = await owned(command.db(), actor, job)
    result = {**status(row), "preview": unpack(row["preview"])}
    if category and row["state"] in {"preview", "confirmed"}:
        rows = await command.db().fetch(
            """SELECT source_id AS id,text_value AS label FROM tank.assistant_import_items
            WHERE tenant_id=$1 AND import_id=$2 AND kind='choice' AND scope=$3 ORDER BY source_id OFFSET $4 LIMIT 100""",
            actor.tenant_id,
            job,
            category,
            offset,
        )
        result["choices"] = [dict(item) for item in rows]
    return result


@router.post("/{job}/confirm")
async def confirm(job: UUID, body: Selection, actor: command.Actor = ACTOR):
    if not body.selection or not any(
        value is None or value for value in body.selection.values()
    ):
        raise HTTPException(422, "Select items to import")
    async with command.db().acquire() as conn, conn.transaction():
        row = await owned(conn, actor, job, lock=True)
        if (
            row["state"] in ("confirmed", "complete")
            and unpack(row["selection"]) == body.selection
        ):
            return status(row)
        if row["state"] != "preview":
            raise HTTPException(409, "Import is not awaiting confirmation")
        if not any(
            unpack(row["preview"])["counts"].get(kind, 0) and (items is None or items)
            for kind, items in body.selection.items()
        ):
            raise HTTPException(422, "No readable items in the selection")
        for kind, ids in body.selection.items():
            if ids:
                known = await conn.fetchval(
                    """SELECT count(*) FROM tank.assistant_import_items WHERE
                    tenant_id=$1 AND import_id=$2 AND kind='choice' AND scope=$3 AND source_id=ANY($4::text[])""",
                    actor.tenant_id,
                    job,
                    kind,
                    ids,
                )
                if known != len(set(ids)):
                    raise HTTPException(422, "Selection includes an unknown item")
        row = await conn.fetchrow(
            """UPDATE tank.assistant_imports SET selection=$3::jsonb,state='confirmed'
            WHERE tenant_id=$1 AND id=$2 RETURNING *""",
            actor.tenant_id,
            job,
            encode(body.selection),
        )
    return status(row)


@router.delete("/{job}")
async def delete(job: UUID, actor: command.Actor = ACTOR):
    async with command.db().acquire() as conn, conn.transaction():
        await owned(conn, actor, job, lock=True)
        await conn.execute(
            "UPDATE tank.assistant_imports SET state='deleting' WHERE tenant_id=$1 AND id=$2",
            actor.tenant_id,
            job,
        )
    return {"id": job, "state": "deleting"}
