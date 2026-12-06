"""tax.sales_use reads Tank's cited reference data and never adds, files or pays."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import skala
from test_command import TENANT

pytest_plugins = ("test_command",)

PACKAGE = Path(__file__).resolve().parents[1] / "tank/skills/tax.sales_use/1.0.0"
SALES_TAX_STATES = {
    "AL", "AZ", "AR", "CA", "CO", "CT", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY",
    "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "NE", "NV", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
}


def package():
    return skala.load_packages(PACKAGE.parents[1])[("tax.sales_use", "1.0.0")]


@pytest.mark.asyncio
async def test_offline_evals_pass():
    run = skala._import_run(package())
    for line in (PACKAGE / "evals/cases.jsonl").read_text().splitlines():
        case = json.loads(line)
        ok, why = skala.score_case(case["expected"], await run(case["input"], None), case.get("tolerance", "exact"))
        assert ok, case["name"] + ": " + why


@pytest.mark.asyncio
async def test_every_sales_tax_state_has_a_cited_rate_and_threshold(command_pool):
    async with command_pool.acquire() as conn:
        rates = await conn.fetch(
            "SELECT state,rate,source_url FROM tank.tax_rules WHERE country='US' AND tax_type='sales'"
            " AND class_code IS NULL AND county IS NULL AND city IS NULL AND start_date<=DATE '2026-12-06'"
            " AND (end_date IS NULL OR end_date>=DATE '2026-12-06')")
        limits = await conn.fetch("SELECT state,source_url FROM tank.tax_nexus_thresholds")
    assert {r["state"] for r in rates} == SALES_TAX_STATES and len(rates) == len(SALES_TAX_STATES)
    assert {r["state"] for r in limits} == SALES_TAX_STATES
    assert all(0 < r["rate"] < 0.1 and r["source_url"].startswith("https://") for r in rates)
    assert all(r["source_url"].startswith("https://") for r in limits)
    names = " ".join(r["source_url"] for r in [*rates, *limits]).lower()
    assert "avalara" not in names


@pytest.mark.asyncio
async def test_reads_reference_data_from_tank(command_pool):
    run = skala._import_run(package())
    ctx = SimpleNamespace(pool=command_pool, tenant_id=TENANT)
    order = await run({"operation": "estimate", "ship_to": {"state": "tx"}, "sale_date": "2026-11-02",
                       "lines": [{"line_id": "1", "net_amount": "80"}], "store_checkout_charges_tax": True,
                       "tax_charged": "6.60"}, ctx)
    assert (order["estimate"], order["rate"], order["difference"]) == ("5.00", "0.0625", "1.60")
    assert order["adds_to_order_total"] is False and "local_rates_not_included" in order["issues"]
    denver = await run({"operation": "estimate", "ship_to": {"state": "CO", "county": "Denver", "city": "Denver"},
                        "sale_date": "2026-11-02", "lines": [{"line_id": "1", "net_amount": "100"}]}, ctx)
    assert denver["estimate"] == "9.15" and "store_not_charging_tax" in denver["issues"]
    report = await run({"operation": "nexus", "as_of": "2026-12-01", "registered": [],
                        "sales_by_state": {"CA": {"amount": "450000", "transactions": 9000},
                                           "GA": {"amount": "5000", "transactions": 250},
                                           "CT": {"amount": "150000", "transactions": 150}}}, ctx)
    status = {s["state"]: s["status"] for s in report["states"]}
    assert status == {"CA": "approaching", "GA": "register", "CT": "approaching"}
    assert report["register"] == ["GA"]
