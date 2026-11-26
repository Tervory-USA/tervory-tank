"""Tenant-owned, vault-backed connector reads and separately confirmed write-back."""

import json
from contextlib import asynccontextmanager
from tempfile import TemporaryFile
from typing import Literal
from uuid import UUID, uuid4

import httpx
import vault
from command import Actor, db, unpack
from exchange_connectors import FIELDS, contacts, origin, patch_contact
from exchange_jobs import exchange_actor, owned, part
from exchange_registry import access, get_kind
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from tenant_db import tenant_transaction
from trigger_signin_config import issuer

router = APIRouter(prefix="/v1/command/exchange", tags=["data-exchange"])
VAULT = "exchange.contacts"


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor: Literal["hubspot", "salesforce"]
    host: str | None = None
    credential: SecretStr = Field(min_length=1)


async def admin(actor):
    actor = await access(actor, get_kind("contacts"), "import")
    if not actor.tenant_admin:
        raise HTTPException(403, "Tenant admin required")
    return actor


@router.post("/connections", status_code=201)
async def connect(body: Connection, actor: Actor = exchange_actor):
    await admin(actor)
    try:
        url = origin(body.vendor, body.host)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    connection = str(uuid4())
    sealed = vault.seal(
        {
            "credential": body.credential.get_secret_value(),
            "url": url,
            "vendor": body.vendor,
        },
        vault.context(actor.tenant_id, VAULT, connection, "api"),
    )
    await db().execute(
        "INSERT INTO tank.vault_items(tenant_id,vault,kind,name,metadata,sealed) VALUES ($1,$2,'secrets',$3,$4::jsonb,$5)",
        actor.tenant_id,
        VAULT,
        connection,
        json.dumps({"vendor": body.vendor}),
        sealed,
    )
    return {"id": connection, "vendor": body.vendor}


@asynccontextmanager
async def client(actor, connection):
    sealed = await db().fetchval(
        "SELECT sealed FROM tank.vault_items WHERE tenant_id=$1 AND vault=$2 AND kind='secrets' AND name=$3",
        actor.tenant_id,
        VAULT,
        str(connection),
    )
    if not sealed:
        raise HTTPException(404, "Connection unavailable")
    config = vault.open_seal(
        sealed, vault.context(actor.tenant_id, VAULT, str(connection), "api")
    )
    async with httpx.AsyncClient(
        base_url=config["url"],
        trust_env=False,
        follow_redirects=False,
        headers={"Authorization": "Bearer " + config["credential"]},
    ) as api:
        try:
            yield api, config["vendor"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(502, "Invalid contact service response") from None


@router.post("/connections/{connection}/imports", status_code=201)
async def read(connection: UUID, actor: Actor = exchange_actor):
    await admin(actor)
    job = uuid4()
    with TemporaryFile() as data, TemporaryFile() as links:
        data.write(b"[")
        async with client(actor, connection) as (api, vendor):
            count = 0
            async for ident, values in contacts(api, vendor):
                if count:
                    data.write(b",")
                data.write(json.dumps(values).encode())
                links.write(json.dumps([ident, values]).encode() + b"\n")
                count += 1
        data.write(b"]")
        size = data.tell()
        async with tenant_transaction(db()) as conn:
            await conn.execute(
                "INSERT INTO tank.exchange_jobs(tenant_id,id,owner_id,kind,format,size_bytes,issuer) VALUES ($1,$2,$3,'contacts','json',$4,$5)",
                actor.tenant_id,
                job,
                actor.user_id,
                size,
                issuer(),
            )
            links.seek(0)
            for number, line in enumerate(links, 1):
                ident, values = json.loads(line)
                await conn.execute(
                    "INSERT INTO tank.exchange_sources VALUES ($1,$2,$3,$4,$5,$6::jsonb)",
                    actor.tenant_id,
                    job,
                    number,
                    connection,
                    ident,
                    json.dumps(values),
                )
        data.seek(0)
        offset = 0
        while chunk := data.read(1024 * 1024):
            offset = await part(actor, job, offset, chunk)
    return {"id": job, "received": offset}


@router.post("/imports/{job}/writeback")
async def propose(job: UUID, actor: Actor = exchange_actor):
    """Freeze changed fields of the linked local records for explicit approval."""
    await admin(actor)
    run = uuid4()
    async with tenant_transaction(db()) as conn:
        meta = await owned(conn, actor, job, True)
        if meta["state"] != "complete" or meta["kind"] != "contacts":
            raise HTTPException(409, "Complete the contact import first")
        link = await conn.fetchval(
            "SELECT connection FROM tank.exchange_sources WHERE tenant_id=$1 AND job_id=$2 LIMIT 1",
            actor.tenant_id,
            job,
        )
        if link is None:
            raise HTTPException(409, "Import has no connector records")
        await conn.execute(
            "INSERT INTO tank.exchange_writebacks(tenant_id,id,job_id,connection) VALUES ($1,$2,$3,$4)",
            actor.tenant_id,
            run,
            job,
            link,
        )
        count = 0
        async for record in get_kind("contacts").records(actor):
            source = await conn.fetchrow(
                """SELECT s.remote_id,s.original FROM tank.exchange_sources s
                JOIN tank.exchange_rows r USING (tenant_id,job_id,row_number)
                WHERE r.tenant_id=$1 AND r.job_id=$2 AND r.record_id=$3
                  AND (r.operation='unchanged' OR (r.operation IN ('new','updated') AND r.state='applied'))""",
                actor.tenant_id,
                job,
                str(record["id"]),
            )
            if source:
                old = unpack(source["original"])
                changes = {
                    k: record[k]
                    for k in FIELDS["hubspot"]
                    if k in record and record[k] != old.get(k)
                }
                if changes:
                    await conn.execute(
                        "INSERT INTO tank.exchange_patches VALUES ($1,$2,$3,$4::jsonb,false)",
                        actor.tenant_id,
                        run,
                        source["remote_id"],
                        json.dumps(changes),
                    )
                    count += 1
    return {"run": run, "changes": count}


@router.post("/imports/{job}/writeback/{run}/confirm")
async def writeback(job: UUID, run: UUID, actor: Actor = exchange_actor):
    await admin(actor)
    while True:
        async with tenant_transaction(db()) as conn:
            meta = await owned(conn, actor, job, True)
            row = await conn.fetchrow(
                "SELECT connection FROM tank.exchange_writebacks WHERE tenant_id=$1 AND id=$2 AND job_id=$3 FOR UPDATE",
                actor.tenant_id,
                run,
                job,
            )
            if not row or meta["state"] != "complete":
                raise HTTPException(409, "Write-back unavailable")
            patch = await conn.fetchrow(
                "SELECT remote_id,changes FROM tank.exchange_patches WHERE tenant_id=$1 AND run=$2 AND NOT applied ORDER BY remote_id LIMIT 1",
                actor.tenant_id,
                run,
            )
            if patch is None:
                return {"run": run, "complete": True}
            async with client(actor, row["connection"]) as (api, vendor):
                await patch_contact(
                    api, vendor, patch["remote_id"], unpack(patch["changes"])
                )
            await conn.execute(
                "UPDATE tank.exchange_patches SET applied=true WHERE tenant_id=$1 AND run=$2 AND remote_id=$3",
                actor.tenant_id,
                run,
                patch["remote_id"],
            )
