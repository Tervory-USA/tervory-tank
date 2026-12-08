"""Versioned return preparation against the client's filing periods and sourced form layout."""

from __future__ import annotations

import json
import re
from calendar import monthrange
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Literal

import access
from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StrictBool, model_validator
from tax_ledger import ZERO, rounded
from tax_order_report import Amount
from tax_provider import ProviderAccount
from tax_routes import WorkspaceActor, lock, transaction

router = APIRouter(prefix="/v1/access/tax")
FORMS = json.loads((Path(__file__).with_name("tax_data") / "forms.json").read_text())


# Every state's sales and use tax return (form code XX-SUT) gets the same worksheet: the figures a
# filer keys into the state's own return, with tax broken down by state, county, city and district
# as the state's rate files name them. The client or their accountant confirms and files.
SALES_TAX_FORM = re.compile(r"[A-Z]{2}-SUT")
STATE_WORKSHEET = {
    "kind": "state_sales_tax_worksheet",
    "lines": [
        ["1", "taxable_sales", "add", ["sales"]],
        ["2", "tax_on_taxable_sales", "add", ["ledger_tax"]],
        ["3", "penalty", "input", []],
        ["4", "interest", "input", []],
        ["5", "total_before_discount", "add", ["tax_on_taxable_sales", "penalty", "interest"]],
        ["6", "vendor_discount", "input", []],
        ["7", "amount_due", "subtract", ["total_before_discount", "vendor_discount"]],
    ],
    "inputs": ["penalty", "interest", "vendor_discount"],
    "balance": ["amount_due"],
}


def layout_for(form: str) -> dict | None:
    if form in FORMS:
        return FORMS[form]
    return STATE_WORKSHEET if SALES_TAX_FORM.fullmatch(form) else None


HOLIDAYS = json.loads(
    (Path(__file__).with_name("tax_data") / "holidays.json").read_text()
)


def due_date(rule, period):
    if period.due is not None:
        return period.due
    first = (period.end.replace(day=1) + timedelta(days=32)).replace(day=1)
    closed = HOLIDAYS.get(rule["state"], {}).get("years", {}).get(str(first.year))
    if closed is None or rule["frequency"] == "assigned":
        raise HTTPException(422, "authority-assigned due date required")
    if period.end.day != monthrange(period.end.year, period.end.month)[1]:
        raise HTTPException(422, "authority-assigned due date required")
    due = first.replace(day=rule["due_day"] or monthrange(first.year, first.month)[1])
    while due.weekday() >= 5 or due.isoformat() in closed:
        due += timedelta(days=1)
    return due


class FilingPeriod(access.Body):
    provider: ProviderAccount | None = None
    start: date
    end: date
    due: date | None = None
    remind_on: date
    roles: set[Literal["retailer", "manufacturer", "importer"]]

    @model_validator(mode="after")
    def dates(self):
        if self.start > self.end or (
            self.due and max(self.end, self.remind_on) >= self.due
        ):
            raise ValueError("invalid filing period")
        return self


class Prepare(access.Body):
    supplements: dict[str, Amount] = Field(default_factory=dict)


class PackConfirmation(access.Body):
    confirm: StrictBool
    version: int
    amount: Amount
    due: date


def admin(actor):
    if not actor.tenant_admin:
        raise HTTPException(403, "tenant admin required")


@router.put("/periods/{form}")
async def put_period(form: str, body: FilingPeriod, actor: WorkspaceActor):
    admin(actor)
    async with transaction(actor.tenant_id) as conn:
        await lock(conn, ["tax-period", actor.tenant_id, form])
        rule = await conn.fetchrow(
            "SELECT state, frequency, due_day FROM tank.tax_rules WHERE form_code=$1 ORDER BY id LIMIT 1",
            form,
        )
        if rule is None:
            raise HTTPException(422, "unknown tax form")
        deadline = due_date(rule, body)
        if body.remind_on >= deadline:
            raise HTTPException(422, "reminder must precede filing")
        overlap = await conn.fetchval(
            """SELECT true FROM tank.tax_periods WHERE tenant_id=$1 AND form_code=$2
            AND period_start<>$3 AND period_start<=$4 AND period_end>=$3""",
            actor.tenant_id,
            form,
            body.start,
            body.end,
        )
        if overlap:
            raise HTTPException(409, "overlapping periods")
        await conn.execute(
            """INSERT INTO tank.tax_registrations(tenant_id,form_code,roles) VALUES($1,$2,$3)
            ON CONFLICT(tenant_id,form_code) DO UPDATE SET roles=excluded.roles""",
            actor.tenant_id,
            form,
            sorted(body.roles),
        )
        await conn.execute(
            """INSERT INTO tank.tax_periods(tenant_id,form_code,period_start,period_end,due_date,remind_on,provider) VALUES($1,$2,$3,$4,$5,$6,$7)
            ON CONFLICT(tenant_id,form_code,period_start) DO UPDATE SET
            period_end=excluded.period_end,due_date=excluded.due_date,remind_on=excluded.remind_on,provider=excluded.provider""",
            actor.tenant_id,
            form,
            body.start,
            body.end,
            deadline,
            body.remind_on,
            body.provider.model_dump_json() if body.provider else None,
        )
    return {"form": form, "period_start": body.start, "due": deadline}


