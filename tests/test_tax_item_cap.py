"""Florida's county surtax taxes only the first $5,000 of each single item (s. 212.054(2)(b), F.S.)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import tax_ledger
import tax_refresh
from pydantic import BaseModel

URL = "https://floridarevenue.com/Forms_library/current/dr15dss_26.pdf"


class Place(BaseModel):
    country: str = "US"
    state: str = "FL"
    county: str | None = "Miami-Dade"
    city: str | None = "Miami"
    postal_code: str | None = None


def rule(ident, rate, cap=None, county=None):
    return {"id": ident, "country": "US", "state": "FL", "county": county, "city": None, "class_code": None,
            "target": "product", "tax_type": "sales", "basis": "net", "rate": Decimal(rate), "fixed_amount": None,
            "payer": "buyer", "form_code": "FL-SUT", "form_line": "local:county:" + county if county else "state",
            "source_url": URL, "roles": None, "item_cap": None if cap is None else Decimal(cap)}


class Conn:
    async def fetch(self, sql, *args):
        if "tax_rules" in sql:
            return [rule("fl-state", "0.06"), rule("fl-fl-county-miami-dade", "0.01", "5000", "Miami-Dade")]
        return []


def line(line_id, quantity, net):
    return SimpleNamespace(line_id=line_id, catalogue_id=line_id, regulated_class=None, quantity=Decimal(quantity),
                           net_amount=Decimal(net), tax_charged=Decimal(0))


def report(kind="sale", lines=()):
    return SimpleNamespace(kind=kind, ship_to=Place(), currency="USD", paid_at=datetime(2026, 12, 7, tzinfo=UTC),
                           lines=list(lines), fees=[],
                           shipping=SimpleNamespace(net_amount=Decimal(0), tax_charged=Decimal(0)))


def amounts(result, key):
    return {t["rule_id"]: (t["amount"], t["taxable_base"]) for t in result["lines"][key]["taxes"]}


def test_surtax_stops_at_5000_per_item_and_refunds_in_proportion():
    sale = asyncio.run(tax_ledger.sale(Conn(), None, report(lines=[line("rifle", 2, "14000.00"),
                                                                    line("case", 1, "200.00")]), "store"))
    # Two items at $7,000: surtax on 2 x $5,000 only; the state rate takes the whole price.
    assert amounts(sale, "product:rifle") == {"fl-state": ("840.00", "14000.00"),
                                              "fl-fl-county-miami-dade": ("100.00", "10000")}
    assert amounts(sale, "product:case")["fl-fl-county-miami-dade"] == ("2.00", "200.00")
    refund = tax_ledger.reverse(report("refund", [line("rifle", 1, "7000.00")]), sale, [])
    assert amounts(refund, "product:rifle")["fl-fl-county-miami-dade"] == ("-50.00", "-5000.00")


def test_only_florida_rules_carry_a_cap():
    assert tax_refresh.FL_SURTAX_CAP == Decimal("5000")
    plain = tax_refresh.Rule("TX", "state", None, None, Decimal("0.0625"), datetime(2026, 1, 1).date(), None,
                             "state", URL)
    assert plain.item_cap is None
