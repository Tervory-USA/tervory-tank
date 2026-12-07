"""Tenant-scoped, audited self-serve activation for a verified hosted session."""
import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import StrictBool

from command import Actor, Body, SQUADS, change_squad, db, identity, require_founder

router = APIRouter(prefix="/v1/workspace/signon", tags=["workspace"])


class Selection(Body):
    products: list[str]
    terms_version: str
    accepted: StrictBool


class Eligibility(Body):
    self_serve: StrictBool


class Suspension(Body):
    suspended: StrictBool


class Profile(Body):
    ships_across_states: StrictBool
    sells_regulated: StrictBool
    # The store's own checkout (Shopify, WooCommerce, BigCommerce...) already charges sales tax.
    # Tax skills then only estimate and report; they never add tax to the store's total.
    store_checkout_charges_tax: StrictBool


async def lock_organisation(conn, tenant_id):
    await conn.execute("INSERT INTO tank.signon_organisations(tenant_id) VALUES($1) ON CONFLICT DO NOTHING", tenant_id)
    return await conn.fetchval("SELECT suspended FROM tank.signon_organisations WHERE tenant_id=$1 FOR UPDATE", tenant_id)


async def audit(conn, actor, event, products, decision, terms=None):
    await conn.execute("""INSERT INTO tank.signon_events(tenant_id,actor,event,products,decision,terms_version)
        VALUES($1,$2,$3,$4,$5,$6)""", actor.tenant_id, actor.user_id, event, products, decision, terms)


async def record_founder_decision(conn, actor, agent, enabled):
    if enabled:
        await conn.execute("DELETE FROM tank.signon_revocations WHERE tenant_id=$1 AND agent=$2", actor.tenant_id, agent)
    else:
        await conn.execute("INSERT INTO tank.signon_revocations VALUES($1,$2) ON CONFLICT DO NOTHING", actor.tenant_id, agent)
    await audit(conn, actor, "founder_grant" if enabled else "founder_revoke", [agent], "applied")


@router.get("/products")
async def catalogue(response: Response, actor: Actor = Depends(identity)):
    response.headers["Cache-Control"] = "private, no-store"
    async with db().acquire() as conn:
        rows = await conn.fetch("""SELECT p.agent,p.self_serve,s.agent IS NOT NULL AS active
            FROM tank.squad_products p LEFT JOIN (
                SELECT agent FROM tank.tenant_squad WHERE tenant_id=$1
                UNION ALL SELECT agent FROM tank.squad_product_grants WHERE tenant_id=$1
            ) s ON s.agent=p.agent
            ORDER BY p.agent <> 'zinzan',p.agent""", actor.tenant_id)
        state = await conn.fetchrow("""SELECT
            EXISTS(SELECT 1 FROM tank.signon_registrations WHERE workspace_id=$1 AND sent) AS managed,
            EXISTS(SELECT 1 FROM tank.signon_events WHERE tenant_id=$1 AND event='organisation' AND decision='confirmed') AS organisation,
            EXISTS(SELECT 1 FROM tank.signon_events WHERE tenant_id=$1 AND event='product_choice' AND decision='active') AS chosen""", actor.tenant_id)
    products = [dict(row) for row in rows]
    current = "organisation" if not state["organisation"] else "products"
    if state["chosen"] and any(product["active"] for product in products):
        current = "store"
    return {"products": products, "terms_version": os.getenv("CLIENT_SIGNON_TERMS_VERSION") or None,
            "managed": state["managed"], "current": current}


