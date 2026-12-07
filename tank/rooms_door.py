"""The rooms door: per-tenant rooms on Tervory's own servers (founder plan, Gate 3).

Rig store rooms were started by Autumbra's lifecycle service through Coolify (RIG_COOLIFY_*).
The new servers run no Coolify, and nothing on them may reach the Docker daemon. So Tank only
records what should exist, and the server applies it:

1. Tank writes an order (create or destroy a room for one tenant) to tank.room_orders.
2. Every minute the server's updater (ops/servers/updater.py rooms, on the room server only) runs
   `python rooms_door.py next` inside the tank container: the queued orders, oldest first, each
   claimed as applying. It starts or stops the room with the room compose of the signed release
   and the locked image, then runs `python rooms_door.py report <id> done|failed`.
3. The report moves the product's own record on (Rig: tank.rig_rooms; Autumbra Enforce:
   tank.autumbra_enforce_rooms; created or destroyed).

Nothing here starts a container or holds a secret; the room's database password is made and kept
on the server. Destroy keeps the room's volumes (its data stays on the server until removed by hand).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any
from uuid import UUID

# Product -> room name prefix (ops/servers/updater.py ROOM_PREFIXES holds the same names).
PRODUCTS = {"rig": "rig-room-", "autumbra": "autumbra-enforce-"}
ACTIONS = ("create", "destroy")
# What a report does to the product's own record.
STATES = {("create", "done"): "created", ("create", "failed"): "unknown",
              ("destroy", "done"): "destroyed", ("destroy", "failed"): "unknown"}
# Each product's own record of its rooms.
RECORDS = {"rig": "tank.rig_rooms", "autumbra": "tank.autumbra_enforce_rooms"}
# An order claimed this long ago without a report is handed out again (the server restarted).
STALE_MINUTES = 15


def on() -> bool:
    """True on the new servers: the layout sets ROOMS_DOOR=servers on Tank."""
    return os.environ.get("ROOMS_DOOR", "") == "servers"


def room_name(product: str, tenant_id: Any) -> str:
    return PRODUCTS[product] + str(UUID(str(tenant_id)))


async def place(conn, product: str, tenant_id: Any, action: str) -> int:
    """Queue one order; a second order for the same room waits behind the first."""
    if product not in PRODUCTS or action not in ACTIONS:
        raise ValueError("unknown room order")
    return await conn.fetchval(
        "INSERT INTO tank.room_orders(product, tenant_id, action) VALUES($1,$2,$3) RETURNING id",
        product, UUID(str(tenant_id)), action)


async def claim(conn) -> list[dict[str, Any]]:
    """The orders to apply now: the oldest open order of each room, claimed as applying."""
    rows = await conn.fetch(
        """
        WITH open AS (
            SELECT DISTINCT ON (product, tenant_id) id, state, claimed_at
            FROM tank.room_orders WHERE state IN ('queued', 'applying')
            ORDER BY product, tenant_id, id
        )
        UPDATE tank.room_orders o SET state='applying', claimed_at=now(), updated_at=now()
        FROM open
        WHERE o.id = open.id AND (open.state = 'queued'
              OR open.claimed_at < now() - make_interval(mins => $1))
        RETURNING o.id, o.product, o.tenant_id, o.action
        """, STALE_MINUTES)
    return [{"id": r["id"], "product": r["product"], "tenant_id": str(r["tenant_id"]),
             "action": r["action"], "room": room_name(r["product"], r["tenant_id"])}
            for r in sorted(rows, key=lambda r: r["id"])]


async def report(conn, order_id: int, outcome: str, detail: str = "") -> dict[str, Any]:
    if outcome not in ("done", "failed"):
        raise ValueError("outcome must be done or failed")
    async with conn.transaction():
        row = await conn.fetchrow(
            "UPDATE tank.room_orders SET state=$2, detail=$3, updated_at=now() "
            "WHERE id=$1 AND state='applying' RETURNING product, tenant_id, action",
            order_id, outcome, detail[:500])
        if row is None:
            raise LookupError("no order is being applied with that id")
        await conn.execute(
            f"UPDATE {RECORDS[row['product']]} SET state=$2, updated_at=now() WHERE tenant_id=$1",
            row["tenant_id"], STATES[(row["action"], outcome)])
    return {"id": order_id, "product": row["product"], "tenant_id": str(row["tenant_id"]),
            "action": row["action"], "outcome": outcome}


async def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Room orders for the server's updater")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("next")
    p = sub.add_parser("report")
    p.add_argument("id", type=int)
    p.add_argument("outcome", choices=("done", "failed"))
    p.add_argument("detail", nargs="?", default="")
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise SystemExit("DATABASE_URL is not set")
    import asyncpg
    conn = await asyncpg.connect(url)
    try:
        if args.command == "next":
            print(json.dumps(await claim(conn)))
        else:
            print(json.dumps(await report(conn, args.id, args.outcome, args.detail)))
    finally:
        await conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