@router.get("/calendar")
async def calendar(actor: WorkspaceActor):
    async with transaction(actor.tenant_id) as conn:
        rows = await conn.fetch(
            """SELECT form_code,period_start,period_end,due_date,remind_on,
            CURRENT_DATE >= remind_on AS reminder_due FROM tank.tax_periods
            WHERE tenant_id=$1 AND due_date>=CURRENT_DATE ORDER BY due_date,form_code""",
            actor.tenant_id,
        )
    return [dict(r) for r in rows]


@router.get("/calendar.ics")
async def calendar_file(actor: WorkspaceActor):
    rows = await calendar(actor)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Tervory//Tax Returns//EN"]
    for row in rows:
        form = (
            row["form_code"]
            .replace("\\", "\\\\")
            .replace(",", "\\,")
            .replace(";", "\\;")
            .replace("\n", "\\n")
            .replace("\r", "")
        )
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{actor.tenant_id}-{form}-{row['period_start']}@tervory",
                "DTSTAMP:" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
                "DTSTART;VALUE=DATE:" + row["due_date"].strftime("%Y%m%d"),
                "SUMMARY:" + form,
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                "DESCRIPTION:" + form,
                "TRIGGER:-P" + str((row["due_date"] - row["remind_on"]).days) + "D",
                "END:VALARM",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return Response(
        "\r\n".join(lines) + "\r\n",
        media_type="text/calendar",
        headers={"Cache-Control": "private, no-store"},
    )


def layout_values(layout, values):
    values.update({k: Decimal(v) for k, v in layout.get("constants", {}).items()})
    lines = []
    for location, name, operation, args in layout["lines"]:
        if operation == "add":
            values[name] = sum((values[k] for k in args), ZERO)
        elif operation == "subtract":
            values[name] = values[args[0]] - sum(values[k] for k in args[1:])
        elif operation == "multiply":
            values[name] = values[args[0]] * values[args[1]]
            if not layout.get("whole_dollars"):
                values[name] = rounded(values[name])
        elif operation == "below":
            base, threshold, deduction = args
            values[name] = (
                max(ZERO, values[base] - values[deduction])
                if values[base] < Decimal(threshold)
                else ZERO
            )
        elif operation == "rate":
            values[name] = values["rate"]
        elif operation != "input":
            raise ValueError("unknown form operation")
        if values[name] < 0:
            raise HTTPException(422, "form amounts require reconciliation")
        if layout.get("whole_dollars"):
            values[name] = values[name].quantize(Decimal(1), rounding=ROUND_HALF_UP)
        lines.append({"line": location, "field": name, "value": str(values[name])})
    if "presentation" in layout:
        positions = {label: idx for idx, label in enumerate(layout["presentation"])}
        lines.sort(key=lambda item: positions[item["line"]])
    return lines, str(sum(values[k] for k in layout["balance"]))


