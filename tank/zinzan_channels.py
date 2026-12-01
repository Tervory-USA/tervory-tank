"""Tenant-scoped channel control. Only the authenticated Brand Studio server can bind."""

from contextlib import asynccontextmanager
import hashlib
import os
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

from command import Actor, identity
from command_tools._user_assertion import HEADER, PostgresNonces, signed_user
from tenant_db import tenant_scope


async def console_actor(request: Request):
    if not request.headers.get(HEADER):
        return await identity(request)
    from main import pool

    try:
        tenant = UUID(request.headers.get("x-tervory-tenant", ""))
    except ValueError:
        raise HTTPException(403, "tenant admin required") from None
    with tenant_scope(tenant):
        user = await signed_user(
            request,
            tenant_id=str(tenant),
            product="zinzan-edge",
            required=True,
            key=os.environ.get("TANK_KEY_RIG", ""),
            nonces=PostgresNonces(pool(), "tank"),
        )
    if user.role not in ("admin", "owner"):
        raise HTTPException(403, "tenant admin required")
    return Actor(tenant, user.user_id, False, tenant_admin=True)


class ChannelAction(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    channel_id: str = Field(min_length=1)
    approved_by: str = Field(min_length=1)
    approved_at: AwareDatetime


class Bind(ChannelAction):
    link_code: SecretStr
    channel_slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class Unbind(ChannelAction):
    binding_id: UUID


class Lookup(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    channel_id: str = Field(min_length=1)


def require_service(request: Request):
    expected = os.environ.get("ZINZAN_TNGO_SERVICE_TOKEN")
    if not expected:
        raise HTTPException(503, "not configured")
    supplied = request.headers.get("authorization", "").encode()
    if not secrets.compare_digest(supplied, ("Bearer " + expected).encode()):
        raise HTTPException(403, "service credential required")


def tenant_admin(actor):
    if not actor.tenant_admin:
        raise HTTPException(403, "tenant admin required")


async def require_channel_rls(conn):
    active = await conn.fetchval("""SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
        WHERE oid='tank.zinzan_channels'::regclass""")
    if not active:
        raise HTTPException(503, "not configured")


@asynccontextmanager
async def service_transaction(tank):
    # A verified Brand Studio callback may move its own channel between two tenants.
    # Use Tank's separately provisioned admin pool only for this atomic handover.
    with tenant_scope(None, administrative=True):
        async with tank.pool().acquire() as conn, conn.transaction():
            await require_channel_rls(conn)
            await lock_changes(conn)
            yield conn


async def current(conn, tenant):
    await require_channel_rls(conn)
    row = await conn.fetchrow(
        "SELECT binding_id,channel_id,slug FROM tank.zinzan_channels WHERE tenant_id=$1",
        tenant,
    )
    return dict(row) if row else None


async def notice(conn, tenant, event, channel):
    await conn.execute(
        "INSERT INTO tank.zinzan_channel_notices(tenant_id,event,slug) VALUES($1,$2,$3)",
        tenant,
        event,
        channel,
    )


async def lock_changes(conn):
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended('zinzan-channel-bindings',0))"
    )


