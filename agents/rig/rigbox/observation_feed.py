"""Offer availability on individually vetted birdwatching supplier connections."""

import csv
import io
import json
from decimal import Decimal
from uuid import UUID


def is_empty_snapshot(data):
    """Recognize an explicit empty source document before the generic mapper rejects it."""
    contents = data.get("contents")
    if (data.get("parse_error") or data.get("rows") or data.get("encoding", "text") != "text"
            or not isinstance(contents, str) or not contents or len(contents) > 32_000):
        return False
    kind = data.get("format")
    if kind in {"csv", "tsv"} and data["provider"] == "catalogue":
        from rigbox.feeds.catalogue import REQUIRED
        columns = data.get("columns") or {}
        if not (set(REQUIRED) | {"gtin"}).issubset(columns):
            return False
        reader = csv.reader(io.StringIO(contents.removeprefix("\ufeff")),
                            delimiter="\t" if kind == "tsv" else ",", strict=True)
        try:
            headings = next(reader, [])
            return (bool(headings) and all(headings) and len(set(headings)) == len(headings)
                    and set(columns.values()).issubset(headings) and next(reader, None) is None)
        except csv.Error:
            return False
    if kind == "json":
        try:
            source = json.loads(contents)
        except (ValueError, RecursionError):
            return False
        if data["provider"] in {"shopify", "woocommerce"}:
            return source == {"products": []} or (data["provider"] == "woocommerce" and source == [])
        if data["provider"] == "catalogue":
            path = data.get("records_path")
            if path:
                for part in path.split("."):
                    if not isinstance(source, dict) or part not in source:
                        return False
                    source = source[part]
            return source == []
    return False


def identity_matches(row, vetted):
    gtin = str(row.get("gtin") or "")
    return (len(gtin) in (8, 12, 13, 14) and gtin.isascii() and gtin.isdigit()
            and gtin.zfill(14) == vetted["gtin"]
            and all(row[key] == vetted[key] for key in ("sku", "name", "brand", "category"))
            and not row.get("requires_ffl") and not row.get("min_age")
            and row.get("regulated_class") in (None, "", "none") and row.get("item_class") in (None, "", "none"))


async def checked_items(conn, owner, items):
    by_sku = {row["sku"]: row for row in items}
    if not by_sku:
        raise ValueError("No vetted products")
    # Check local identity as well as incoming rows. A duplicate barcode on an
    # unrelated SKU makes this snapshot ambiguous even if the incoming SKU fits.
    rows = await conn.fetch("""SELECT * FROM agent_rig.products WHERE tenant_id=$1 AND
        (sku=ANY($2::text[]) OR (length(gtin) IN (8,12,13,14) AND lpad(gtin,14,'0')=ANY($3::text[])))
        FOR UPDATE""", owner, list(by_sku), [row["gtin"] for row in items])
    if len(rows) != len(by_sku) or any(
            row["sku"] not in by_sku or not identity_matches(row, by_sku[row["sku"]]) for row in rows):
        raise ValueError("Vetted product identity changed")
    return by_sku


async def reject_unbound_items(store, tenant, rows):
    if getattr(store, "pool", None) and rows:
        async with store.pool.acquire() as conn:
            found = await conn.fetchval("""SELECT EXISTS(SELECT FROM agent_rig.observation_items
                WHERE tenant_id=$1 AND (sku=ANY($2::text[]) OR gtin=ANY($3::text[])))""", UUID(str(tenant)),
                [row["sku"] for row in rows], [str(row["gtin"]).zfill(14) for row in rows if row.get("gtin")])
        if found:
            raise ValueError("Use a vetted observation connection")


