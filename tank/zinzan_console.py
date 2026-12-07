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

import os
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
COLUMNS = ",".join(f"count(*) FILTER (WHERE type='{kind}')::bigint AS {name}" for name, kind in COUNTS)
# Used until the client sets a time. Founder decision pending (listed on the PR).
DEFAULT_NO_REPLY_HOURS = 48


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

    return router
