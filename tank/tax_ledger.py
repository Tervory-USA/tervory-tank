"""Immutable order assessments. Reversals allocate against the original rule snapshots."""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException
from tax_routes import lock

CENT = Decimal("0.01")
ZERO = Decimal(0)


def rounded(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def parts(report):
    result = {}
    for line in report.lines:
        key = "product:" + line.line_id
        if key in result:
            raise HTTPException(422, "duplicate line")
        result[key] = (
            line.regulated_class,
            line.net_amount,
            line.quantity,
            line.tax_charged,
        )
    result["shipping:"] = (
        None,
        report.shipping.net_amount,
        Decimal(1),
        report.shipping.tax_charged,
    )
    for fee in report.fees:
        key = "fee:" + fee.name
        _, net, count, charged = result.get(key, (None, ZERO, ZERO, ZERO))
        result[key] = (None, net + fee.net_amount, count + 1, charged + fee.tax_charged)
    return result


def assessment(code, net, quantity, charged, taxes):
    owed = sum((Decimal(item["amount"]) for item in taxes), ZERO)
    return {
        "class": code,
        "net": str(net),
        "quantity": str(quantity),
        "charged": str(charged),
        "owed": str(owed),
        "mismatch": owed != charged,
        "taxes": taxes,
    }


async def sale(conn, tenant, report, store):
    from tax_refresh import county_name, place_name
    # Official rate files name 'Hill', not 'Hill County'; compare the same way.
    place = report.ship_to.model_copy(update={"county": county_name(report.ship_to.county),
                                              "city": place_name(report.ship_to.city)})
    rules = await conn.fetch(
        """SELECT r.*,g.roles FROM tank.tax_rules r LEFT JOIN tank.tax_registrations g
        ON g.tenant_id=$1 AND g.form_code=r.form_code WHERE country=$2
        AND (state IS NULL OR lower(state)=lower($3)) AND (county IS NULL OR lower(county)=lower($4))
        AND (city IS NULL OR lower(city)=lower($5)) AND start_date<=$6 AND (end_date IS NULL OR end_date>=$6)
        AND source_url LIKE 'https://%' ORDER BY r.id""",
        tenant,
        place.country,
        place.state,
        place.county,
        place.city,
        report.paid_at.date(),
    )
    parents = {
        row["code"]: row["parent"]
        for row in await conn.fetch("SELECT code,parent FROM tank.tax_classes")
    }
    catalogue = {"product:" + item.line_id: item.catalogue_id for item in report.lines}
    units = {}
    if any(r["basis"] == "per_round" for r in rules):
        units = {
            r["catalogue_id"]: r["units_per_item"]
            for r in await conn.fetch(
                "SELECT catalogue_id,units_per_item FROM tank.tax_catalogue_units WHERE tenant_id=$1 AND store_id=$2 AND catalogue_id=ANY($3::text[])",
                tenant,
                store,
                list(catalogue.values()),
            )
        }
    lines = {}
    issues = set()
    excluded_forms = set()
    if not any(r["tax_type"] in {"sales", "use"} for r in rules):
        issues.add("jurisdiction_coverage_unverified")
    for key, (code, net, quantity, charged) in parts(report).items():
        if min(net, quantity, charged) < 0:
            raise HTTPException(422, "negative sale amount")
        family = set()
        ancestor = code
        while ancestor and ancestor not in family:
            family.add(ancestor)
            ancestor = parents.get(ancestor)
        if code and code not in parents:
            issues.add("unknown_catalogue_class")
        taxes = []
        for rule in rules:
            if rule["target"] != key.partition(":")[0] or (
                rule["class_code"] and rule["class_code"] not in family
            ):
                continue
            if rule["payer"] in {
                "manufacturer",
                "importer",
                "manufacturer_or_importer",
            }:
                roles = set(rule["roles"] or [])
                eligible = (
                    {"manufacturer", "importer"}
                    if rule["payer"] == "manufacturer_or_importer"
                    else {rule["payer"]}
                )
                if not roles.intersection(eligible):
                    excluded_forms.add(rule["form_code"])
                    continue
            if report.currency != "USD":
                issues.add("currency_basis_unverified")
                continue
            basis = rule["basis"]
            multiplier = Decimal(1)
            if basis == "per_round":
                multiplier = units.get(catalogue.get(key))
                if multiplier is None:
                    issues.add("catalogue_unit_conversion_required")
                    continue
            taxed = net
            if basis == "net" and rule.get("item_cap") is not None:
                # Only the first item_cap of each single item is taxed (Florida surtax).
                taxed = min(net, Decimal(rule["item_cap"]) * quantity)
            amount = (
                taxed * rule["rate"]
                if basis == "net"
                else quantity * multiplier * rule["fixed_amount"]
            )
            taxes.append(
                {
                    "rule_id": rule["id"],
                    "form": rule["form_code"],
                    "line": rule["form_line"],
                    "type": rule["tax_type"],
                    "basis": basis,
                    "taxable_base": str(
                        taxed if basis == "net" else quantity * multiplier
                    ),
                    "rate_or_amount": str(
                        rule["rate"] if basis == "net" else rule["fixed_amount"]
                    ),
                    "units_per_item": str(multiplier),
                    "amount": str(rounded(amount)),
                    "jurisdiction": [
                        rule[field] for field in ("country", "state", "county", "city")
                    ],
                    "payer": rule["payer"],
                    "source": rule["source_url"],
                }
            )
        lines[key] = assessment(code, net, quantity, charged, taxes)
    return {
        "destination": place.model_dump(),
        "lines": lines,
        "issues": sorted(issues),
        "scope": "cited_rates_before_return_exemptions_and_adjustments",
        "local_sales_coverage": "additional_local_rates_unverified",
        "role_exclusions": sorted(excluded_forms),
    }


def reverse(report, original, previous):
    remaining = {}
    prior = defaultdict(lambda: defaultdict(Decimal))
    reversed_tax = defaultdict(Decimal)
    for event in previous:
        for key, line in event["lines"].items():
            for field in ("net", "quantity", "charged"):
                prior[key][field] -= Decimal(line[field])
            for item in line["taxes"]:
                reversed_tax[key, item["rule_id"]] -= Decimal(item["amount"])
    for key, line in original["lines"].items():
        remaining[key] = [
            Decimal(line[field]) - prior[key][field]
            for field in ("net", "quantity", "charged")
        ]
    if report.kind == "cancel":
        requested = remaining
    else:
        requested = {
            key: [abs(net), abs(count), abs(charged)]
            for key, (_, net, count, charged) in parts(report).items()
        }
        # Shipping and fee components have no quantity on a refund. Allocate
        # their unit-based tax when the final portion of that component is returned.
        for key, item in requested.items():
            if not key.startswith("product:") and key in remaining:
                item[1] = (
                    remaining[key][1]
                    if item[0] == remaining[key][0] and item[0]
                    else ZERO
                )
    result = {}
    for key, (net, count, charged) in requested.items():
        if key not in remaining or any(
            part > left
            for part, left in zip((net, count, charged), remaining[key], strict=True)
        ):
            raise HTTPException(409, "reversal exceeds sale")
        line = original["lines"][key]
        taxes = []
        for rule in line["taxes"]:
            field, part = (
                ("net", net) if rule["basis"] == "net" else ("quantity", count)
            )
            base = Decimal(line[field])
            total = Decimal(rule["amount"])
            allocated = (
                rounded(total * (prior[key][field] + part) / base) if base else ZERO
            )
            amount = allocated - reversed_tax[key, rule["rule_id"]]
            taxes.append(
                {
                    **rule,
                    "amount": str(-amount),
                    "taxable_base": str(
                        -(rounded(Decimal(rule["taxable_base"]) * part / base) if base else part)
                        if field == "net"
                        else -part * Decimal(rule["units_per_item"])
                    ),
                }
            )
        result[key] = assessment(line["class"], -net, -count, -charged, taxes)
    return {
        "destination": original["destination"],
        "lines": result,
        "issues": original["issues"],
        "scope": original["scope"],
        "local_sales_coverage": original["local_sales_coverage"],
        "role_exclusions": original["role_exclusions"],
    }


async def record(conn, tenant, store, report, digest):
    # Reporting events may run concurrently. A return review takes the exclusive
    # counterpart so its final comparison and confirmation share a ledger cutoff.
    await conn.execute(
        "SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))",
        json.dumps(["tax-cutoff", str(tenant)]),
    )
    await lock(conn, ["tax-event", tenant, report.idempotency_key])
    existing = await conn.fetchrow(
        """SELECT store_id,digest,assessment FROM tank.tax_order_reports
        WHERE tenant_id=$1 AND idempotency_key=$2""",
        tenant,
        report.idempotency_key,
    )
    if existing:
        if (existing["store_id"], existing["digest"]) != (store, digest):
            raise HTTPException(409, "idempotency key conflict")
        return json.loads(existing["assessment"])
    identity = [tenant, store, report.store_platform, report.order_id]
    await lock(conn, ["tax-order", *identity])
    history = await conn.fetch(
        """SELECT kind,currency,paid_at,assessment FROM tank.tax_order_reports
        WHERE tenant_id=$1 AND store_id=$2 AND platform=$3 AND order_id=$4""",
        *identity,
    )
    if report.kind == "sale":
        if history:
            raise HTTPException(409, "sale already recorded")
        result = await sale(conn, tenant, report, store)
    else:
        original = next((r for r in history if r["kind"] == "sale"), None)
        if (
            original is None
            or original["currency"] != report.currency
            or report.paid_at < original["paid_at"]
            or any(r["kind"] == "cancel" for r in history)
        ):
            raise HTTPException(409, "original sale unavailable")
        result = reverse(
            report,
            json.loads(original["assessment"]),
            [json.loads(r["assessment"]) for r in history if r["kind"] != "sale"],
        )
    await conn.execute(
        """INSERT INTO tank.tax_order_reports
        (tenant_id,store_id,platform,order_id,kind,paid_at,currency,idempotency_key,digest,report,assessment)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
        *identity,
        report.kind,
        report.paid_at,
        report.currency,
        report.idempotency_key,
        digest,
        report.model_dump_json(),
        json.dumps(result),
    )
    return result
