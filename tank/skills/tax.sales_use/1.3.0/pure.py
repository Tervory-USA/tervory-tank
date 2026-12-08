"""tax.sales_use: estimate US sales and use tax from cited rates, and say where a seller must register.

Pure logic. Rates and thresholds arrive in the payload (run.py loads them from Tank's reference
tables when they are absent). Nothing here charges, files or pays anything: the result is an
estimate and a report for the client and their accountant to confirm.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal(0)
NO_STATE_TAX = {"AK", "DE", "MT", "NH", "OR"}


def money(value) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("amount is not a number") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError("amount must be zero or more")
    return amount


def cents(value: Decimal) -> str:
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


def on(day: date, rule: dict) -> bool:
    start = date.fromisoformat(str(rule["start_date"]))
    end = rule.get("end_date")
    return start <= day and (end is None or day <= date.fromisoformat(str(end)))


# Rate files name counties and cities plainly ("Hill", "Little Rock"); Census adds the type in
# lower case ("Little Rock city"). Compare the way Tank's rate loader (tax_refresh.py) stores them.
COUNTY_WORDS = re.compile(r"\s+(county|parish|borough|census area|municipality|city and borough|co\.?)$", re.I)
PLACE_WORDS = re.compile(r"\s+(city|town|village|borough|CDP|municipality|township)$")


def plain(value, words):
    if not value:
        return value
    return words.sub("", " ".join(str(value).split())) or None


def local(rule: dict) -> bool:
    """A county, city or district rate, or a local rate that applies statewide (Alabama's SSUT)."""
    return bool(rule.get("county") or rule.get("city") or str(rule.get("form_line") or "").startswith("local:"))


def matches(rule: dict, place: dict) -> bool:
    for field in ("state", "county", "city"):
        wanted = rule.get(field)
        if wanted and str(wanted).lower() != str(place.get(field) or "").lower():
            return False
    return True


def estimate(payload: dict) -> dict:
    place = {k: (payload.get("ship_to") or {}).get(k) for k in ("country", "state", "county", "city", "zip")}
    state = str(place.get("state") or "").upper()
    place["state"] = state
    place["county"] = plain(place.get("county"), COUNTY_WORDS)
    place["city"] = plain(place.get("city"), PLACE_WORDS)
    if (place.get("country") or "US").upper() != "US":
        # Founder, 6 Dec 2026: international sales carry no tax from the seller; the buyer
        # pays the destination's import duties and VAT.
        return {"destination": place, "lines": [], "estimate": "0.00", "rate": "0",
                "store_handles_tax": bool(payload.get("store_checkout_charges_tax")),
                "adds_to_order_total": False, "issues": ["international_buyer_pays_import_duties_and_vat"],
                "notice": "No US sales tax on international orders. The buyer pays import duties and VAT."}
    if len(state) != 2:
        raise ValueError("ship_to.state must be a two-letter code")
    day = date.fromisoformat(str(payload.get("sale_date")))
    store_charges = bool(payload.get("store_checkout_charges_tax"))
    issues = set()
    if (payload.get("currency") or "USD").upper() != "USD":
        raise ValueError("only USD amounts are estimated")
    rules = [r for r in payload.get("rules") or []
             if r.get("country", "US") == "US" and r.get("tax_type") in ("sales", "use")
             and not r.get("class_code") and matches(r, place) and on(day, r)
             and str(r.get("source_url", "")).startswith("https://")]
    if state in NO_STATE_TAX:
        issues.add("no_statewide_sales_tax")
    elif not any(r.get("state") and not local(r) for r in rules):
        issues.add("state_rate_unverified")
    if not any(local(r) for r in rules):
        issues.add("local_rates_not_included")
        if not (place.get("county") and place.get("city")) and any(
                (r.get("county") or r.get("city")) and str(r.get("state", "")).upper() == state
                for r in payload.get("rules") or []):
            issues.add("address_incomplete")
    issues.add("shipping_and_exemptions_not_assessed")

    lines, total = [], ZERO
    for line in payload.get("lines") or []:
        net = money(line.get("net_amount", 0))
        quantity = money(line.get("quantity", 1))
        if quantity <= 0:
            raise ValueError("line quantity must be above zero")
        taxes = []
        for rule in rules:
            if rule.get("target", "product") != "product":
                continue
            taxed = net
            if rule.get("item_cap") is not None:
                # Florida's county surtax taxes only the first $5,000 of each single item
                # (s. 212.054(2)(b), F.S.); Tank's loader puts that cap on the rule.
                taxed = min(net, Decimal(str(rule["item_cap"])) * quantity)
            amount = taxed * Decimal(str(rule["rate"]))
            taxes.append({"rule_id": rule["id"], "jurisdiction": [rule.get(f) for f in ("state", "county", "city") if rule.get(f)],
                          "rate": str(rule["rate"]), "taxable": cents(taxed), "amount": cents(amount), "payer": rule.get("payer", "buyer"),
                          "source": rule["source_url"], "checked": str(rule.get("source_date", ""))})
            total += amount
        lines.append({"line_id": str(line.get("line_id", "")), "net": str(net), "taxes": taxes})
    charged = money(payload["tax_charged"]) if payload.get("tax_charged") is not None else None
    result = {
        "destination": place,
        "lines": lines,
        "estimate": cents(total),
        "rate": str(sum((Decimal(str(r["rate"])) for r in rules if r.get("target", "product") == "product"), ZERO)),
        "store_handles_tax": store_charges,
        "adds_to_order_total": False,
        "issues": sorted(issues),
        "notice": "Estimate only. The client or their accountant confirms and files.",
    }
    if charged is not None:
        result["charged"] = cents(charged)
        result["difference"] = cents(charged - total) if charged >= total else "-" + cents(total - charged)
    if not store_charges and total > 0:
        result["issues"] = sorted(issues | {"store_not_charging_tax"})
    return result


def nexus(payload: dict) -> dict:
    """Compare a seller's sales per state with each state's registration threshold."""
    day = date.fromisoformat(str(payload.get("as_of")))
    thresholds = {}
    for row in payload.get("thresholds") or []:
        if on(day, row) and str(row.get("source_url", "")).startswith("https://"):
            thresholds[str(row["state"]).upper()] = row
    registered = {str(s).upper() for s in payload.get("registered") or []}
    states = []
    for state, sales in sorted((payload.get("sales_by_state") or {}).items()):
        state = state.upper()
        amount = money(sales.get("amount", 0))
        count = int(sales.get("transactions", 0))
        if count < 0:
            raise ValueError("transactions must be zero or more")
        row = thresholds.get(state)
        entry = {"state": state, "amount": cents(amount), "transactions": count, "registered": state in registered}
        if state in NO_STATE_TAX:
            entry.update(status="no_statewide_sales_tax")
        elif row is None:
            entry.update(status="threshold_unverified")
        else:
            limit = Decimal(str(row["amount"]))
            over_amount = amount >= limit
            limit_count = row.get("transactions")
            over_count = limit_count is not None and count >= int(limit_count)
            if limit_count is None:
                passed = over_amount
            elif row.get("combine") == "and":
                passed = over_amount and over_count
            else:
                passed = over_amount or over_count
            share = amount / limit
            if limit_count is not None and row.get("combine") != "and":
                share = max(share, Decimal(count) / Decimal(int(limit_count)))
            status = "passed" if passed else ("approaching" if share >= Decimal("0.8") else "below")
            if passed and state not in registered:
                status = "register"
            entry.update(status=status, threshold=str(row["amount"]), threshold_transactions=limit_count,
                         combine=row.get("combine"), counts=row["counts"], period=row["period"],
                         share=str(min(share, Decimal(9)).quantize(Decimal("0.01"))),
                         source=row["source_url"], checked=str(row.get("source_date", "")))
        states.append(entry)
    return {"as_of": day.isoformat(), "states": states,
            "register": [s["state"] for s in states if s["status"] == "register"],
            "notice": "Counts only the sales Tervory was given. The client or their accountant confirms registration."}


def run(payload: dict) -> dict:
    operation = payload.get("operation", "estimate")
    if operation == "estimate":
        return estimate(payload)
    if operation == "nexus":
        return nexus(payload)
    raise ValueError("operation must be estimate or nexus")