@router.post("/organisation")
async def organisation(request: Request, actor: Actor = Depends(identity)):
    principal = getattr(request.state, "trigger_signin", {})
    if principal.get("credential_type") != "native" or not actor.tenant_admin:
        raise HTTPException(403, "signon.admin_required")
    if not getattr(request.state, "signin_email_verified", False):
        raise HTTPException(403, "signon.verified_email_required")
    async with db().acquire() as conn, conn.transaction():
        if await lock_organisation(conn, actor.tenant_id):
            raise HTTPException(403, "signon.organisation_suspended")
        if not await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM tank.signon_events WHERE tenant_id=$1
                AND event='organisation' AND decision='confirmed')""", actor.tenant_id):
            await audit(conn, actor, "organisation", [], "confirmed")
    return {"current": "products"}


async def refusal(conn, actor, native, verified, selection, products, version, suspended):
    if not native or not actor.tenant_admin:
        return "admin_required"
    if not verified:
        return "verified_email_required"
    if suspended:
        return "organisation_suspended"
    if not version:
        return "terms_unavailable"
    if not selection.accepted or selection.terms_version != version:
        return "terms_required"
    if not products or len(products) != len(selection.products):
        return "invalid_products"
    rows = await conn.fetch("""SELECT self_serve FROM tank.squad_products WHERE agent=ANY($1::text[])
        ORDER BY agent FOR SHARE""", products)
    if len(rows) != len(products) or not all(row["self_serve"] for row in rows):
        return "invite_only"
    if await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM tank.signon_revocations
            WHERE tenant_id=$1 AND agent=ANY($2::text[]))""", actor.tenant_id, products):
        return "founder_revoked"
    # A future plan check belongs here, before the first grant and inside the same transaction.
    return None


@router.post("/products")
async def activate(selection: Selection, request: Request, actor: Actor = Depends(identity)):
    principal = getattr(request.state, "trigger_signin", {})
    native = (principal.get("credential_type") == "native" and principal.get("user_id") == actor.user_id
              and principal.get("tenant_id") == actor.tenant_id and principal.get("tenant_admin") is True)
    verified = getattr(request.state, "signin_email_verified", False) is True
    version = os.getenv("CLIENT_SIGNON_TERMS_VERSION")
    products = sorted(SQUADS.intersection(selection.products))
    async with db().acquire() as conn, conn.transaction():
        suspended = await lock_organisation(conn, actor.tenant_id)
        denied = await refusal(conn, actor, native, verified, selection, products, version, suspended)
        if not denied:
            for product in products:
                await change_squad(conn, actor, product, True)
        await audit(conn, actor, "product_choice", products, denied or "active",
                    version if selection.accepted and selection.terms_version == version else None)
    if denied:
        raise HTTPException(503 if denied == "terms_unavailable" else 403, "signon." + denied)
    return {"active": products}


@router.put("/products/{agent}")
async def eligibility(agent: str, policy: Eligibility, actor: Actor = Depends(identity)):
    require_founder(actor)
    if agent not in SQUADS:
        raise HTTPException(404, "signon.unknown_product")
    async with db().acquire() as conn, conn.transaction():
        await conn.execute("UPDATE tank.squad_products SET self_serve=$2 WHERE agent=$1", agent, policy.self_serve)
        await audit(conn, actor, "product_policy", [agent], "self_serve" if policy.self_serve else "invite_only")
    return {"self_serve": policy.self_serve}


@router.put("/suspension")
async def suspension(policy: Suspension, actor: Actor = Depends(identity)):
    require_founder(actor)
    async with db().acquire() as conn, conn.transaction():
        await lock_organisation(conn, actor.tenant_id)
        await conn.execute("UPDATE tank.signon_organisations SET suspended=$2 WHERE tenant_id=$1", actor.tenant_id, policy.suspended)
        await audit(conn, actor, "organisation_policy", [], "suspended" if policy.suspended else "resumed")
    return {"suspended": policy.suspended}


@router.get("/events")
async def events(response: Response, before: int | None = None, actor: Actor = Depends(identity)):
    require_founder(actor)
    response.headers["Cache-Control"] = "private, no-store"
    async with db().acquire() as conn:
        rows = await conn.fetch("""SELECT id,actor,event,products,decision,terms_version,happened_at
            FROM tank.signon_events WHERE tenant_id=$1 AND ($2::bigint IS NULL OR id<$2)
            ORDER BY id DESC LIMIT 100""", actor.tenant_id, before)
    return [dict(row) for row in rows]


