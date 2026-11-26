"""Origin-bound public widget. Sign-in evidence and CRM consent are distinct events."""
import asyncio
import hashlib
import ipaddress
import re
from pathlib import Path

import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool

from identity_oidc import ORG_CLAIM
from tenant_db import tenant_scope
from trigger_customer_config import ISSUER, POOL, clients, key_digest, not_configured, wording

router = APIRouter(prefix="/v1/customer-widget")
JWKS = jwt.PyJWKClient(ISSUER + "/oauth/v2/keys", timeout=5)
ASSETS = Path(__file__).with_name("customer_widget")


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    consent: StrictBool
    consent_version: str
    marketing: StrictBool = False


def application(key, request):
    client = clients().get(key_digest(key))
    if client is None or request.headers.get("origin") not in client.origins:
        raise HTTPException(403, "Widget origin refused")
    return client


def cors(request):
    return {"Access-Control-Allow-Origin": request.headers["origin"], "Vary": "Origin",
            "Cache-Control": "no-store"}


def verified(token, client):
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise ValueError
        key = JWKS.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], issuer=ISSUER, audience=client.audience,
                            options={"require": ["iss", "aud", "sub", "iat", "exp", "auth_time"]})
        if (claims.get("azp", client.audience) != client.audience
                or (isinstance(claims["aud"], list) and len(claims["aud"]) > 1 and "azp" not in claims)
                or claims.get(ORG_CLAIM) != client.org or not re.fullmatch(r"[A-Za-z0-9._-]+", claims["sub"])):
            raise ValueError
        return claims
    except (jwt.PyJWTError, TypeError, ValueError, KeyError):
        raise HTTPException(401, "Customer session refused") from None


@router.get("/assets/{name}", include_in_schema=False)
async def asset(name: str):
    if name not in {"widget.js", "oidc-client-ts.min.js"}:
        raise HTTPException(404)
    return FileResponse(ASSETS / name, media_type="text/javascript")


@router.options("/{key}/{operation}")
async def preflight(key: str, operation: str, request: Request):
    application(key, request)
    return Response(status_code=204, headers={**cors(request), "Access-Control-Allow-Methods": "GET, POST",
                                              "Access-Control-Allow-Headers": "Authorization, Content-Type"})


@router.get("/{key}/config")
async def widget_config(key: str, request: Request):
    client = application(key, request)
    return JSONResponse({"issuer": ISSUER, "client_id": client.audience, "organization": client.org,
                         "wording": wording(client.tenant)}, headers=cors(request))


async def audit(conn, client, user_id, request, decision, version, marketing):
    peer = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(peer)
        ip_class = "private" if not address.is_global else f"ipv{address.version}-public"
    except ValueError:
        ip_class = "unknown"
    await conn.execute("""INSERT INTO tank.customer_consent_events
        (tenant_id,user_id,choice,consent_version,marketing,ip_class,user_agent)
        VALUES($1,$2,$3,$4,$5,$6,$7)""", client.tenant, user_id, decision, version, marketing,
                       ip_class, request.headers.get("user-agent", ""))


@router.post("/{key}/{operation}")
async def customer_operation(key: str, operation: str, request: Request):
    client = application(key, request)
    if operation not in {"session", "consent", "withdraw"}:
        raise HTTPException(404)
    words = wording(client.tenant)
    if operation == "consent" and not words:
        raise not_configured()
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Customer session required")
    claims = await asyncio.to_thread(verified, token, client)
    user_id = POOL + ":" + claims["sub"]
    try:
        body = await request.json()
        decision = Decision.model_validate(body) if operation == "consent" else None
        if not decision and body != {}:
            raise ValueError
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid customer request") from None
    if decision and decision.consent_version != words["consent_version"]:
        raise HTTPException(409, "Consent version changed")

    from main import box_region, pool
    from trigger_crm import customer_binding, sync_customer_contact
    if decision and decision.consent:
        customer_binding(client.tenant, user_id)
    with tenant_scope(client.tenant):
        async with pool().acquire() as conn:
            if not await conn.fetchval("""SELECT row_security_active('tank.customer_signins')
                  AND row_security_active('tank.customer_consent_events')
                  AND row_security_active('tank.customer_login_events')"""):
                raise not_configured()
            await conn.execute("""INSERT INTO tank.customer_signins (tenant_id,user_id,region)
                VALUES ($1,$2,$3) ON CONFLICT DO NOTHING""", client.tenant, user_id, box_region())
            current = await conn.fetchrow("""SELECT choice,consent_version FROM tank.customer_signins
                WHERE tenant_id=$1 AND user_id=$2 FOR UPDATE""", client.tenant, user_id)
            choice = current["choice"]
            if decision and decision.consent and choice == "withdrawn":
                raise HTTPException(409, "Consent withdrawn")
            if operation == "session":
                # A replay or reload of the same authenticated session counts once.
                digest = hashlib.sha256(token.encode("ascii")).digest()
                await conn.execute("""INSERT INTO tank.customer_login_events(tenant_id,user_id,session_hash,region)
                    VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING""", client.tenant, user_id, digest, box_region())
            elif decision or choice == "yes":
                choice = ("yes" if decision.consent else "no") if decision else "withdrawn"
                version = decision.consent_version if decision else current["consent_version"]
                marketing = bool(decision and decision.consent and decision.marketing)
                await audit(conn, client, user_id, request, choice, version, marketing)
                await conn.execute("""UPDATE tank.customer_signins SET choice=$3,consent_version=$4
                    WHERE tenant_id=$1 AND user_id=$2""", client.tenant, user_id, choice, version)
        # Commit consent before the external write. Recheck under the same row
        # lock so that a committed withdrawal always stops subsequent updates.
        if decision and decision.consent:
            async with pool().acquire() as conn:
                choice = await conn.fetchval("""SELECT choice FROM tank.customer_signins
                    WHERE tenant_id=$1 AND user_id=$2 FOR UPDATE""", client.tenant, user_id)
                if choice == "yes":
                    await sync_customer_contact(client.tenant, user_id, claims)
                    await conn.execute("""UPDATE tank.customer_signins SET contact_at=COALESCE(contact_at,now())
                        WHERE tenant_id=$1 AND user_id=$2""", client.tenant, user_id)
    return JSONResponse({"choice": choice}, headers=cors(request))
