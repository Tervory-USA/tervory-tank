"""Tenant-bound edge dispatchers and self-serve package snapshots."""

from __future__ import annotations

import hashlib
import json
import os
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

import zinzan_channels
import zinzan_live
import zinzan_shopper
import zinzan_tracking
from command import Actor, identity
from command_tools._user_assertion import PostgresNonces, signed_user
from tenant_db import tenant_scope


Addon = Literal["video_analysis", "trigger_crm", "tax_reports", "analytics_rollups"]


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Selection(Fields):
    enabled: bool
    addons: list[Addon]


class Scope(Fields):
    tenant_id: UUID


class Count(Fields):
    video: str
    sku: str | None
    kind: str
    count: int = Field(strict=True, ge=0)


class Package(Scope):
    id: UUID
    operation: Literal["trigger_crm", "tax_reports", "analytics_rollups"]
    reference: UUID
    counts: list[Count] | None = None


class Analysis(Scope):
    job_id: UUID
    video_id: str
    provider: Literal["huggingface_jobs"]
    provider_job_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]+$")
    result_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    runner_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    cost_cap_micros: int = Field(strict=True, ge=0)
    moments: list[dict]


def fingerprint(body, *, exclude=None):
    return hashlib.sha256(
        json.dumps(
            body.model_dump(mode="json", exclude=exclude),
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


async def selection(conn, tenant, *, lock=False):
    return await conn.fetchrow(
        "SELECT * FROM tank.zinzan_grants WHERE tenant_id=$1"
        + (" FOR SHARE" if lock else ""),
        tenant,
    )


def entitled(row, package):
    if not row or not row["enabled"] or package not in row["addons"]:
        raise HTTPException(403, "package unavailable")


async def snapshot(conn, tenant):
    row = await selection(conn, tenant)
    amount = None
    if row and row["enabled"] and "video_analysis" in row["addons"]:
        try:
            _, amount, _, _ = await zinzan_tracking.quote()
        except HTTPException:
            pass  # An unavailable quote disables only tracking.
    return {
        "tenant_id": str(tenant),
        "revision": row["revision"] if row else 1,
        "squads": ["zinzan"] if row and row["enabled"] else [],
        "addons": row["addons"] if row and row["enabled"] else [],
        "analysis_quote_micros": amount,
    }


async def package_result(conn, body):
    if body.operation == "analytics_rollups":
        if body.counts is None:
            raise HTTPException(422, "counts required")
        return {"counts": [v.model_dump() for v in body.counts]}
    if body.counts is not None:
        raise HTTPException(422, "unexpected counts")
    if body.operation == "tax_reports":
        from tax_routes import configured

        configured()
        row = await conn.fetchrow(
            """SELECT assessment,currency,kind FROM tank.tax_order_reports
            WHERE tenant_id=$1 AND idempotency_key=$2""",
            body.tenant_id,
            str(body.reference),
        )
        if not row:
            raise HTTPException(409, "tax report pending")
        return {
            "assessment": json.loads(row["assessment"]),
            "currency": row["currency"],
            "kind": row["kind"],
        }
    from trigger_crm import upstream

    # The edge sends a record reference. Resolve its invoice status in the tenant-bound CRM;
    # no customer identity, recipient or write instructions are inferred from the UUID.
    raw = await upstream(
        Actor(body.tenant_id, "zinzan-edge", False),
        "invoices",
        record_id=body.reference,
    )
    invoice = raw.get("invoice")
    if not isinstance(invoice, dict) or str(invoice.get("id")) != str(body.reference):
        raise HTTPException(409, "CRM record pending")
    return {"record_id": str(body.reference), "status": invoice.get("status")}


def build_router(tank):
    router = APIRouter()

    async def authenticate(body, request, identity_key):
        if request.headers.get("idempotency-key") != str(identity_key):
            raise HTTPException(409, "request identity mismatch")
        with tenant_scope(body.tenant_id):
            user = await signed_user(
                request,
                tenant_id=str(body.tenant_id),
                product="zinzan-edge",
                required=True,
                key=os.environ.get("TANK_KEY_RIG", ""),
                nonces=PostgresNonces(tank.pool(), "tank"),
            )
        if (user.role, user.user_id) != ("service", "zinzan-edge"):
            raise HTTPException(403, "service assertion required")

    @router.put("/v1/access/zinzan/packages")
    async def choose(
        body: Selection, actor: Actor = Depends(zinzan_channels.console_actor)
    ):
        if not actor.tenant_admin:
            raise HTTPException(403, "tenant admin required")
        addons = sorted(set(body.addons)) if body.enabled else []
        async with tank.pool().acquire() as conn, conn.transaction():
            await conn.execute(
                """INSERT INTO tank.zinzan_grants(tenant_id,enabled,addons,revision,changed_by) VALUES($1,$2,$3,2,$4)
                ON CONFLICT(tenant_id) DO UPDATE SET enabled=excluded.enabled,addons=excluded.addons,
                revision=tank.zinzan_grants.revision+1,changed_by=excluded.changed_by,changed_at=now()
                WHERE (tank.zinzan_grants.enabled,tank.zinzan_grants.addons) IS DISTINCT FROM
                (excluded.enabled,excluded.addons)""",
                actor.tenant_id,
                body.enabled,
                addons,
                actor.user_id,
            )
            return await snapshot(conn, actor.tenant_id)

    @router.post("/v1/agents/zinzan/grants")
    async def grants(body: Scope, request: Request):
        await authenticate(body, request, body.tenant_id)
        with tenant_scope(body.tenant_id):
            async with tank.pool().acquire() as conn:
                return await snapshot(conn, body.tenant_id)

    @router.post("/v1/agents/zinzan/channel")
    async def channel(body: Scope, request: Request):
        await authenticate(body, request, body.tenant_id)
        with tenant_scope(body.tenant_id):
            async with tank.pool().acquire() as conn:
                return {
                    "tenant_id": str(body.tenant_id),
                    "binding": await zinzan_channels.current(conn, body.tenant_id),
                }

    @router.post("/v1/agents/zinzan/packages")
    async def dispatch(body: Package, request: Request):
        await authenticate(body, request, body.id)
        with tenant_scope(body.tenant_id):
            async with tank.pool().acquire() as conn, conn.transaction():
                entitled(
                    await selection(conn, body.tenant_id, lock=True), body.operation
                )
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended($1,0))",
                    str(body.tenant_id) + str(body.id),
                )
                digest = fingerprint(body)
                prior = await conn.fetchrow(
                    "SELECT request_hash FROM tank.zinzan_deliveries WHERE tenant_id=$1 AND id=$2",
                    body.tenant_id,
                    body.id,
                )
                if prior and prior["request_hash"] != digest:
                    raise HTTPException(409, "job conflict")
                if not prior:
                    result = await package_result(conn, body)
                    await conn.execute(
                        "INSERT INTO tank.zinzan_deliveries VALUES($1,$2,$3,$4,$5)",
                        body.tenant_id,
                        body.id,
                        digest,
                        body.operation,
                        json.dumps(result),
                    )
                return {
                    "tenant_id": str(body.tenant_id),
                    "id": str(body.id),
                    "state": "delivered",
                }

    @router.get("/v1/access/zinzan/deliveries/{job}")
    async def report(job: UUID, actor: Actor = Depends(identity)):
        async with tank.pool().acquire() as conn:
            row = await conn.fetchrow(
                "SELECT operation,result FROM tank.zinzan_deliveries WHERE tenant_id=$1 AND id=$2",
                actor.tenant_id,
                job,
            )
            if not row:
                raise HTTPException(404, "delivery unavailable")
            entitled(await selection(conn, actor.tenant_id), row["operation"])
            return {"operation": row["operation"], "result": json.loads(row["result"])}

    @router.post("/v1/agents/zinzan/analysis")
    async def analysis(body: Analysis, request: Request):
        await authenticate(body, request, body.job_id)
        with tenant_scope(body.tenant_id):
            async with tank.pool().acquire() as conn, conn.transaction():
                entitled(
                    await selection(conn, body.tenant_id, lock=True), "video_analysis"
                )
                return await zinzan_tracking.reserve(
                    conn,
                    body,
                    fingerprint(body, exclude={"provider_job_id", "result_sha256"}),
                )

    router.include_router(zinzan_shopper.build_router(tank, authenticate))
    router.include_router(zinzan_channels.build_router(tank))
    router.include_router(
        zinzan_live.build_router(tank, authenticate, entitled, selection, identity)
    )
    return router
