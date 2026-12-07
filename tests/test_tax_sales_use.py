"""Tank's sales tax reference data: every sales-tax state has a cited rate and threshold.

The tax.sales_use skill itself lives in Tervory-AI/tervory-skala (tank/skills is its mirror)."""
import pytest

pytest_plugins = ("test_command",)

SALES_TAX_STATES = {
    "AL", "AZ", "AR", "CA", "CO", "CT", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY",
    "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "NE", "NV", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
}


@pytest.mark.asyncio
async def test_every_sales_tax_state_has_a_cited_rate_and_threshold(command_pool):
    async with command_pool.acquire() as conn:
        rates = await conn.fetch(
            "SELECT state,rate,source_url FROM tank.tax_rules WHERE country='US' AND tax_type='sales'"
            " AND class_code IS NULL AND county IS NULL AND city IS NULL AND start_date<=DATE '2026-12-06'"
            " AND (end_date IS NULL OR end_date>=DATE '2026-12-06')")
        limits = await conn.fetch("SELECT state,amount,transactions,combine,source_url FROM tank.tax_nexus_thresholds")
    assert {r["state"] for r in rates} == SALES_TAX_STATES and len(rates) == len(SALES_TAX_STATES)
    assert {r["state"] for r in limits} == SALES_TAX_STATES and len(limits) == len(SALES_TAX_STATES)
    assert all(0 < r["rate"] < 0.1 and r["source_url"].startswith("https://") for r in rates)
    assert all(r["source_url"].startswith("https://") for r in limits)
    by_state = {r["state"]: r for r in limits}
    assert (by_state["NY"]["amount"], by_state["NY"]["transactions"], by_state["NY"]["combine"]) == (500000, 100, "and")
    assert by_state["KY"]["transactions"] is None and by_state["TX"]["amount"] == 500000
    names = " ".join(r["source_url"] for r in [*rates, *limits]).lower()
    assert "avalara" not in names