async def figures(conn, tenant, form, period, supplements):
    rules = await conn.fetch(
        """SELECT rate,portal,country,state,county,city,form_line,source_url FROM tank.tax_rules WHERE form_code=$1 AND start_date<=$2
        AND (end_date IS NULL OR end_date>=$3) ORDER BY id""",
        form,
        period["period_end"],
        period["period_start"],
    )
    if not rules:
        raise HTTPException(422, "no rules for period")
    layout = layout_for(form)
    totals = defaultdict(Decimal)
    category_sales = defaultdict(Decimal)
    sales = ZERO
    returns = ZERO
    issues = set()
    rows = await conn.fetch(
        """SELECT kind,currency,assessment FROM tank.tax_order_reports WHERE tenant_id=$1
        AND (paid_at AT TIME ZONE 'UTC')::date BETWEEN $2 AND $3""",
        tenant,
        period["period_start"],
        period["period_end"],
    )
    for row in rows:
        assessment = json.loads(row["assessment"])
        destination = assessment["destination"]
        if form in assessment["role_exclusions"]:
            issues.add("taxpayer_role_at_sale_requires_reconciliation")
        if layout and any(
            line["class"] in layout.get("requires_more_specific_class", ())
            for line in assessment["lines"].values()
        ):
            issues.add("more_specific_catalogue_class_required")
        jurisdiction_fields = ("country", "state", "county", "city")
        candidates = [
            rule
            for rule in rules
            if all(
                not rule[field]
                or not destination[field]
                or rule[field].casefold() == destination[field].casefold()
                for field in jurisdiction_fields
            )
        ]
        if candidates:
            for field in jurisdiction_fields:
                if not destination[field] and any(rule[field] for rule in candidates):
                    issues.add(f"destination_{field}_required")
            issues.update(
                i
                for i in assessment["issues"]
                if i != "jurisdiction_coverage_unverified"
            )
            if row["currency"] != "USD":
                issues.add("currency_basis_unverified")
        for line in assessment["lines"].values():
            entries = [item for item in line["taxes"] if item["form"] == form]
            if not entries:
                continue
            issues.update(assessment["issues"])
            for item in entries:
                totals[item["line"]] += Decimal(item["amount"])
            if row["kind"] == "sale":
                for category in {entry["line"] for entry in entries}:
                    # A capped rule (Florida surtax) taxes less than the line's net; report what it taxed.
                    taxed = [Decimal(e["taxable_base"]) for e in entries
                             if e["line"] == category and e.get("basis") == "net" and "taxable_base" in e]
                    category_sales[category] += min(taxed) if taxed else Decimal(line["net"])
                sales += Decimal(line["net"])
            else:
                returns -= Decimal(line["net"])
    if layout and any(
        supplements.get(k) for k in layout.get("schedule_details_required", [])
    ):
        issues.add("adjustment_schedule_required")
    if layout and layout.get("prior_period_adjustments") and returns:
        issues.add("adjustment_schedule_required")
    if (
        layout
        and layout.get("frequency") == "monthly"
        and (
            period["period_start"] != period["period_end"].replace(day=1)
            or period["period_end"].day
            != monthrange(period["period_end"].year, period["period_end"].month)[1]
        )
    ):
        issues.add("official_form_layout_required")
    if not layout:
        issues.add("official_form_layout_required")
    missing = sorted(set(layout["inputs"]) - supplements.keys()) if layout else []
    if supplements.keys() - set(layout["inputs"] if layout else ()):
        raise HTTPException(422, "unknown form input")
    result = {
        "period_start": str(period["period_start"]),
        "period_end": str(period["period_end"]),
        "due_date": str(period["due_date"]),
        "currency": "USD",
        "form": form,
        "portal": rules[0]["portal"],
        "ledger_total_by_line": {k: str(v) for k, v in sorted(totals.items())},
        "missing_inputs": missing,
        "issues": sorted(issues),
        "lines": [],
        "amount": None,
        "inputs": {k: str(v) for k, v in supplements.items()},
        "delivery": "client_portal",
        "provider": json.loads(period["provider"]) if period["provider"] else None,
    }
    if layout and layout.get("kind") == "state_sales_tax_worksheet":
        names = {}
        for rule in rules:
            names.setdefault(rule["form_line"], {
                "jurisdiction": [rule[f] for f in ("state", "county", "city") if rule[f]],
                "rate": str(rule["rate"]), "source": rule["source_url"]})
        result["instructions"] = next((r["source_url"] for r in rules if r["form_line"] == "state"), rules[0]["source_url"])
        result["schedule"] = [{"line": line, **names.get(line, {"jurisdiction": [], "rate": None, "source": None}),
                               "taxable_sales": str(category_sales[line]), "tax": str(amount)}
                              for line, amount in sorted(totals.items())]
        result["notice"] = ("Worksheet for the state's own return. Tervory does not file or pay; "
                            "the client or their accountant confirms the figures and files.")
    elif layout:
        result["instructions"] = layout["source"]
    if layout and not missing and not issues:
        rates = {r["rate"] for r in rules}
        if None in rates or (
            len(rates) != 1
            and any("rate" in line[3] or line[2] == "rate" for line in layout["lines"])
        ):
            raise HTTPException(409, "mixed form rates require reconciliation")
        values = {
            "sales": sales,
            "returns": returns,
            "net_sales": sales - returns,
            "rate": next(iter(rates)) if len(rates) == 1 else None,
            **{"rate:" + r["form_line"]: r["rate"] for r in rules},
            **{
                "sales:" + r["form_line"]: category_sales[r["form_line"]] for r in rules
            },
            "ledger_tax": sum(totals.values(), ZERO),
            **supplements,
        }
        result["lines"], result["amount"] = layout_values(layout, values)
    return result


