"""Live exchange rates for supplier costs: the European Central Bank's daily euro reference rates.

Supplier feeds (connected with each supplier's API key through Tank ACCESS) give Rig the cost price,
its currency and the supplier's country, which picks the region rule (US, CA or EU for Custom
Nation). The rate that turns that cost into the shop currency comes from here, refreshed four times
a day, unless the founder fixes a rate by hand for that store (fx_source "fixed").
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from defusedxml import ElementTree as ET

ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
SOURCE = "European Central Bank euro reference rate"
STALE_DAYS = 7  # weekends and TARGET holidays publish nothing; a week means the source is broken


def parse(body: bytes) -> tuple[str, dict[str, Decimal]]:
    """Returns the reference date and units of each currency per euro."""
    if len(body) > 200_000:
        raise ValueError("Rate source too large")
    root = ET.fromstring(body)
    day, rates = "", {"EUR": Decimal(1)}
    for node in root.iter():
        if node.tag.endswith("Cube") and node.get("time"):
            day = node.get("time")
        if node.tag.endswith("Cube") and node.get("currency") and node.get("rate"):
            try:
                value = Decimal(node.get("rate"))
            except InvalidOperation:
                continue
            if value.is_finite() and value > 0 and len(node.get("currency")) == 3:
                rates[node.get("currency").upper()] = value
    date.fromisoformat(day)
    if len(rates) < 10:
        raise ValueError("Rate source incomplete")
    return day, rates


def cross(rates: dict[str, Decimal], source: str, target: str) -> Decimal:
    """Units of target per one unit of source."""
    if source == target:
        return Decimal(1)
    return (rates[target] / rates[source]).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def stale(day: str, now: datetime | None = None) -> bool:
    today = (now or datetime.now(UTC)).date()
    return (today - date.fromisoformat(day)).days > STALE_DAYS


async def apply(retailer: Any, tenant: str, day: str, rates: dict[str, Decimal]) -> dict[str, Any]:
    """Saves today's rate for each supplier currency the store uses, then reprices its catalogue."""
    if stale(day):
        return {"updated": False, "reason": "stale", "date": day}
    async with retailer.store.atomic(tenant) as store:
        settings = dict(await store.rule(tenant) or {})
        if not settings:
            return {"updated": False, "reason": "no price rule"}
        if settings.get("fx_source", "live") != "live":
            return {"updated": False, "reason": "fixed rate"}
        target = settings.get("shop_currency", "ZAR")
        if target not in rates:
            return {"updated": False, "reason": "shop currency not published", "currency": target}
        used = sorted({str(row["currency"]).upper() for row in await store.costs(tenant)} - {target})
        saved, missing = {}, []
        for code in used:
            if code not in rates:
                missing.append(code)  # keeps any earlier rate; the panel shows the gap
                continue
            value = cross(rates, code, target)
            await store.save_rate(tenant, code, value, target)
            saved[code] = str(value)
        settings["fx_source"] = "live"
        settings["fx_live"] = {"source": SOURCE, "date": day, "target": target, "rates": saved, "missing": missing}
        await store.save_rule(tenant, settings)
        await retailer.reprice(store, tenant)
    return {"updated": True, "date": day, "rates": saved, "missing": missing}
