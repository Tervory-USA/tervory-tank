"""Tenant-bound bank detail changes. Only opaque change IDs enter Command."""

import hashlib
import hmac
import json
import os
import secrets
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

import command
import vault
from device_login import CODE_TTL
from tenant_db import tenant_scope
from trigger_commands import confirmation
from trigger_payee_directory import admin_addresses, notify

router = APIRouter(prefix="/v1/trigger/crm/payee")
Actor = Annotated[command.Actor, Depends(command.identity)]
CONFIRM_TOOL = "trigger.crm.payee.confirm"


class Details(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    account_holder: str = Field(min_length=1)
    bank_name: str = Field(min_length=1)
    account_number: str = Field(pattern=r"^[0-9]{4,}$")
    bank_code: str = Field(min_length=1)
    cooling_hours: int | None = Field(default=None, ge=24)

    @field_validator("account_holder", "bank_name", "bank_code")
    @classmethod
    def printable(cls, value):
        if not value.strip() or not value.isprintable():
            raise ValueError
        return value.strip()


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: SecretStr


async def bank_admin(actor):
    actor = await command.authorized_actor(actor)
    if not actor.tenant_admin:
        raise HTTPException(403)
    command.require_tool(actor, "trigger.crm.write")
    return actor


async def payload(request, model):
    # Never let a framework validation error echo private input.
    try:
        return model.model_validate_json(await request.body())
    except ValueError:
        raise HTTPException(422) from None


def digest(value):
    return hashlib.sha256(value.encode()).digest()


def scope(tenant, change_id):
    return vault.context(tenant, "trigger", str(change_id), "payee")


async def latest(conn, tenant):
    return await conn.fetchrow("""SELECT id, last_four, effective_at, cooling_hours,
        effective_at <= clock_timestamp() AS active FROM tank.trigger_payee_changes
        WHERE tenant_id=$1 AND confirmed_at IS NOT NULL ORDER BY confirmed_at DESC LIMIT 1""", tenant)


@router.post("/changes")
async def stage(request: Request, actor: Actor):
    actor = await bank_admin(actor)
    details = await payload(request, Details)
    addresses = await admin_addresses(actor)
    tenant, change_id = actor.tenant_id, uuid4()
    code = secrets.token_hex(16)
    sealed = vault.seal(details.model_dump(exclude={"cooling_hours"}), scope(tenant, change_id))
    with tenant_scope(tenant):
        async with command.db().acquire() as conn, conn.transaction():
            previous = await latest(conn, tenant)
            if previous and not previous["active"]:
                raise HTTPException(409)
            await conn.execute("""DELETE FROM tank.trigger_payee_changes WHERE tenant_id=$1
                AND confirmed_at IS NULL AND expires_at <= clock_timestamp()""", tenant)
            await conn.execute("""INSERT INTO tank.trigger_payee_changes
                (tenant_id,id,actor_id,previous_id,details_sealed,last_four,cooling_hours,
                 code_digest,address_digest,expires_at)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,clock_timestamp()+$10::interval)""",
                tenant, change_id, actor.user_id, previous["id"] if previous else None,
                sealed, details.account_number[-4:], details.cooling_hours or (previous["cooling_hours"] if previous else 24),
                digest(code), digest(addresses[actor.user_id]), CODE_TTL)
            await notify(addresses[actor.user_id], "verify", change_id, code)
    return {"change_id": change_id}


@router.post("/changes/{change_id}/verify")
async def verify(change_id: UUID, request: Request, actor: Actor):
    actor = await bank_admin(actor)
    submitted = await payload(request, Verification)
    tenant = actor.tenant_id
    with tenant_scope(tenant):
        async with command.db().acquire() as conn, conn.transaction():
            row = await conn.fetchrow("""SELECT code_digest FROM tank.trigger_payee_changes
                WHERE tenant_id=$1 AND id=$2 AND actor_id=$3 AND verified_at IS NULL
                AND expires_at > clock_timestamp() FOR UPDATE""", tenant, change_id, actor.user_id)
            if not row or not hmac.compare_digest(row["code_digest"], digest(submitted.code.get_secret_value())):
                raise HTTPException(403)
            await conn.execute("""UPDATE tank.trigger_payee_changes SET verified_at=clock_timestamp(),code_digest=NULL
                WHERE tenant_id=$1 AND id=$2""", tenant, change_id)
    return {"change_id": change_id, "verified": True}


@router.post("/confirm")
async def confirm(request: Request, actor: Actor):
    from trigger_payee_contract import ConfirmPayee

    actor = await bank_admin(actor)
    tenant = actor.tenant_id
    try:
        raw = json.loads(await request.body())
        if raw.pop("tenant_id", str(tenant)) != str(tenant):
            raise HTTPException(403)
        action = ConfirmPayee.model_validate(raw)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422) from None
    card_id = confirmation(actor, CONFIRM_TOOL, action.model_dump(mode="json"))
    with tenant_scope(tenant):
        async with command.db().acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('trigger-payee:' || $1, 0))", str(tenant))
            change = await conn.fetchrow("""SELECT previous_id, address_digest, card_id, effective_at,
                verified_at, expires_at > clock_timestamp() AS fresh FROM tank.trigger_payee_changes
                WHERE tenant_id=$1 AND id=$2 AND actor_id=$3 FOR UPDATE""", tenant, action.change_id, actor.user_id)
            if change and change["card_id"] == card_id:
                return {"change_id": action.change_id, "effective_at": change["effective_at"]}
            if not change or change["card_id"] or not change["verified_at"] or not change["fresh"]:
                raise HTTPException(409)
            previous = await latest(conn, tenant)
            if (previous["id"] if previous else None) != change["previous_id"]:
                raise HTTPException(409)
            addresses = await admin_addresses(actor)
            if not hmac.compare_digest(change["address_digest"], digest(addresses[actor.user_id])):
                raise HTTPException(403)
            # Deliver advance notices before committing any change. A delivery failure leaves the old payee intact.
            for address in sorted(set(addresses.values())):
                await notify(address, "alert", action.change_id)
            effective = await conn.fetchval("""UPDATE tank.trigger_payee_changes SET card_id=$3,
                confirmed_at=statement_timestamp(), old_last_four=$4,
                effective_at=statement_timestamp()+greatest(cooling_hours,$5::integer)*interval '1 hour'
                WHERE tenant_id=$1 AND id=$2 AND expires_at > clock_timestamp() RETURNING effective_at""",
                tenant, action.change_id, card_id, previous["last_four"] if previous else None,
                previous["cooling_hours"] if previous else 24)
            if effective is None:
                raise HTTPException(409)
    return {"change_id": action.change_id, "effective_at": effective}