@router.get("/store-status")
async def store_status(response: Response, actor: Actor = Depends(identity)):
    """Read the retailer's saved connection and most recent importer receipt."""
    from access import rig_request
    if not actor.founder and (not actor.tenant_admin or not actor.squads.intersection({"zinzan", "rig"})):
        raise HTTPException(403, "signon.admin_required")
    response.headers["Cache-Control"] = "private, no-store"
    # Rig treats an empty commerce-connect body as a read of the saved configuration.
    store = await rig_request(actor, "commerce-connect", {})
    site = store.get("site")
    identifier = site or store.get("store_hash")
    connected = store.get("platform") in {"shopify", "woocommerce", "bigcommerce"} and isinstance(identifier, str) and bool(identifier)
    counts = None
    if connected and site:
        async with db().acquire() as conn:
            row = await conn.fetchrow("""SELECT (rig_summary->>'added')::integer AS added,
                (rig_summary->>'updated')::integer AS updated,(rig_summary->>'rejected')::integer AS rejected
                FROM tank.access_feed_batches WHERE tenant_id=$1 AND site=$2 AND rig_summary IS NOT NULL
                ORDER BY fetched_at DESC,id DESC LIMIT 1""", actor.tenant_id, site)
        if row is not None:
            counts = dict(row)
    return {"store": identifier if connected else None, "connection": "connected" if connected else "pending",
            "catalogue": "pending" if not counts else "needs_attention" if counts["rejected"] else "done",
            "counts": counts}


@router.get("/profile")
async def read_profile(response: Response, actor: Actor = Depends(identity)):
    response.headers["Cache-Control"] = "no-store"
    async with db().acquire() as conn:
        row = await conn.fetchrow("""SELECT ships_across_states,sells_regulated,store_checkout_charges_tax,group_owned
            FROM tank.signon_profile WHERE tenant_id=$1""", actor.tenant_id)
    return dict(row) if row else {"ships_across_states": False, "sells_regulated": False,
                                  "store_checkout_charges_tax": False, "group_owned": False}


@router.put("/profile")
async def save_profile(profile: Profile, request: Request, actor: Actor = Depends(identity)):
    """Save the sign-up answers and switch on the plugins (and skills) they call for."""
    import plugins
    principal = getattr(request.state, "trigger_signin", {})
    if principal.get("credential_type") != "native" or not actor.tenant_admin:
        raise HTTPException(403, "signon.admin_required")
    async with db().acquire() as conn, conn.transaction():
        if await lock_organisation(conn, actor.tenant_id):
            raise HTTPException(403, "signon.organisation_suspended")
        await conn.execute("""INSERT INTO tank.signon_profile(tenant_id,ships_across_states,sells_regulated,
                store_checkout_charges_tax,updated_by) VALUES($1,$2,$3,$4,$5)
            ON CONFLICT(tenant_id) DO UPDATE SET ships_across_states=$2,sells_regulated=$3,
                store_checkout_charges_tax=$4,updated_by=$5,updated_at=now()""",
            actor.tenant_id, profile.ships_across_states, profile.sells_regulated,
            profile.store_checkout_charges_tax, actor.user_id)
        group = await conn.fetchval("SELECT group_owned FROM tank.signon_profile WHERE tenant_id=$1", actor.tenant_id)
        result = await plugins.auto_install(conn, actor, {**profile.model_dump(), "group_owned": bool(group)})
        await audit(conn, actor, "profile", [item["name"] for item in result["installed"]], "saved")
    return {**profile.model_dump(), **result}


class GroupSite(Body):
    group_owned: StrictBool


@router.put("/group-site")
async def group_site(policy: GroupSite, actor: Actor = Depends(identity)):
    """Founder only: mark this organisation as one of the Tactical Nation, Inc group's own sites.

    Group sites get the full checkout flow, sales tax included. Client sites stop at add to cart,
    so the tax plugin never installs for them. Unmarking never removes an install.
    """
    import plugins
    require_founder(actor)
    async with db().acquire() as conn, conn.transaction():
        await lock_organisation(conn, actor.tenant_id)
        row = await conn.fetchrow("""INSERT INTO tank.signon_profile(tenant_id,group_owned,updated_by) VALUES($1,$2,$3)
            ON CONFLICT(tenant_id) DO UPDATE SET group_owned=$2,updated_by=$3,updated_at=now()
            RETURNING ships_across_states,sells_regulated,store_checkout_charges_tax""",
            actor.tenant_id, policy.group_owned, actor.user_id)
        result = await plugins.auto_install(conn, actor, {**dict(row), "group_owned": policy.group_owned})
        await audit(conn, actor, "group_site", [item["name"] for item in result["installed"]],
                    "group_owned" if policy.group_owned else "client")
    return {"group_owned": policy.group_owned, **result}
