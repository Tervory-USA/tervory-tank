"""Authenticated store reporting for the tax ledger."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

import access
import vault
from command import Actor, authorized_actor, identity, key_matches
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import StrictBool
from tax_order_report import Amount, parse_report, utc_timestamp
from tenant_db import tenant_scope

router = APIRouter(prefix="/v1/access/tax")
WINDOW = timedelta(minutes=5)
WorkspaceActor = Annotated[Actor, Depends(identity)]


def configured():
    if os.environ.get("TAX_REPORTING_ENABLED", "").lower() != "true":
        raise HTTPException(503, "not configured")


@asynccontextmanager
async def transaction(tenant: UUID):
    with tenant_scope(tenant):
        async with access.db().acquire() as conn, conn.transaction():
            protected = await conn.fetchval(
                """SELECT NOT (rolsuper OR rolbypassrls) AND (
                    SELECT bool_and(c.relrowsecurity AND c.relforcerowsecurity)
                    FROM pg_class c WHERE c.oid=ANY(ARRAY[
                        'tank.tax_classes'::regclass,'tank.tax_rules'::regclass,
                        'tank.tax_store_keys'::regclass,'tank.tax_report_nonces'::regclass,
                        'tank.tax_order_reports'::regclass,'tank.tax_registrations'::regclass,
                        'tank.tax_returns'::regclass,'tank.tax_periods'::regclass,
                        'tank.tax_pack_confirmations'::regclass,'tank.tax_provider_receipts'::regclass,
                        'tank.tax_catalogue_units'::regclass]))
                FROM pg_roles r WHERE rolname=current_user"""
            )
            if not protected:
                raise HTTPException(503, "not configured")
            await conn.execute(
                "SELECT set_config('app.tenant_id',$1,true)", str(tenant)
            )
            yield conn


async def lock(conn, parts):
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1,0))",
        json.dumps(parts, default=str),
    )


async def require_rig(conn, tenant):
    actor = await authorized_actor(Actor(tenant, "rig-room", False), conn)
    if "rig" not in actor.squads:
        raise HTTPException(403, "reporting unavailable")


class KeyChange(access.Body):
    action: Literal["enable", "rotate", "disable"]
    confirm: StrictBool


async def deliver(tenant, payload):
    import main

    envelope = vault.envelope("rig", "tax-order-report", payload)
    response = await main._rig_call(
        "POST",
        "/internal/tax/order-report-key",
        [("tenant_id", str(tenant))],
        json.dumps(envelope).encode(),
        timeout=20,
    )
    if response.status_code != 204:
        raise HTTPException(503, "key delivery unconfirmed")


@router.post("/stores/{store_id}/reporting")
async def configure_store(store_id: str, body: KeyChange, actor: WorkspaceActor):
    if not actor.tenant_admin or not body.confirm:
        raise HTTPException(403, "admin confirmation required")
    tenant = actor.tenant_id
    if body.action != "disable":
        configured()
    async with transaction(tenant) as conn:
        await lock(conn, ["tax-key", tenant, store_id])
        if body.action != "disable":
            await require_rig(conn, tenant)
        current = await conn.fetchrow(
            """SELECT * FROM tank.tax_store_keys
            WHERE tenant_id=$1 AND store_id=$2 AND state!='revoked' FOR UPDATE""",
            tenant,
            store_id,
        )
        if body.action == "enable" and current and current["state"] == "active":
            return {"state": "active", "key_id": str(current["key_id"])}
        if body.action == "rotate" and current is None:
            raise HTTPException(409, "reporting disabled")
        if current and (body.action == "disable" or current["state"] == "active"):
            await conn.execute(
                """UPDATE tank.tax_store_keys SET state='revoked',sealed=NULL,updated_by=$3
                WHERE tenant_id=$1 AND key_id=$2""",
                tenant,
                current["key_id"],
                actor.user_id,
            )
            current = None
        if body.action == "disable":
            return {"state": "disabled"}
        context = vault.context(tenant, "rig", store_id, "tax-order-report")
        if current is None:
            encoded = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
            current = await conn.fetchrow(
                """INSERT INTO tank.tax_store_keys
                (tenant_id,store_id,key_id,sealed,state,updated_by) VALUES($1,$2,$3,$4,'pending',$5) RETURNING *""",
                tenant,
                store_id,
                uuid4(),
                vault.seal({"key": encoded}, context),
                actor.user_id,
            )
        else:
            encoded = vault.open_seal(current["sealed"], context)["key"]
    # A retry after an ambiguous delivery sends the same pending generation. Rig
    # acknowledges only after durable installation and ignores older generations.
    await deliver(
        tenant,
        {
            "tenant_id": str(tenant),
            "store_id": store_id,
            "key_id": str(current["key_id"]),
            "generation": current["generation"],
            "key": encoded,
        },
    )
    async with transaction(tenant) as conn:
        active = await conn.fetchval(
            """UPDATE tank.tax_store_keys SET state='active'
            WHERE tenant_id=$1 AND key_id=$2 AND state IN ('pending','active') RETURNING key_id""",
            tenant,
            current["key_id"],
        )
        if not active:
            raise HTTPException(409, "key superseded")
    return {"state": "active", "key_id": str(active)}


def signed_headers(request):
    try:
        names = ("tenant", "key-id", "timestamp", "nonce", "signature")
        values = []
        for name in names:
            fields = request.headers.getlist("x-tervory-" + name)
            if (
                len(fields) != 1
                or not fields[0]
                or not fields[0].isascii()
                or not fields[0].isprintable()
            ):
                raise ValueError
            values.append(fields[0])
        tenant, key_id, timestamp, nonce, signature = values
        return (
            UUID(tenant),
            UUID(key_id),
            utc_timestamp(timestamp),
            nonce,
            signature,
            values[:4],
        )
    except ValueError:
        raise HTTPException(401, "invalid report authentication") from None


async def authenticate(conn, headers, raw):
    tenant, key_id, signed_at, nonce, signature, signed_fields = headers
    row = await conn.fetchrow(
        """SELECT tenant_id,store_id,sealed FROM tank.tax_store_keys
        WHERE tenant_id=$1 AND key_id=$2 AND state='active' FOR SHARE""",
        tenant,
        key_id,
    )
    now = await conn.fetchval("SELECT clock_timestamp()")
    if row is None or abs(now - signed_at) > WINDOW:
        raise HTTPException(401, "invalid report authentication")
    context = vault.context(
        row["tenant_id"], "rig", row["store_id"], "tax-order-report"
    )
    key = base64.urlsafe_b64decode(vault.open_seal(row["sealed"], context)["key"])
    message = "\n".join([*signed_fields, hashlib.sha256(raw).hexdigest()]).encode()
    expected = base64.urlsafe_b64encode(hmac.digest(key, message, "sha256")).decode()
    if not (
        hmac.compare_digest(expected.rstrip("="), signature)
        or hmac.compare_digest(expected, signature)
    ):
        raise HTTPException(401, "invalid report authentication")
    await require_rig(conn, row["tenant_id"])
    nonce_hash = hashlib.sha256(nonce.encode()).hexdigest()
    await conn.execute(
        "DELETE FROM tank.tax_report_nonces WHERE tenant_id=$1 AND expires_at<$2",
        tenant,
        now,
    )
    claimed = await conn.fetchval(
        """INSERT INTO tank.tax_report_nonces VALUES($1,$2,$3)
        ON CONFLICT DO NOTHING RETURNING true""",
        tenant,
        nonce_hash,
        max(now, signed_at) + WINDOW,
    )
    if not claimed:
        raise HTTPException(409, "report nonce already used")
    return row


@router.post("/orders")
async def report_order(request: Request):
    configured()
    if not key_matches(
        request.headers.get("x-tank-key", ""), os.environ.get("TANK_KEY_RIG", "")
    ):
        raise HTTPException(401, "invalid report authentication")
    headers = signed_headers(request)
    raw = await request.body()
    async with transaction(headers[0]) as conn:
        store = await authenticate(conn, headers, raw)
        # Consume the authenticated nonce even if the report is rejected. The
        # inner savepoint rolls back any ledger changes on a business conflict.
        failure = None
        try:
            report = parse_report(raw)
            from tax_ledger import record

            digest = hashlib.sha256(report.model_dump_json().encode()).hexdigest()
            async with conn.transaction():
                result = await record(
                    conn, store["tenant_id"], store["store_id"], report, digest
                )
        except ValueError:
            failure = HTTPException(422, "invalid tax order report")
        except HTTPException as exc:
            failure = exc
    if failure:
        raise failure
    return result


class CatalogueUnit(access.Body):
    units_per_item: Amount


@router.put("/stores/{store_id}/catalogue/{catalogue_id}/reporting-unit")
async def catalogue_unit(
    store_id: str, catalogue_id: str, body: CatalogueUnit, actor: WorkspaceActor
):
    if not actor.tenant_admin:
        raise HTTPException(403, "tenant admin required")
    if body.units_per_item <= 0:
        raise HTTPException(422, "positive unit count required")
    async with transaction(actor.tenant_id) as conn:
        await require_rig(conn, actor.tenant_id)
        await conn.execute(
            """INSERT INTO tank.tax_catalogue_units VALUES($1,$2,$3,$4)
            ON CONFLICT(tenant_id,store_id,catalogue_id) DO UPDATE SET units_per_item=excluded.units_per_item""",
            actor.tenant_id,
            store_id,
            catalogue_id,
            body.units_per_item,
        )
    return {"units_per_item": str(body.units_per_item)}
