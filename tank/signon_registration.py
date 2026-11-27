"""Private registration and tenant team invitations through the native identity API."""
import hashlib
import hmac
import ipaddress
import os
import re
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from typing import Literal

from command import Actor, Body, db, identity
from tenant_db import tenant_scope
from trigger_signin_config import ISSUER, PLATFORM, config, refresh

router = APIRouter(tags=["workspace"])
EMAIL = re.compile(r"[^@\s\x00-\x1f]+@[^@\s\x00-\x1f]+\.[^@\s\x00-\x1f]+")
ID = re.compile(r"[0-9]{1,30}")


class Contact(Body):
    email: str
    first_name: str
    last_name: str


class Invitation(Contact):
    role: Literal["org_admin", "member"]


def unavailable():
    return HTTPException(503, "signon.registration_unavailable")


def policy():
    try:
        key = os.environ["CLIENT_SIGNON_RATE_KEY"].encode()
        limits = [int(os.environ["CLIENT_SIGNON_" + name]) for name in
                  ("ADDRESS_LIMIT", "NETWORK_LIMIT", "WINDOW_SECONDS")]
        if not key or min(limits) <= 0 or not os.environ.get("CLIENT_SIGNON_PROVISION_TOKEN"):
            raise ValueError
        return key, *limits
    except (KeyError, ValueError):
        raise unavailable() from None


async def contact(request, model):
    try:
        person = model.model_validate(await request.json())
        if not EMAIL.fullmatch(person.email) or any(not value.strip() for value in (person.first_name, person.last_name)):
            raise ValueError
        return person
    except (ValueError, UnicodeError):
        raise HTTPException(422, "signon.invalid_contact") from None


def digest(key, kind, value):
    return hmac.digest(key, (kind + "/" + value).encode(), hashlib.sha256)


async def reserve(pool, key, person, address, limits):
    address_cap, network_cap, window = limits
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    prefix = 24 if address.version == 4 else 64
    network = ipaddress.ip_network((address, prefix), strict=False)
    email_hash = digest(key, "email", person.email.strip().casefold())
    buckets = [(email_hash, address_cap), (digest(key, "address", str(address)), address_cap),
               (digest(key, "network", str(network)), network_cap)]
    async with pool.acquire() as conn, conn.transaction():
        # Lock in the same order across workers before pruning or consuming the sliding window.
        for value, _ in sorted(buckets):
            await conn.execute("SELECT pg_advisory_xact_lock($1)", int.from_bytes(value[:8], "big", signed=True))
        await conn.execute("DELETE FROM tank.signon_attempts WHERE attempted_at <= clock_timestamp()-$1*interval '1 second'", float(window))
        for value, limit in buckets:
            if await conn.fetchval("SELECT count(*) FROM tank.signon_attempts WHERE bucket=$1", value) >= limit:
                return None
        await conn.executemany("INSERT INTO tank.signon_attempts(bucket) VALUES($1)", [(v,) for v, _ in buckets])
        return await conn.fetchrow("""INSERT INTO tank.signon_registrations(email_hash,workspace_id,org_id,subject)
            VALUES($1,$2,$3,$4) ON CONFLICT(email_hash) DO UPDATE SET email_hash=EXCLUDED.email_hash
            RETURNING *""", email_hash, uuid.uuid4(), str(uuid.uuid4().int % (10**29) + 10**29), str(uuid.uuid4()))


def native_client():
    return httpx.AsyncClient(base_url=ISSUER, headers={"authorization": "Bearer " + os.environ["CLIENT_SIGNON_PROVISION_TOKEN"]},
                             timeout=10, follow_redirects=False, trust_env=False)


async def api(client, method, path, *, org=None, body=None, missing=False):
    params = {"headers": {"x-zitadel-orgid": org}} if org else {}
    if body is not None:
        params["json"] = body
    try:
        reply = await client.request(method, path, **params)
        if missing and reply.status_code == 404:
            return None
        if not reply.is_success:
            raise unavailable()
        return reply.json()
    except (httpx.HTTPError, ValueError):
        raise unavailable() from None


