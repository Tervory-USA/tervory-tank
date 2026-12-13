"""Default-off private-viewer attestations; existing Workspace OIDC and Tank trust only."""
import json
import os
import re
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from command_tools._user_assertion import SignedUser, sign_assertion
import identity_oidc as oidc

TARGET = re.compile(r"/v1/zinzan/private-viewer/[A-Za-z0-9_/?=&.%~-]{1,4096}")


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    method: str = Field(pattern=r"^(GET|POST)$")
    target: str = Field(min_length=1, max_length=4096)


async def attest(request, actor, method, target):
    if os.environ.get("ZINZAN_PRIVATE_ACCOUNT_BRIDGE") != "tank-signed-v1":
        raise HTTPException(503, "account_bridge_unavailable")
    if not TARGET.fullmatch(target) or "#" in target or "%" in target.split("?")[0]:
        raise HTTPException(422, "account_target")
    # Actor alone omits issuer, selected organisation and credential expiry. Never
    # reconstruct these from user/email strings or accept a principal in the body.
    token = request.headers.get("x-trigger-signin-token", "")
    org = request.headers.get("x-trigger-signin-org", "")
    try:
        await oidc.registry.refresh()
        claims = await oidc.verify(token, workspace=True)
        tenant, subject, admin = oidc.principal(claims, org_id=org, workspace=True)
        now = int(time.time())
        if (claims.get("iss") != oidc.ISSUER or str(tenant) != str(actor.tenant_id)
                or subject != actor.user_id or type(claims.get("exp")) is not int
                or claims["exp"] <= now):
            raise ValueError
    except (oidc.IdentityError, ValueError, TypeError, KeyError):
        raise HTTPException(401, "account_identity") from None
    principal = {"issuer": claims["iss"], "subject": subject, "organisation_id": org,
                 "tenant": str(tenant), "member": True, "expires_at": claims["exp"]}
    key = os.environ.get("TANK_KEY_RIG", "")
    if not key:
        raise HTTPException(503, "account_bridge_unavailable")
    raw = json.dumps(principal, separators=(",", ":"), allow_nan=False).encode()
    assertion = sign_assertion("rig", SignedUser(str(tenant), subject, "member"), method, target, raw, key=key)
    return {"principal": principal, "assertion": assertion}


def build_router():
    from command import Actor, identity
    router = APIRouter()

    @router.post("/v1/access/zinzan/viewer-attestation")
    async def create(body: Target, request: Request, response: Response, actor: Actor = Depends(identity)):
        response.headers["Cache-Control"] = "private, no-store"
        return await attest(request, actor, body.method, body.target)

    return router
