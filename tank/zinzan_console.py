"""Zin.Zan console: Dot analytics and the dealer no-reply time, tenant-scoped (Figma page 20, frame E).

Reads the Zin.Zan room's events table (agent_rig.video_shop_events, written by
tervory-zinzan agents/video_shop/video_events.py). The room creates the table and its
app.tenant_id RLS policy; Tank only reads it. Every query names the signed-in tenant
and runs inside TenantPool's transaction, which sets app.tenant_id for that tenant.
No personal data is held in these rows (tenant, video, moment, SKU, type, time).

The dealer no-reply time is the client's own setting (tank.zinzan_settings, RLS like the
other tenant tables). Zin.Zan passes it as reply_hours when it creates a transfer request.
"""
from __future__ import annotations

from typing import Literal

import json
import os
import secrets
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from command import Actor, identity

TABLE = "agent_rig.video_shop_events"
# The events the room records today (video_events.TYPES) and the order event the kiosk
# work adds. A type the room does not record yet counts 0 until it does.
COUNTS = (
    ("views", "video_view"),
    ("dots_shown", "dot_shown"),
    ("taps", "dot_tap"),
    ("adds_to_cart", "add_to_cart"),
    ("checkouts", "checkout_started"),
    ("orders", "order"),
)
ROWS = 500
CONSOLE_SESSION = "/v1/zinzan/console/session"
SHOPIFY_CLAIM = "/v1/zinzan/admin/shopify/claim"
# The store's Zin.Zan keys, made by Tank on the first Shopify claim and kept sealed in Rig's vault.
KEYS = "zinzan_store_keys"
COLUMNS = ",".join(f"count(*) FILTER (WHERE type='{kind}')::bigint AS {name}" for name, kind in COUNTS)
# Used until the client sets a time. Founder decision pending (listed on the PR).
DEFAULT_NO_REPLY_HOURS = 48


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shop: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$", max_length=120)
    claim: str = Field(min_length=16, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")


def edge_origin() -> str | None:
    origin = os.environ.get("ZINZAN_CONSOLE_ORIGIN", "https://zinzan.tervory.com").strip().rstrip("/")
    parts = urlsplit(origin)
    return None if parts.scheme != "https" or parts.path or parts.query or parts.fragment else origin


async def store_keys(pool, tenant_id) -> dict:
    """The tenant's publishable and admin keys, made once. Later claims reuse them, because the
    edge only accepts the admin key whose hash it already holds for the tenant's store."""
    import vault

    context = f"plugins:v1:{tenant_id}:rig.vault:secret:{KEYS}"
    async with pool.acquire() as conn:
        sealed = await conn.fetchval("SELECT sealed FROM tank.vault_items WHERE tenant_id=$1 AND vault='rig.vault' "
                                     "AND kind='secrets' AND name=$2", tenant_id, KEYS)
        if sealed:
            return json.loads(vault.open_seal(sealed, context)["value"])
        keys = {"publishable_key": "rk_pub_" + secrets.token_urlsafe(32),
                "admin_key": "rk_admin_" + secrets.token_urlsafe(32)}
        metadata = json.dumps({"name": KEYS, "purpose": "zinzan", "mask": "••••••••"})
        stored = await conn.fetchval("""INSERT INTO tank.vault_items(tenant_id,vault,kind,name,metadata,sealed)
            VALUES($1,'rig.vault','secrets',$2,$3::jsonb,$4)
            ON CONFLICT(tenant_id,vault,kind,name) DO UPDATE SET name=excluded.name RETURNING sealed""",
            tenant_id, KEYS, metadata, vault.seal({"value": json.dumps(keys)}, context))
    # Two claims at once keep whichever pair was stored first.
    return json.loads(vault.open_seal(stored, context)["value"])


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    no_reply_hours: int = Field(ge=1, le=720)


def totals(row) -> dict:
    data = {name: int((row or {}).get(name) or 0) for name, _ in COUNTS}
    # Events carry no shopper session, so a tap cannot be joined to its order yet.
    data["first_tap_to_order_ms"] = None
    return data


async def analytics(pool, tenant_id, by: str) -> dict:
    key = "video_id" if by == "video" else "sku"
    async with pool.acquire() as conn:
        if await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", TABLE) is not True:
            return {"by": by, "totals": totals(None), "rows": []}
        total = await conn.fetchrow(f"SELECT {COLUMNS} FROM {TABLE} WHERE tenant_id=$1", tenant_id)
        rows = await conn.fetch(
            f"SELECT {key} AS key,{COLUMNS} FROM {TABLE} WHERE tenant_id=$1 AND {key} IS NOT NULL "
            f"GROUP BY {key} ORDER BY views DESC,{key} LIMIT $2", tenant_id, ROWS)
    return {"by": by, "totals": totals(dict(total) if total else None),
            "rows": [{"key": str(row["key"]), **totals(dict(row))} for row in rows]}


def build_router(tank) -> APIRouter:
    router = APIRouter(prefix="/v1/access/zinzan", tags=["zinzan"])

    @router.get("/analytics")
    async def dot_analytics(response: Response, by: Literal["video", "product"] = "video",
                            actor: Actor = Depends(identity)):
        response.headers["Cache-Control"] = "private, no-store"
        return await analytics(tank.pool(), actor.tenant_id, by)

    @router.get("/settings")
    async def settings(response: Response, actor: Actor = Depends(identity)):
        response.headers["Cache-Control"] = "private, no-store"
        async with tank.pool().acquire() as conn:
            hours = await conn.fetchval("SELECT no_reply_hours FROM tank.zinzan_settings WHERE tenant_id=$1",
                                        actor.tenant_id)
        return {"no_reply_hours": hours or DEFAULT_NO_REPLY_HOURS, "set": hours is not None}

    @router.post("/settings")
    async def save_settings(body: Settings, response: Response, actor: Actor = Depends(identity)):
        response.headers["Cache-Control"] = "private, no-store"
        async with tank.pool().acquire() as conn:
            hours = await conn.fetchval("""INSERT INTO tank.zinzan_settings(tenant_id,no_reply_hours,updated_by)
                VALUES($1,$2,$3) ON CONFLICT (tenant_id) DO UPDATE
                SET no_reply_hours=EXCLUDED.no_reply_hours,updated_by=EXCLUDED.updated_by,updated_at=now()
                RETURNING no_reply_hours""", actor.tenant_id, body.no_reply_hours, actor.user_id)
        return {"no_reply_hours": hours, "set": True}

    @router.post("/console-link")
    async def console_link(response: Response, actor: Actor = Depends(identity)):
        """A one-use link to the store console on the Zin.Zan edge (tervory-zinzan console_web.py).

        The assertion rides in the URL fragment, so it reaches no server log; the edge accepts it
        once, within 60 seconds, and keeps its own 8-hour session cookie. Owners and admins only.
        """
        response.headers["Cache-Control"] = "private, no-store"
        if not (actor.founder or actor.tenant_admin):
            raise HTTPException(403, "This tool is not available to this user")
        key = os.environ.get("TANK_KEY_RIG", "").strip()
        origin = os.environ.get("ZINZAN_CONSOLE_ORIGIN", "https://zinzan.tervory.com").strip().rstrip("/")
        parts = urlsplit(origin)
        if not key or parts.scheme != "https" or parts.path or parts.query or parts.fragment:
            raise HTTPException(503, "Zin.Zan console unavailable")
        from command_tools._user_assertion import SignedUser, sign_assertion
        tenant = str(actor.tenant_id)
        user = SignedUser(tenant, actor.user_id, "owner" if actor.founder else "admin")
        assertion = sign_assertion("rig", user, "POST", CONSOLE_SESSION, b"", key=key)
        return {"url": origin + "/console#" + urlencode({"t": tenant, "a": assertion}), "expires_in": 60}

    @router.post("/shopify/claim")
    async def shopify_claim(body: Claim, response: Response, actor: Actor = Depends(identity)):
        """Connects the shop that installed the Zin.Zan Shopify app to this tenant (tervory-zinzan
        edge/src/shopify_app.py claim). Workspace's /zinzan/connect page sends {shop, claim} from
        the install's fragment; Tank holds the store keys and signs the edge call. Owners and admins only.
        """
        response.headers["Cache-Control"] = "private, no-store"
        if not (actor.founder or actor.tenant_admin):
            raise HTTPException(403, "This tool is not available to this user")
        key, origin = os.environ.get("TANK_KEY_RIG", "").strip(), edge_origin()
        if not key or not origin:
            raise HTTPException(503, "Zin.Zan unavailable")
        keys = await store_keys(tank.pool(), actor.tenant_id)
        raw = json.dumps({"shop": body.shop, "claim": body.claim, "publishable_key": keys["publishable_key"]},
                         separators=(",", ":")).encode()
        from command_tools._user_assertion import SignedUser, sign_assertion
        import httpx
        tenant = str(actor.tenant_id)
        user = SignedUser(tenant, actor.user_id, "owner" if actor.founder else "admin")
        headers = {"Content-Type": "application/json", "X-Tervory-Tenant": tenant, "X-Rig-Key": keys["admin_key"],
                   "X-Tervory-User-Assertion": sign_assertion("rig", user, "PUT", SHOPIFY_CLAIM, raw, key=key)}
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
                answer = await client.put(origin + SHOPIFY_CLAIM, content=raw, headers=headers)
        except httpx.HTTPError:
            raise HTTPException(503, "Zin.Zan unavailable") from None
        if answer.status_code == 200:
            return {"connected": True, "shop": body.shop}
        if answer.status_code == 403:
            # A wrong, used or week-old claim: the merchant installs the app again for a fresh one.
            raise HTTPException(410, "claim_expired")
        if answer.status_code in (409, 422):
            raise HTTPException(answer.status_code, "shopify_refused" if answer.status_code == 409 else "invalid")
        raise HTTPException(503, "Zin.Zan unavailable")

    return router