async def ensure_org(client, org, tenant):
    name = "Tervory tenant " + str(tenant) + " " + org
    query = {"queries": [{"idQuery": {"id": org}}]}
    orgs = (await api(client, "POST", "/v2/organizations/_search", body=query)).get("result", [])
    if orgs:
        if len(orgs) != 1 or orgs[0].get("id") != org or orgs[0].get("name") != name:
            raise unavailable()
    elif (await api(client, "POST", "/v2/organizations", body={"organizationId": org, "name": name})).get("organizationId") != org:
        raise unavailable()


async def invite(client, person, org, subject, role, project):
    # Opaque native login names keep emails and names out of hosted setup redirects.
    user = await api(client, "GET", "/v2/users/" + subject, org=org, missing=True)
    if user is None:
        added = await api(client, "POST", "/v2/users/human", org=org, body={
            "userId": subject, "username": subject, "organization": {"orgId": org},
            "profile": {"givenName": person.first_name, "familyName": person.last_name},
            "email": {"email": person.email}})
        if added.get("userId") != subject:
            raise unavailable()
    else:
        saved = user.get("user", {})
        if saved.get("userId") != subject or saved.get("details", {}).get("resourceOwner") != org:
            raise unavailable()
    grants = (await api(client, "POST", "/management/v1/projectgrants/_search", body={"queries": [
        {"projectIdQuery": {"projectId": project}}, {"grantedOrgIdQuery": {"grantedOrgId": org}}]})).get("result", [])
    if grants:
        grant = grants[0] if len(grants) == 1 else {}
        if (grant.get("projectId") != project or grant.get("grantedOrgId") != org or
                grant.get("state") != "PROJECT_GRANT_STATE_ACTIVE" or role not in grant.get("grantedRoleKeys", [])):
            raise unavailable()
        grant_id = grant.get("grantId", "")
    else:
        grant_id = (await api(client, "POST", "/management/v1/projects/" + project + "/grants", body={
            "grantedOrgId": org, "roleKeys": ["org_admin", "member", "reviewer"]})).get("grantId", "")
    if not isinstance(grant_id, str) or not ID.fullmatch(grant_id):
        raise unavailable()
    assigned = (await api(client, "POST", "/management/v1/users/grants/_search", org=org, body={"queries": [
        {"projectIdQuery": {"projectId": project}}, {"userIdQuery": {"userId": subject}}]})).get("result", [])
    if assigned:
        if (len(assigned) != 1 or assigned[0].get("details", {}).get("resourceOwner") != org or
                assigned[0].get("userId") != subject or role not in assigned[0].get("roleKeys", [])):
            raise unavailable()
    else:
        await api(client, "POST", "/management/v1/users/" + subject + "/grants", org=org,
                  body={"projectId": project, "projectGrantId": grant_id, "roleKeys": [role]})
    await api(client, "POST", "/v2/users/" + subject + "/invite_code", org=org, body={})