async def read_period(conn, tenant, form, start):
    period = await conn.fetchrow(
        """SELECT * FROM tank.tax_periods WHERE tenant_id=$1 AND form_code=$2
        AND period_start=$3 FOR SHARE""",
        tenant,
        form,
        start,
    )
    if period is None:
        raise HTTPException(404, "filing period unavailable")
    return period


@router.post("/returns/{form}/{start}")
async def prepare(form: str, start: date, body: Prepare, actor: WorkspaceActor):
    async with transaction(actor.tenant_id) as conn:
        await lock(conn, ["tax-draft", actor.tenant_id, form, start])
        period = await read_period(conn, actor.tenant_id, form, start)
        draft = await figures(conn, actor.tenant_id, form, period, body.supplements)
        version = await conn.fetchval(
            """SELECT COALESCE(MAX(version),0)+1 FROM tank.tax_returns
            WHERE tenant_id=$1 AND form_code=$2 AND period_start=$3 AND currency='USD'""",
            actor.tenant_id,
            form,
            start,
        )
        await conn.execute(
            """INSERT INTO tank.tax_returns
            (tenant_id,form_code,period_start,period_end,currency,version,due_date,draft)
            VALUES($1,$2,$3,$4,'USD',$5,$6,$7)""",
            actor.tenant_id,
            form,
            start,
            period["period_end"],
            version,
            period["due_date"],
            json.dumps(draft),
        )
        return {**draft, "version": version}


@router.get("/returns/{form}/{start}/{version}")
async def get_draft(form: str, start: date, version: int, actor: WorkspaceActor):
    async with transaction(actor.tenant_id) as conn:
        draft = await conn.fetchval(
            """SELECT draft FROM tank.tax_returns WHERE tenant_id=$1
            AND form_code=$2 AND period_start=$3 AND version=$4 AND currency='USD'""",
            actor.tenant_id,
            form,
            start,
            version,
        )
    if draft is None:
        raise HTTPException(404, "return unavailable")
    return {**json.loads(draft), "version": version}


@router.post("/returns/{form}/{start}/confirm")
async def confirm_pack(
    form: str, start: date, body: PackConfirmation, actor: WorkspaceActor
):
    admin(actor)
    if not body.confirm:
        raise HTTPException(403, "admin confirmation required")
    async with transaction(actor.tenant_id) as conn:
        await lock(conn, ["tax-cutoff", actor.tenant_id])
        await lock(conn, ["tax-draft", actor.tenant_id, form, start])
        period = await read_period(conn, actor.tenant_id, form, start)
        latest = await conn.fetchrow(
            """SELECT draft,version FROM tank.tax_returns WHERE tenant_id=$1 AND form_code=$2
            AND period_start=$3 AND currency='USD' ORDER BY version DESC LIMIT 1""",
            actor.tenant_id,
            form,
            start,
        )
        if latest is None or latest["version"] != body.version:
            raise HTTPException(409, "current return version required")
        draft = json.loads(latest["draft"])
        if (
            draft["amount"] is None
            or body.amount != Decimal(draft["amount"])
            or body.due != period["due_date"]
        ):
            raise HTTPException(409, "return details require reconciliation")
        if draft != await figures(
            conn,
            actor.tenant_id,
            form,
            period,
            {k: Decimal(v) for k, v in draft["inputs"].items()},
        ):
            raise HTTPException(409, "return changed")
        await conn.execute(
            """INSERT INTO tank.tax_pack_confirmations(tenant_id,form_code,period_start,currency,version,actor)
            VALUES($1,$2,$3,'USD',$4,$5) ON CONFLICT DO NOTHING""",
            actor.tenant_id,
            form,
            start,
            body.version,
            actor.user_id,
        )
        return {"status": "ready_to_file", "version": body.version, "pack": draft}
