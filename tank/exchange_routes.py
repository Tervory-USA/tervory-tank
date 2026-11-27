"""Actor-bound upload, preview, Confirm, progress, undo and export endpoints."""

import base64
import codecs
import csv
import json
import zipfile
from tempfile import TemporaryFile
from uuid import UUID, uuid4
from xml.etree.ElementTree import ParseError

from command import Actor, db
from exchange_jobs import confirm, exchange_actor, owned, part, preview, progress
from exchange_registry import access, get_kind
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from storage import MAX_OBJECT_BYTES
from tenant_db import tenant_transaction
from trigger_signin_config import issuer

router = APIRouter(prefix="/v1/command/exchange", tags=["data-exchange"])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Upload(Strict):
    kind: str
    format: str
    size: int = Field(gt=0)


class Mapping(Strict):
    encoding: str | None = None
    delimiter: str | None = Field(default=None, min_length=1, max_length=1)
    mapping: dict[str, str] | None = None


class Confirm(Strict):
    version: UUID


@router.post("/imports", status_code=201)
async def start(body: Upload, actor: Actor = exchange_actor):
    kind = get_kind(body.kind)
    await access(actor, kind, "import")
    if body.format not in kind.formats:
        raise HTTPException(422, "Unsupported format for data kind")
    job = uuid4()
    await db().execute(
        "INSERT INTO tank.exchange_jobs(tenant_id,id,owner_id,kind,format,size_bytes,issuer) VALUES ($1,$2,$3,$4,$5,$6,$7)",
        actor.tenant_id,
        job,
        actor.user_id,
        kind.name,
        body.format,
        body.size,
        issuer(),
    )
    return {"id": job, "received": 0}


@router.put("/imports/{job}/parts")
async def append(
    job: UUID,
    request: Request,
    offset: int = Query(ge=0),
    actor: Actor = exchange_actor,
):
    meta = await owned(db(), actor, job)
    await access(actor, get_kind(meta["kind"]), "import")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_OBJECT_BYTES:
            raise HTTPException(413, "Upload part exceeds 32 MiB")
        data.extend(chunk)
    return {"received": await part(actor, job, offset, bytes(data))}


@router.post("/imports/{job}/preview")
async def mapping(job: UUID, body: Mapping, actor: Actor = exchange_actor):
    import ijson
    from defusedxml.common import DefusedXmlException
    from vobject.base import VObjectError

    try:
        if body.encoding:
            codecs.lookup(body.encoding)
        return await preview(actor, job, body)
    except (
        ValueError,
        LookupError,
        csv.Error,
        zipfile.BadZipFile,
        ijson.JSONError,
        VObjectError,
        DefusedXmlException,
        ParseError,
    ) as exc:
        raise HTTPException(422, "Invalid input format or mapping") from exc


@router.get("/imports/{job}")
async def status(job: UUID, actor: Actor = exchange_actor):
    return await progress(actor, job)


@router.get("/imports/{job}/rejected")
async def rejected(
    job: UUID,
    after: int = Query(default=0, ge=0),
    actor: Actor = exchange_actor,
):
    async with tenant_transaction(db()) as conn:
        meta = await owned(conn, actor, job)
        await access(actor, get_kind(meta["kind"]), "import")
        rows = await conn.fetch(
            "SELECT row_number,reason FROM tank.exchange_rows WHERE tenant_id=$1 AND job_id=$2 AND operation='rejected' AND row_number>$3 ORDER BY row_number LIMIT 100",
            actor.tenant_id,
            job,
            after,
        )
    return [dict(row) for row in rows]


@router.post("/imports/{job}/confirm", status_code=202)
async def approve(job: UUID, body: Confirm, actor: Actor = exchange_actor):
    await confirm(actor, job, body.version, False)
    return {"id": job}


@router.post("/imports/{job}/undo", status_code=202)
async def undo(job: UUID, body: Confirm, actor: Actor = exchange_actor):
    await confirm(actor, job, body.version, True)
    return {"id": job}


MIME = {
    "csv": "text/csv",
    "json": "application/json",
    "vcf": "text/vcard",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


@router.get("/exports/{name}")
async def export(
    name: str,
    format: str = "csv",
    filter: str = "{}",
    actor: Actor = exchange_actor,
):
    from exchange_formats import encode_rows

    kind = get_kind(name)
    actor = await access(actor, kind, "export")
    try:
        filters = json.loads(filter)
    except ValueError:
        filters = None
    if (
        format not in kind.formats
        or not isinstance(filters, dict)
        or filters.keys() - kind.fields.keys()
        or any(isinstance(v, (list, dict)) for v in filters.values())
    ):
        raise HTTPException(422, "Unsupported format or filter")
    audit = uuid4()
    await db().execute(
        "INSERT INTO tank.exchange_exports(tenant_id,id,user_id,kind,format,filters) VALUES ($1,$2,$3,$4,$5,$6::jsonb)",
        actor.tenant_id,
        audit,
        actor.user_id,
        name,
        format,
        filter,
    )

    async def stream():
        count = 0
        complete = False
        try:
            fields = list(kind.fields)
            with TemporaryFile() as spool:
                if format == "json":
                    yield b"["
                elif format == "csv":
                    yield next(encode_rows([], fields, "csv"))
                async for row in kind.records(actor):
                    if not all(row.get(k) == v for k, v in filters.items()):
                        continue
                    data = {f: row[f] for f in fields if f in row}
                    if format == "xlsx":
                        spool.write(
                            json.dumps(data, ensure_ascii=False).encode() + b"\n"
                        )
                    elif format == "json":
                        yield (b"," if count else b"") + json.dumps(
                            data, ensure_ascii=False
                        ).encode()
                    elif format == "csv":
                        chunks = encode_rows([data], fields, "csv")
                        next(chunks)
                        yield next(chunks)
                    else:
                        yield next(encode_rows([data], fields, "vcf"))
                    count += 1
                if format == "xlsx":
                    spool.seek(0)
                    for chunk in encode_rows(
                        (json.loads(line) for line in spool), fields, format
                    ):
                        yield chunk
                if format == "json":
                    yield b"]"
            complete = True
        finally:
            await db().execute(
                "UPDATE tank.exchange_exports SET finished_at=now(),row_count=$3,complete=$4 WHERE tenant_id=$1 AND id=$2",
                actor.tenant_id,
                audit,
                count,
                complete,
            )

    return StreamingResponse(
        stream(),
        media_type=MIME[format],
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="{kind.name}.{format}"',
        },
    )


class EncodedPart(Strict):
    offset: int = Field(ge=0)
    contents: str = Field(min_length=1, max_length=(MAX_OBJECT_BYTES + 2) // 3 * 4)


@router.post("/imports/{job}/chunks")
async def encoded_part(
    job: UUID, body: EncodedPart, actor: Actor = exchange_actor
):
    meta = await owned(db(), actor, job)
    await access(actor, get_kind(meta["kind"]), "import")
    try:
        data = base64.b64decode(body.contents, validate=True)
    except ValueError as exc:
        raise HTTPException(422, "Invalid part encoding") from exc
    return {"received": await part(actor, job, body.offset, data)}


class Export(Strict):
    format: str = "csv"
    filters: dict = Field(default_factory=dict)


@router.post("/exports/{name}")
async def export_file(
    name: str, body: Export, actor: Actor = exchange_actor
):
    return await export(name, body.format, json.dumps(body.filters), actor)