@router.post("/v1/workspace/registration", status_code=202)
async def register(request: Request, response: Response):
    from main import box_region, TANK_API_KEY
    from command import key_matches
    if box_region() != "us-east" or os.getenv("CLIENT_SIGNON_REGISTRATION_ENABLED") != "true":
        raise HTTPException(404, "signon.registration_unavailable")
    if not key_matches(request.headers.get("x-tank-key", ""), TANK_API_KEY):
        raise HTTPException(403, "signon.origin_refused")
    key, address_cap, network_cap, window = policy()
    try:
        address = ipaddress.ip_address(request.headers.get("x-signon-address", ""))
    except ValueError:
        raise unavailable() from None
    person = await contact(request, Contact)
    response.headers["Cache-Control"] = "no-store"
    await refresh()
    project = config("us-east")["project_id"]
    pool = db()
    with tenant_scope(PLATFORM):
        row = await reserve(pool, key, person, address, (address_cap, network_cap, window))
        if row is None:
            await pool.execute("""INSERT INTO tank.signon_events(tenant_id,actor,event,products,decision)
                VALUES($1,'system','registration','{}','rate_limited')""", PLATFORM)
            raise HTTPException(429, "signon.registration_limited")
    tenant, org, subject = row["workspace_id"], row["org_id"], row["subject"]
    # Reservation commits first. A retry reuses all three identifiers after native or local failure.
    with tenant_scope(tenant):
        async with pool.acquire() as conn, conn.transaction():
            sent = await conn.fetchval("SELECT sent FROM tank.signon_registrations WHERE workspace_id=$1 FOR UPDATE", tenant)
            if not sent:
                async with native_client() as client:
                    await ensure_org(client, org, tenant)
                    await invite(client, person, org, subject, "org_admin", project)
                await conn.execute("INSERT INTO tank.case_study_clients(tenant_id) VALUES($1) ON CONFLICT DO NOTHING", tenant)
                await conn.execute("INSERT INTO tank.tenants(tenant_id,home_region,onboarded_by) VALUES($1,'us-east',$2)", tenant, subject)
                await conn.execute("INSERT INTO tank.trigger_signin_organisations(region,org_id,tenant_id) VALUES('us-east',$1,$2)", org, tenant)
                await conn.execute("UPDATE tank.signon_registrations SET sent=true WHERE workspace_id=$1", tenant)
                await conn.execute("""INSERT INTO tank.signon_events(tenant_id,actor,event,products,decision)
                    VALUES($1,$2,'registration','{}','invited')""", tenant, subject)
    if not sent:
        await refresh(force=True)
    return {"key": "signon.check_email"}


@router.post("/v1/workspace/signon/team", status_code=202)
async def team(request: Request, actor: Actor = Depends(identity)):
    principal = getattr(request.state, "trigger_signin", {})
    if principal.get("credential_type") != "native" or not (actor.tenant_admin or actor.founder):
        raise HTTPException(403, "signon.admin_required")
    if not getattr(request.state, "signin_email_verified", False):
        raise HTTPException(403, "signon.verified_email_required")
    key, *_ = policy()
    person = await contact(request, Invitation)
    record = config("us-east")
    org = next((org for org, tenant in record["organisations"].items() if tenant == str(actor.tenant_id)), None)
    if not org:
        raise unavailable()
    address = digest(key, str(actor.tenant_id), person.email.casefold())
    async with db().acquire() as conn, conn.transaction():
        from client_signon import audit, lock_organisation
        if await lock_organisation(conn, actor.tenant_id):
            raise HTTPException(403, "signon.organisation_suspended")
        row = await conn.fetchrow("""INSERT INTO tank.signon_team(tenant_id,address_hash,subject,role)
            VALUES($1,$2,$3,$4) ON CONFLICT(tenant_id,address_hash) DO UPDATE SET address_hash=EXCLUDED.address_hash
            RETURNING subject,role,sent""", actor.tenant_id, address, str(uuid.uuid4()), person.role)
        if row["role"] != person.role:
            raise HTTPException(409, "signon.invite_role_conflict")
    async with db().acquire() as conn, conn.transaction():
        if await lock_organisation(conn, actor.tenant_id):
            raise HTTPException(403, "signon.organisation_suspended")
        sent = await conn.fetchval("SELECT sent FROM tank.signon_team WHERE tenant_id=$1 AND address_hash=$2 FOR UPDATE",
                                   actor.tenant_id, address)
        if not sent:
            async with native_client() as client:
                await invite(client, person, org, row["subject"], person.role, record["project_id"])
            await conn.execute("UPDATE tank.signon_team SET sent=true WHERE tenant_id=$1 AND address_hash=$2", actor.tenant_id, address)
            await audit(conn, actor, "team_invite", [], person.role)
    return {"key": "signon.check_email"}
