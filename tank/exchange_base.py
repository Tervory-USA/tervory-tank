"""Raw Base records through the private room. A file import never queues enrichment."""

import os
from uuid import UUID

import httpx
from fastapi import HTTPException

from command import authorized_actor, require_tool
from exchange_registry import Kind


async def authorize(actor, mode):
    actor = await authorized_actor(actor)
    require_tool(actor, "base.batch" if mode == "import" else "base.search")
    if mode == "import" and not (actor.tenant_admin or actor.founder):
        raise HTTPException(403, "Base administration required")
    return actor


async def room(actor, path, *, params=None, body=None):
    from main import BASE_AGENT_URL

    key = os.environ.get("TANK_KEY_BASE")
    if not key:
        raise HTTPException(503, {"missing_settings": ["TANK_KEY_BASE"]})
    tenant = str(actor.tenant_id)
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, headers={"X-Tank-Key": key}
    ) as client:
        url = BASE_AGENT_URL.rstrip("/") + "/v1/base/" + path
        response = (
            await client.get(url, params={**params, "tenant_id": tenant})
            if body is None
            else await client.post(url, json={**body, "tenant_id": tenant})
        )
    if not response.is_success:
        raise HTTPException(response.status_code, "Base record unavailable")
    return response.json()


async def records(actor):
    offset = 0
    while rows := await room(actor, "records", params={"offset": offset, "limit": 500}):
        for row in rows:
            yield {k: row[k] for k in ("id", "batch", "raw")}
        offset += len(rows)


def validate(row):
    UUID(row["id"])
    if not isinstance(row["raw"], dict) or not 1 <= len(row["batch"]) <= 120:
        raise ValueError("Invalid Base record")


async def write(actor, job, n, entry, undo):
    result = await room(
        actor,
        "exchange",
        body={
            "import_id": str(job),
            "row_number": n,
            "undo": undo,
            "record_id": str(entry["record_id"]) if entry["record_id"] else None,
            "values": None if undo else entry["values"],
        },
    )
    return result["id"]


def registrations():
    fields = {"id": "string", "batch": "string", "raw": "object"}
    yield Kind(
        "records",
        fields,
        frozenset(fields),
        ("id",),
        True,
        frozenset({"csv", "json", "xlsx"}),
        authorize,
        records,
        validate,
        write,
        {"record id": "id"},
    )
