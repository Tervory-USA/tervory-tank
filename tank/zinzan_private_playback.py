"""Disabled private Mux lease signer for the authenticated Zin.Zan edge only.

Publication/media authority remains the Worker's D1 lookup; a browser never
chooses a playback ID or receives this provider token. No provider API call.
"""
import os
import re
import time
from uuid import UUID
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from command_tools._user_assertion import PostgresNonces, signed_user
from tenant_db import tenant_scope
from moot_mux import mint_playback_jwt, signed_playback_url, MuxError


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    tenant_id: UUID
    publication_id: UUID
    video_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,200}$")
    revision: int = Field(strict=True, ge=1)
    video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    asset_id: str = Field(pattern=r"^[A-Za-z0-9]{10,80}$")
    playback_id: str = Field(pattern=r"^[A-Za-z0-9]{10,80}$")
    expires_at: int = Field(strict=True)


def lease(reference):
    if os.environ.get("ZINZAN_PRIVATE_MUX") != "signed-hls-v1":
        raise HTTPException(503, "private_playback_unavailable")
    now = int(time.time())
    if not now < reference.expires_at <= now + 60:
        raise HTTPException(403, "private_playback_expiry")
    try:
        # Reuse the signer implementation, never another product's key defaults.
        token = mint_playback_jwt(reference.playback_id, ttl_s=60, now=now, environ={
            "MOOT_MUX_SIGNING_KEY_ID": os.environ.get("ZINZAN_MUX_SIGNING_KEY_ID", ""),
            "MOOT_MUX_SIGNING_PRIVATE_KEY": os.environ.get("ZINZAN_MUX_SIGNING_PRIVATE_KEY", ""),
        })
    except MuxError:
        raise HTTPException(503, "private_playback_unavailable") from None
    return {"format": "zinzan-private-mux/1", "reference": reference.model_dump(mode="json"),
            "manifest": signed_playback_url(reference.playback_id, token)}


def build_router(tank):
    router = APIRouter()

    @router.post("/v1/agents/zinzan/private-playback")
    async def create(body: Reference, request: Request, response: Response):
        if os.environ.get("ZINZAN_PRIVATE_MUX") != "signed-hls-v1":
            raise HTTPException(503, "private_playback_unavailable")
        with tenant_scope(body.tenant_id):
            user = await signed_user(request, tenant_id=str(body.tenant_id), product="zinzan-edge", required=True,
                                     key=os.environ.get("TANK_KEY_RIG", ""), nonces=PostgresNonces(tank.pool(), "tank"))
        if (user.role, user.user_id) != ("service", "zinzan-edge"):
            raise HTTPException(403, "service_assertion_required")
        response.headers["Cache-Control"] = "private, no-store"
        return lease(body)

    return router
