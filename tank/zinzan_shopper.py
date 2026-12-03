"""Server-only published-film delegation. TNGO attests playback; Tank owns store scope."""

import hashlib
import os
import secrets
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from command_tools._user_assertion import PostgresNonces, signed_user
from storage import PLATFORM_TENANT
from tenant_db import tenant_scope
from zinzan_channels import require_service, service_transaction


Reference = Annotated[
    str, StringConstraints(min_length=1, max_length=200, pattern=r"^\S+$")
]


class ShopperScope(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    binding_id: UUID
    channel_id: Reference
    film_id: Reference
    cart_id: Reference
    operation: Literal["timeline.read", "cart.add", "cart.read", "checkout.submit"]


class VerifyScope(ShopperScope):
    tenant_id: UUID
    member_id: Reference
    authority: SecretStr = Field(min_length=43, max_length=43)


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def build_router(tank, authenticate):
    router = APIRouter()

    @router.post(
        "/v1/services/tngo/zinzan/shopper", dependencies=[Depends(require_service)]
    )
    async def issue(body: ShopperScope, request: Request, response: Response):
        # TNGO has no tenant credential. The platform assertion signs the server's
        # film/channel pair and cart after TNGO has authorized member playback.
        with tenant_scope(PLATFORM_TENANT):
            member = await signed_user(
                request,
                tenant_id=PLATFORM_TENANT,
                product="tngo-film-shopper",
                required=True,
                key=os.environ.get("ZINZAN_TNGO_SERVICE_TOKEN", ""),
                nonces=PostgresNonces(tank.pool(), "tank"),
            )
        if member.role != "member" or any(c.isspace() for c in member.user_id):
            raise HTTPException(403, "member required")
        async with service_transaction(tank) as conn:
            # Keep this binding and its enablement stable until the grant commits.
            tenant = await conn.fetchval(
                """SELECT c.tenant_id FROM tank.zinzan_channels c
                   JOIN tank.zinzan_grants g USING (tenant_id)
                   WHERE binding_id=$1 AND channel_id=$2 AND g.enabled FOR SHARE OF c, g""",
                body.binding_id,
                body.channel_id,
            )
            if tenant is None:
                raise HTTPException(403, "shopping unavailable")
            await conn.execute(
                "SELECT set_config('app.tenant_id',$1,true)", str(tenant)
            )
            await conn.execute(
                "DELETE FROM tank.zinzan_shopper_authorities WHERE tenant_id=$1 AND expires_at<=now()",
                tenant,
            )
            token = secrets.token_urlsafe(32)
            expires = await conn.fetchval(
                """INSERT INTO tank.zinzan_shopper_authorities
                   (tenant_id, token_hash, binding_id, member_id, film_id, cart_id, operation, expires_at)
                   VALUES($1,$2,$3,$4,$5,$6,$7,clock_timestamp()+interval '60 seconds') RETURNING expires_at""",
                tenant,
                digest(token),
                body.binding_id,
                member.user_id,
                body.film_id,
                body.cart_id,
                body.operation,
            )
        response.headers["Cache-Control"] = "no-store"
        return {
            **body.model_dump(),
            "member_id": member.user_id,
            "tenant_id": tenant,
            "authority": token,
            "expires_at": expires,
        }

    @router.post("/v1/agents/zinzan/shopper/verify")
    async def verify(body: VerifyScope, request: Request, response: Response):
        await authenticate(body, request, body.tenant_id)
        with tenant_scope(body.tenant_id):
            async with tank.pool().acquire() as conn:
                # The FK cascades on release/rebind. DELETE consumes this single
                # operation exactly once, including across concurrent workers.
                ok = await conn.fetchval(
                    """DELETE FROM tank.zinzan_shopper_authorities a
                       USING tank.zinzan_channels c, tank.zinzan_grants g
                       WHERE a.tenant_id=$1 AND a.token_hash=$2 AND a.binding_id=$3
                         AND c.tenant_id=a.tenant_id AND c.binding_id=a.binding_id AND c.channel_id=$4
                         AND g.tenant_id=a.tenant_id AND g.enabled
                         AND a.member_id=$5 AND a.film_id=$6 AND a.cart_id=$7 AND a.operation=$8
                         AND a.expires_at>clock_timestamp() RETURNING true""",
                    body.tenant_id,
                    digest(body.authority.get_secret_value()),
                    body.binding_id,
                    body.channel_id,
                    body.member_id,
                    body.film_id,
                    body.cart_id,
                    body.operation,
                )
        if not ok:
            raise HTTPException(403, "shopping unavailable")
        response.headers["Cache-Control"] = "no-store"
        return body.model_dump(exclude={"authority"})

    return router