async def refresh_observations(retailer, store, tenant, data, rows, settings, connected_refresh):
    if not getattr(store, "pool", None) or not data.get("feed_id"):
        return None
    owner = UUID(str(tenant))
    key = (owner, data["provider"], data["site"], data["feed_id"])
    async with store.pool.acquire() as conn:
        binding = await conn.fetchrow("""SELECT full_feed FROM agent_rig.observation_feeds
            WHERE tenant_id=$1 AND provider=$2 AND site=$3 AND feed_id=$4 FOR SHARE""", *key)
        if not binding:
            return None
        if not connected_refresh:
            raise ValueError("Use the registered feed refresh")
        items = await conn.fetch("""SELECT i.* FROM agent_rig.observation_feed_items m
            JOIN agent_rig.observation_items i USING (tenant_id,sku)
            WHERE m.tenant_id=$1 AND provider=$2 AND site=$3 AND feed_id=$4 FOR SHARE""", *key)
        vetted = await checked_items(conn, owner, items)
        # Existing offers must all be accounted for before accepting a complete
        # snapshot. Enrollment never silently discards a legacy supplier row.
        unbound = await conn.fetchval("""SELECT EXISTS(SELECT FROM agent_rig.supplier_cost_offers
            WHERE tenant_id=$1 AND provider=$2 AND site=$3 AND feed_id=$4 AND NOT sku=ANY($5::text[]))""",
            *key, list(vetted))
        if unbound:
            raise ValueError("Existing supplier offers need operator review")
        if not rows:
            raise ValueError("Empty observation snapshot quarantined")
        seen = set()
        for row in rows:
            sku = row["sku"]
            if sku not in vetted or sku in seen or not identity_matches(row, vetted[sku]):
                raise ValueError("Unexpected observation feed row")
            seen.add(sku)
        for row in rows:
            await store.save_supplier_offer(tenant, {
                "sku": row["sku"], "provider": data["provider"], "site": data["site"], "feed_id": data["feed_id"],
                "cost": row["price"], "currency": row["currency"], "country": data.get("country", "US").upper(),
                "price_basis": data.get("price_basis", "cost")})
            await conn.execute("""UPDATE agent_rig.observation_feed_items SET withdrawn=false,available=$6
                WHERE tenant_id=$1 AND provider=$2 AND site=$3 AND feed_id=$4 AND sku=$5""", *key, row["sku"], row["active"])
        if binding["full_feed"]:
            await conn.execute("""UPDATE agent_rig.observation_feed_items SET withdrawn=true
                WHERE tenant_id=$1 AND provider=$2 AND site=$3 AND feed_id=$4 AND NOT sku=ANY($5::text[])
                AND NOT withdrawn""", *key, list(seen))
        await apply_prices(retailer, store, conn, tenant, vetted, settings)
        return len(rows)


async def apply_prices(retailer, store, conn, tenant, vetted, settings):
    owner = UUID(str(tenant))
    memberships = await conn.fetch("""SELECT * FROM agent_rig.observation_feed_items
        WHERE tenant_id=$1 AND sku=ANY($2::text[]) FOR SHARE""", owner, list(vetted))
    status = {(m["sku"], m["provider"], m["site"], m["feed_id"]): m for m in memberships}
    deleted = await store.deleted_skus(tenant)
    for sku in vetted:
        if sku in deleted:
            continue
        offers = await store.supplier_offers(tenant, sku)
        if not offers:
            continue
        ranked = []
        for offer in offers:
            key = (sku, offer["provider"], offer["site"], offer["feed_id"])
            if key not in status:
                raise ValueError("Existing supplier offers need operator review")
            if status[key]["available"] and not status[key]["withdrawn"]:
                amount = await retailer.amount(store, tenant, offer, settings)
                ranked.append((Decimal(str(amount)), key, offer))
        if ranked:
            amount, _, winner = min(ranked, key=lambda entry: entry[:2])
            await store.save_cost(tenant, winner)
            await store.update_price(tenant, sku, {"price": amount, "currency": (settings or {}).get("shop_currency", "ZAR"),
                                                   "active": True})
        else:
            # Keep the last private cost for history, outside current-cost reads.
            await conn.execute("""UPDATE agent_rig.supplier_costs
                SET feed_metadata=feed_metadata || '{"observation_unavailable":true}'::jsonb
                WHERE tenant_id=$1 AND sku=$2""", owner, sku)
            await store.update_price(tenant, sku, {"active": False})


async def reprice_observations(retailer, store, tenant, settings):
    if not getattr(store, "pool", None):
        return set()
    owner = UUID(str(tenant))
    async with store.pool.acquire() as conn:
        items = await conn.fetch("""SELECT * FROM agent_rig.observation_items i WHERE tenant_id=$1
            AND EXISTS(SELECT FROM agent_rig.observation_feed_items m WHERE m.tenant_id=i.tenant_id AND m.sku=i.sku)
            FOR SHARE""", owner)
        if not items:
            return set()
        vetted = await checked_items(conn, owner, items)
        await apply_prices(retailer, store, conn, tenant, vetted, settings)
        return set(vetted)