def build_router(tank):
    router = APIRouter()

    @router.post("/v1/access/zinzan/channel/link")
    async def issue(response: Response, actor: Actor = Depends(console_actor)):
        tenant_admin(actor)
        code = str(actor.tenant_id) + "." + secrets.token_urlsafe(18)
        async with tank.pool().acquire() as conn:
            await require_channel_rls(conn)
            expires = await conn.fetchval(
                """INSERT INTO tank.zinzan_link_codes VALUES($1,$2,now()+interval '5 minutes')
                ON CONFLICT(tenant_id) DO UPDATE SET code_hash=excluded.code_hash,expires=excluded.expires
                RETURNING expires""",
                actor.tenant_id,
                hashlib.sha256(code.encode()).digest(),
            )
        response.headers["Cache-Control"] = "no-store"
        return {"state_key": "tngo.code", "link_code": code, "expires_at": expires}

    @router.get("/v1/access/zinzan/channel")
    async def status(actor: Actor = Depends(console_actor), after: int = 0):
        tenant_admin(actor)
        async with tank.pool().acquire() as conn:
            binding = await current(conn, actor.tenant_id)
            notices = await conn.fetch(
                """SELECT sequence,event,slug FROM tank.zinzan_channel_notices
                WHERE tenant_id=$1 AND sequence>$2 ORDER BY sequence LIMIT 100""",
                actor.tenant_id,
                after,
            )
        return {
            "binding": binding,
            "state_key": "tngo.connected" if binding else "tngo.unbound",
            "notifications": [dict(n) for n in notices],
        }

    @router.delete("/v1/access/zinzan/channel")
    async def disconnect(actor: Actor = Depends(console_actor)):
        tenant_admin(actor)
        async with tank.pool().acquire() as conn, conn.transaction():
            await lock_changes(conn)
            await conn.execute(
                "DELETE FROM tank.zinzan_link_codes WHERE tenant_id=$1", actor.tenant_id
            )
            row = await conn.fetchrow(
                "DELETE FROM tank.zinzan_channels WHERE tenant_id=$1 RETURNING slug",
                actor.tenant_id,
            )
            if row:
                await notice(conn, actor.tenant_id, "tngo.unbound", row["slug"])
        return {"state_key": "tngo.unbound"}

    @router.post(
        "/v1/services/tngo/zinzan/bind", dependencies=[Depends(require_service)]
    )
    async def bind(body: Bind):
        code = body.link_code.get_secret_value()
        try:
            tenant = UUID(code.split(".", 1)[0])
        except ValueError:
            raise HTTPException(403, "link unavailable") from None
        async with service_transaction(tank) as conn:
            await conn.execute(
                "SELECT set_config('app.tenant_id',$1,true)", str(tenant)
            )
            used = await conn.fetchval(
                """DELETE FROM tank.zinzan_link_codes
                WHERE tenant_id=$1 AND code_hash=$2 AND expires>clock_timestamp() RETURNING tenant_id""",
                tenant,
                hashlib.sha256(code.encode()).digest(),
            )
            if not used:
                raise HTTPException(403, "link unavailable")
            previous = await conn.fetch(
                """SELECT tenant_id,channel_id,slug,approved_at FROM tank.zinzan_channels
                WHERE tenant_id=$1 OR channel_id=$2 OR slug=$3 FOR UPDATE""",
                tenant,
                body.channel_id,
                body.channel_slug,
            )
            for row in previous:
                if row["approved_at"] >= body.approved_at or (
                    row["slug"] == body.channel_slug
                    and row["channel_id"] != body.channel_id
                ):
                    raise HTTPException(409, "channel binding changed")
            for row in previous:
                await conn.execute(
                    "DELETE FROM tank.zinzan_channels WHERE tenant_id=$1",
                    row["tenant_id"],
                )
                if row["tenant_id"] != tenant or row["channel_id"] != body.channel_id:
                    await notice(conn, row["tenant_id"], "tngo.unbound", row["slug"])
            await conn.execute(
                """INSERT INTO tank.zinzan_channels(tenant_id,channel_id,slug,approved_by,approved_at)
                VALUES($1,$2,$3,$4,$5)""",
                tenant,
                body.channel_id,
                body.channel_slug,
                body.approved_by,
                body.approved_at,
            )
            await notice(conn, tenant, "tngo.connected", body.channel_slug)
            return {
                "tenant_id": tenant,
                "binding": await current(conn, tenant),
                "state_key": "tngo.connected",
            }

    @router.post(
        "/v1/services/tngo/zinzan/binding", dependencies=[Depends(require_service)]
    )
    async def lookup(body: Lookup):
        # Brand Studio keeps no copy of the binding: it reads it here to show the state or to unbind.
        async with service_transaction(tank) as conn:
            row = await conn.fetchrow(
                """SELECT binding_id,channel_id,slug,approved_at FROM tank.zinzan_channels
                WHERE channel_id=$1""",
                body.channel_id,
            )
        return {"binding": dict(row) if row else None}

    @router.post(
        "/v1/services/tngo/zinzan/unbind", dependencies=[Depends(require_service)]
    )
    async def release(body: Unbind):
        async with service_transaction(tank) as conn:
            row = await conn.fetchrow(
                """DELETE FROM tank.zinzan_channels
                WHERE binding_id=$1 AND channel_id=$2 AND approved_at<=$3 RETURNING tenant_id,slug""",
                body.binding_id,
                body.channel_id,
                body.approved_at,
            )
            if not row:
                raise HTTPException(409, "channel binding changed")
            await notice(conn, row["tenant_id"], "tngo.unbound", row["slug"])
        return {"state_key": "tngo.unbound"}

    return router