@router.get("/history/changes")
async def history(actor: Actor):
    actor = await bank_admin(actor)
    with tenant_scope(actor.tenant_id):
        rows = await command.db().fetch("""SELECT id,actor_id,confirmed_at,effective_at,old_last_four,last_four
            FROM tank.trigger_payee_changes WHERE tenant_id=$1 AND confirmed_at IS NOT NULL
            ORDER BY confirmed_at DESC""", actor.tenant_id)
    return {"changes": [dict(row) for row in rows]}


@router.get("/audit/proof")
async def proof(request: Request):
    """The proof credential can attest only the store selected in deployment settings."""
    if not command.key_matches(request.headers.get("x-payee-audit", ""), os.environ.get("TRIGGER_PAYEE_PROOF_TOKEN", "")):
        raise HTTPException(404)
    try:
        tenant = UUID(os.environ.get("TRIGGER_PAYEE_PROOF_TENANT", ""))
    except ValueError:
        raise HTTPException(503) from None
    with tenant_scope(tenant):
        async with command.db().acquire(readonly=True) as conn:
            row = await conn.fetchrow("""SELECT id,details_sealed,last_four,
                    (verified_at <= confirmed_at AND card_id IS NOT NULL
                     AND effective_at >= confirmed_at + cooling_hours * interval '1 hour') AS audit_valid
                FROM tank.trigger_payee_changes WHERE tenant_id=$1 AND effective_at <= statement_timestamp()
                ORDER BY confirmed_at DESC LIMIT 1""", tenant)
    if not row or not row["audit_valid"]:
        raise HTTPException(409)
    details = vault.open_seal(row["details_sealed"], scope(tenant, row["id"]))
    if not isinstance(details.get("account_number"), str) or details["account_number"][-4:] != row["last_four"]:
        raise HTTPException(409)
    return {"tenant_id": tenant, "verified": True}
