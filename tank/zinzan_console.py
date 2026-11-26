"""Zin.Zan console: Dot analytics totals for the Workspace, tenant-scoped (Figma page 20, frame E).

Reads the Zin.Zan room's events table (agent_rig.video_shop_events, written by
tervory-zinzan agents/video_shop/video_events.py). The room creates the table and its
app.tenant_id RLS policy; Tank only reads it. Every query names the signed-in tenant
and runs inside TenantPool's transaction, which sets app.tenant_id for that tenant.
No personal data is held in these rows (tenant, video, moment, SKU, type, time).
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Response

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
COLUMNS = ",".join(f"count(*) FILTER (WHERE type='{kind}')::bigint AS {name}" for name, kind in COUNTS)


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

    return router
