"""Local sales tax rates from official files (tank/tax_refresh.py) and the state return worksheet."""
import json
import os
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio

import tax_refresh as tr
import tax_returns

SST_URL = "https://streamlinedsalestax.org/ratesandboundry/Rates/ARR2027Q1DEC02.csv"
COUNTIES = {("05", "119"): "Pulaski", ("05", "143"): "Washington"}
PLACES = {("05", "41000"): "Little Rock", ("05", "23290"): "Fayetteville"}
# State, type, FIPS, intrastate, interstate, food intra, food inter, begin, end (no header, as published).
SST_ROWS = """05,45,05,.06500,.06500,.00125,.00125,20130701,99991231
05,00,119,.01000,.01000,.01000,.01000,20220401,99991231
05,01,41000,.01500,.01500,.01500,.01500,20190101,99991231
05,01,23290,.02000,.02000,.02000,.02000,20160101,20261231
05,01,23290,.02250,.02250,.02250,.02250,20270101,99991231
05,63,00012345,.00500,.00500,.00500,.00500,20200101,99991231
05,05,99999,.00500,.00500,.00500,.00500,20200101,99991231
"""


def test_names_match_the_way_people_write_them():
    assert tr.county_name("Hill County") == tr.county_name("Hill Co") == tr.county_name("Hill") == "Hill"
    assert tr.county_name("Orleans Parish") == "Orleans"
    assert tr.place_name("Little Rock city") == "Little Rock"
    assert tr.place_name("Kansas City city") == tr.place_name("Kansas City") == "Kansas City"
    assert tr.place_name("Nashville-Davidson metropolitan government (balance)") == "Nashville-Davidson"
    assert tr.rate("7.750%") == Decimal("0.0775") and tr.rate(".015000") == Decimal("0.015") and tr.rate(0.0725) == Decimal("0.0725")
    with pytest.raises(ValueError):
        tr.rate("25%")


def test_sst_listing_picks_each_states_newest_file():
    listing = ('<a href="ARR2026Q4SEP01.csv">ARR2026Q4SEP01.csv</a> <a href="ARR2027Q1DEC02.csv">x</a>'
               '<a href="WAR2027Q1DEC1.zip">WAR2027Q1DEC1.zip</a> <a href="ZZR2027Q1DEC1.zip">bad</a>')
    assert tr.sst_files(listing) == {"AR": SST_URL, "WA": tr.SST_INDEX + "WAR2027Q1DEC1.zip"}


def test_sst_rate_file_becomes_county_and_city_rules_and_counts_what_has_no_name():
    read = tr.parse_sst("AR", SST_ROWS, SST_URL, COUNTIES, PLACES)
    got = {(r.code, r.county, r.city, r.rate, r.start, r.end) for r in read.rules}
    assert got == {
        ("state", None, None, Decimal("0.065"), date(2013, 7, 1), None),
        ("county:119", "Pulaski", None, Decimal("0.01"), date(2022, 4, 1), None),
        ("city:41000", None, "Little Rock", Decimal("0.015"), date(2019, 1, 1), None),
        ("city:23290", None, "Fayetteville", Decimal("0.02"), date(2016, 1, 1), date(2026, 12, 31)),
        ("city:23290", None, "Fayetteville", Decimal("0.0225"), date(2027, 1, 1), None),
    }
    assert read.skipped == 2  # a special district and a code with no Census place name
    with pytest.raises(ValueError):
        tr.parse_sst("AR", SST_ROWS.replace("05,45", "06,45", 1), SST_URL, COUNTIES, PLACES)


TX_PAGE = """<table><tr><th>Name</th><th>Local Code</th><th>Local Rate</th><th>Total Rate</th></tr>
<tr><td>Abbott</td><td>2109064</td><td>.015000</td><td>.082500</td></tr>
<tr><td>Hill Co</td><td>4109000</td><td>.005000</td><td></td></tr>
<tr><td>Abilene (Jones Co)</td><td>2221012</td><td>.020000</td><td>.082500</td></tr>
<tr><td>Abilene (Taylor Co)</td><td>2221012</td><td>.020000</td><td>.082500</td></tr>
<tr><td>Austin</td><td>2227015</td><td>.010000</td><td>.082500</td></tr>
<tr><td>Austin MTA</td><td>3227999</td><td>.010000</td><td></td></tr>
<tr><td>Broken</td><td>2000001</td><td>.010000</td><td>.090000</td></tr>
<tr><td>Acton</td><td></td><td></td><td>.072500</td></tr>
<tr><td>Hood Co</td><td>4111006</td><td>.005000</td><td></td></tr>
<tr><td>Hood Co Dev Dist No 1</td><td>5111505</td><td>.005000</td><td></td></tr>
<tr><td>Ace</td><td></td><td></td><td>.067500</td></tr>
<tr><td>Polk Co</td><td>4187005</td><td>.005000</td><td></td></tr></table>"""


def test_texas_city_table_splits_city_county_and_transit_parts():
    read = tr.parse_tx(TX_PAGE, tr.TX_CITIES, date(2026, 12, 7), minimum=1)
    got = {(r.code, r.county, r.city, r.rate) for r in read.rules}
    assert ("county:4109000", "Hill", None, Decimal("0.005")) in got
    assert ("city:2109064:Hill", None, "Abbott", Decimal("0.015")) in got
    assert ("city:2221012:Jones", "Jones", "Abilene", Decimal("0.02")) in got
    assert ("city:2221012:Taylor", "Taylor", "Abilene", Decimal("0.02")) in got
    assert ("district:3227999:Austin:", None, "Austin", Decimal("0.01")) in got
    # Unincorporated places: no city rate, but their county and district parts are kept.
    assert ("county:4187005", "Polk", None, Decimal("0.005")) in got
    assert ("district:5111505:Acton:Hood", None, "Acton", Decimal("0.005")) in got
    assert not any(r.city == "Acton" and r.code.startswith("city:") for r in read.rules)
    assert all(r.start == date(2026, 10, 1) for r in read.rules)
    assert read.skipped == 1  # Broken's parts do not add up to its total: never guessed
    with pytest.raises(ValueError):
        tr.parse_tx(TX_PAGE, tr.TX_CITIES, date(2026, 12, 7))


TX_ODD = """<table><tr><th>Name</th><th>Local Code</th><th>Local Rate</th><th>Total Rate</th></tr>
<tr><td>Bellville</td><td>2008011</td><td>.015000</td><td>.082500</td></tr>
<tr><td>Austin Co</td><td>4008007</td><td>.005000</td><td></td></tr>
<tr><td>Castroville</td><td>2163030</td><td>.015000</td><td>.082500</td></tr>
<tr><td>Medina Co</td><td>4163003</td><td>.005000</td><td></td></tr>
<tr><td>Castroville/Medina Co ESD 1</td><td>6163619</td><td>.015000</td><td></td></tr>
<tr><td>Medina Co</td><td>4163003</td><td>.005000</td><td></td></tr>
<tr><td>Corral City (Denton Co) - formerly Draper</td><td>2061293</td><td>.015000</td><td>.082500</td></tr>
<tr><td>Corral City Mun Dev Dist</td><td>5061612</td><td>.005000</td><td></td></tr>
<tr><td>Polk Co</td><td>4187005</td><td>.005000</td><td></td></tr>
<tr><td>Error Tax</td><td>2254995</td><td>.010000</td><td>.077500</td></tr>
<tr><td>Fort Davis</td><td></td><td></td><td>.082500</td></tr>
<tr><td>Fruitvale</td><td>2234071</td><td>.020000</td><td>.082500</td></tr>
<tr><td>Jeff Davis Co</td><td>4122003</td><td>.005000</td><td></td></tr>
<tr><td>Jeff Davis Co Health Serv</td><td>5122502</td><td>.005000</td><td></td></tr>
<tr><td>Jeff Davis Co Esd 1</td><td>5122511</td><td>.010000</td><td></td></tr>
<tr><td>Johnson City/Blanco Co No Lib</td><td>6016609</td><td>.015000</td><td>.082500</td></tr>
<tr><td>Northlake</td><td>2061319</td><td>.015000</td><td>.082500</td></tr>
<tr><td>Northlake Mun Dev Dist</td><td>5061747</td><td>.005000</td><td>.082500</td></tr>
<tr><td>South Frydek</td><td>2008084</td><td>.010000</td><td>.077500</td></tr>
<tr><td>Tahoka</td><td>2153014</td><td>.015000</td><td>.080000</td></tr>
<tr><td>Lynn Co</td><td>4153005</td><td>.005000</td><td></td></tr></table>"""


def test_texas_odd_rows_are_put_back_together_from_the_comptrollers_own_parts():
    read = tr.parse_tx(TX_ODD, tr.TX_CITIES, date(2026, 12, 7), minimum=1)
    got = {(r.code, r.county, r.city, r.rate) for r in read.rules}
    assert ("city:2163030:Medina", None, "Castroville", Decimal("0.015")) in got
    assert not any("6163619" in r.code for r in read.rules)  # ESD area outside the city: needs an address
    assert ("city:2061293:Denton", "Denton", "Corral City", Decimal("0.015")) in got
    assert ("district:5061612:Corral City:Denton", "Denton", "Corral City", Decimal("0.005")) in got
    assert not any(r.code == "county:4187005" for r in read.rules)  # Polk Co is not Corral City's county
    assert ("district:5122511:Fort Davis:Jeff Davis", None, "Fort Davis", Decimal("0.01")) in got
    assert ("city:2234071:", None, "Fruitvale", Decimal("0.02")) in got
    assert not any(r.city == "Fruitvale" and "district" in r.code for r in read.rules)
    assert ("district:5061747:Northlake:", None, "Northlake", Decimal("0.005")) in got
    assert ("city:2008084:Austin", None, "South Frydek", Decimal("0.01")) in got  # county 008 from its code
    assert not any(r.city in {"Tahoka", "Error Tax", "Johnson City/Blanco Co No Lib"} for r in read.rules)
    assert read.skipped == 4  # ESD area, test row, district area, Tahoka (total disagrees with its parts)
    notes = " ".join(read.notes)
    assert "Tahoka" in notes and "test or placeholder" in notes and "needs an address" in notes


def test_california_totals_become_county_and_city_parts():
    rows = [("Tax Rates Effective October 1, 2026",), ("Location", "Rate", "County", "Type"),
            ("Alameda County", "10.250%", "Alameda", "Unincorporated Area"),
            ("Oakland", "10.750%", "Alameda", "City"), ("Albany", "10.750%", "Alameda", "City"),
            ("Berkeley*", "10.250%", "Alameda", "City"), ("Bad", "7.000%", "Alameda", "City")]
    read = tr.parse_ca(rows, "https://cdtfa.ca.gov/taxes-and-fees/SalesTaxRates10-1-26.xlsx", date(2026, 10, 1), minimum=(1, 1))
    got = {(r.county, r.city, r.rate) for r in read.rules}
    assert got == {("Alameda", None, Decimal("0.03")), ("Alameda", "Oakland", Decimal("0.005")),
                   ("Alameda", "Albany", Decimal("0.005"))}
    assert read.skipped == 1
    assert tr.ca_files('<a href="/taxes-and-fees/SalesTaxRates1-1-27.xlsx">x</a> SalesTaxRates10-1-26.xlsx') == {
        date(2026, 10, 1): "https://cdtfa.ca.gov/taxes-and-fees/SalesTaxRates10-1-26.xlsx",
        date(2027, 1, 1): "https://cdtfa.ca.gov/taxes-and-fees/SalesTaxRates1-1-27.xlsx"}


def test_refresh_is_due_once_a_quarter_and_again_when_next_quarters_files_are_posted():
    now = datetime(2026, 12, 7, tzinfo=UTC)
    assert tr.due(None, now)
    assert tr.due(datetime(2026, 9, 30, tzinfo=UTC), now)
    assert not tr.due(datetime(2026, 10, 2, tzinfo=UTC), now)
    assert tr.due(datetime(2026, 10, 2, tzinfo=UTC), datetime(2026, 12, 11, tzinfo=UTC))
    assert not tr.due(datetime(2026, 12, 11, tzinfo=UTC), datetime(2026, 12, 20, tzinfo=UTC))


def test_every_state_return_gets_a_worksheet_and_coverage_is_honest():
    assert tax_returns.layout_for("TX-SUT")["kind"] == "state_sales_tax_worksheet"
    assert tax_returns.layout_for("CO-FAET")["source"].startswith("https://")
    assert tax_returns.layout_for("bogus") is None
    values = {"sales": Decimal("1000"), "ledger_tax": Decimal("82.50"), "penalty": Decimal(0),
              "interest": Decimal(0), "vendor_discount": Decimal("0.50")}
    lines, amount = tax_returns.layout_values(tax_returns.STATE_WORKSHEET, values)
    assert amount == "82.00" and lines[0] == {"line": "1", "field": "taxable_sales", "value": "1000"}
    cover = tr.coverage()
    assert "TX" in cover["local_rates_loaded"] and "NY" in cover["statewide_only"]
    assert not set(cover["local_rates_loaded"]) & set(cover["statewide_only"])


@pytest_asyncio.fixture()
async def pool():
    url = os.environ.get("POOL_SCHEMA_DATABASE_URL")
    assert url, "set POOL_SCHEMA_DATABASE_URL: these tests need a disposable Postgres (CI provides one)"
    import asyncpg
    admin = await asyncpg.connect(url)
    name = "taxrefresh_" + uuid.uuid4().hex
    await admin.execute(f'CREATE DATABASE "{name}"')
    created = await asyncpg.create_pool(url, database=name, min_size=1, max_size=3)
    try:
        async with created.acquire() as conn:
            await conn.execute((Path(__file__).resolve().parents[1] / "tank/schema.sql").read_text())
        yield created
    finally:
        await created.close()
        await admin.execute(f'DROP DATABASE "{name}"')
        await admin.close()


@pytest.mark.asyncio
async def test_rates_are_written_as_dated_versions_and_rereads_change_nothing(pool):
    async with pool.acquire() as conn:
        await tr.load_portals(conn)
        first = await tr.apply(conn, tr.parse_sst("AR", SST_ROWS, SST_URL, COUNTIES, PLACES), date(2026, 12, 7))
        # The statewide 6.5% is already in force from schema.sql: never charged twice.
        assert first == {"added": 4, "closed": 0, "corrected": 0, "skipped": 2}
        again = await tr.apply(conn, tr.parse_sst("AR", SST_ROWS, SST_URL, COUNTIES, PLACES), date(2026, 12, 8))
        assert again == {"added": 0, "closed": 0, "corrected": 0, "skipped": 2}
        state = await conn.fetch("SELECT id FROM tank.tax_rules WHERE state='AR' AND county IS NULL AND city IS NULL"
                                 " AND end_date IS NULL")
        assert [r["id"] for r in state] == ["ar-state-2026"]
        rock = await conn.fetchrow("SELECT * FROM tank.tax_rules WHERE city='Little Rock'")
        assert (rock["form_code"], rock["form_line"], rock["source_url"]) == ("AR-SUT", "local:city:41000", SST_URL)
        assert rock["portal"].startswith("https://")

        # Next quarter: Little Rock changes, Pulaski drops out of the file, the state rate rises.
        rows = (SST_ROWS.replace("05,01,41000,.01500,.01500,.01500,.01500,20190101,99991231",
                                 "05,01,41000,.01500,.01500,.01500,.01500,20190101,20270331\n"
                                 "05,01,41000,.01750,.01750,.01750,.01750,20270401,99991231")
                .replace("05,00,119,.01000,.01000,.01000,.01000,20220401,99991231\n", "")
                .replace("05,45,05,.06500,.06500,.00125,.00125,20130701,99991231",
                         "05,45,05,.06500,.06500,.00125,.00125,20130701,20270331\n"
                         "05,45,05,.07000,.07000,.00125,.00125,20270401,99991231"))
        later = await tr.apply(conn, tr.parse_sst("AR", rows, SST_URL, COUNTIES, PLACES), date(2027, 3, 5))
        assert later["added"] == 2 and later["corrected"] == 1
        versions = await conn.fetch("SELECT rate,start_date,end_date FROM tank.tax_rules WHERE city='Little Rock'"
                                    " ORDER BY start_date")
        assert [(str(v["rate"]), v["end_date"]) for v in versions] == [("0.015", date(2027, 3, 31)),
                                                                        ("0.0175", None)]
        pulaski = await conn.fetchval("SELECT end_date FROM tank.tax_rules WHERE county='Pulaski'")
        assert pulaski == date(2027, 3, 5)
        state = await conn.fetch("SELECT id,rate,end_date FROM tank.tax_rules WHERE state='AR' AND county IS NULL"
                                 " AND city IS NULL ORDER BY start_date")
        assert [(r["id"], str(r["rate"]), r["end_date"]) for r in state] == [
            ("ar-state-2026", "0.065", date(2027, 3, 31)), ("ar-sst-state-20270401", "0.07", None)]


@pytest.mark.asyncio
async def test_a_failed_source_is_recorded_and_keeps_the_rates_it_had(pool, monkeypatch):
    async def broken(client):
        raise ValueError("listing looks incomplete")

    monkeypatch.setitem(tr.SOURCES, "sst", broken)
    results = await tr.run_source(pool, "sst", date(2026, 12, 7), client=object())
    assert results[0]["status"] == "failed" and "incomplete" in results[0]["detail"]
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM tank.sales_rate_refresh_runs WHERE source='sst'") == "failed"
        assert await conn.fetchval("SELECT count(*) FROM tank.tax_rules WHERE id LIKE '%-state-2026'") == 44


@pytest.mark.asyncio
async def test_state_worksheet_lists_tax_by_jurisdiction(pool):
    tenant = uuid.uuid4()
    async with pool.acquire() as conn:
        await tr.load_portals(conn)
        await tr.apply(conn, tr.parse_sst("AR", SST_ROWS, SST_URL, COUNTIES, PLACES), date(2026, 12, 7))
        await conn.execute("INSERT INTO tank.tax_periods(tenant_id,form_code,period_start,period_end,due_date,remind_on)"
                           " VALUES($1,'AR-SUT','2026-11-01','2026-11-30','2026-12-20','2026-12-15')", tenant)

        def tax(line, rate, amount):
            return {"form": "AR-SUT", "line": line, "amount": amount, "rate_or_amount": rate}
        assessment = {"destination": {"country": "US", "state": "AR", "county": "Pulaski", "city": "Little Rock",
                                      "postal_code": None},
                      "issues": [], "role_exclusions": [],
                      "lines": {"product:1": {"class": None, "net": "100.00", "taxes": [
                          tax("state", "0.065", "6.50"), tax("local:county:119", "0.01", "1.00"),
                          tax("local:city:41000", "0.015", "1.50")]}}}
        await conn.execute(
            "INSERT INTO tank.tax_order_reports(tenant_id,idempotency_key,store_id,platform,order_id,kind,paid_at,currency,"
            "digest,report,assessment) VALUES($1,'k1','s','shopify','o1','sale','2026-11-12T10:00:00Z','USD','d','{}',$2)",
            tenant, json.dumps(assessment))
        period = await conn.fetchrow("SELECT * FROM tank.tax_periods WHERE tenant_id=$1", tenant)
        draft = await tax_returns.figures(conn, tenant, "AR-SUT", period,
                                          {"penalty": Decimal(0), "interest": Decimal(0), "vendor_discount": Decimal(0)})
    assert draft["amount"] == "9.00" and draft["missing_inputs"] == [] and draft["issues"] == []
    schedule = {row["line"]: row for row in draft["schedule"]}
    assert schedule["local:city:41000"]["jurisdiction"] == ["AR", "Little Rock"]
    assert schedule["local:county:119"]["tax"] == "1.00" and schedule["state"]["taxable_sales"] == "100.00"
    assert draft["instructions"].startswith("https://") and "does not file" in draft["notice"]


@pytest.mark.asyncio
async def test_nevada_style_combined_county_rates_keep_only_the_local_part(pool):
    rows = """32,45,32,0,0,0,0,20051001,99991231
32,00,001,.07600,.07600,.07600,.07600,20090701,99991231
32,00,003,.08375,.08375,.08375,.08375,20240101,99991231
32,00,005,.06000,.06000,.06000,.06000,20200101,20201231
"""
    counties = {("32", "001"): "Churchill", ("32", "003"): "Clark", ("32", "005"): "Douglas"}
    url = "https://streamlinedsalestax.org/ratesandboundry/Rates/NVR2025Q4NOV05.zip"
    async with pool.acquire() as conn:
        await tr.load_portals(conn)
        counts = await tr.apply(conn, tr.parse_sst("NV", rows, url, counties, {}), date(2026, 12, 7))
        got = {r["county"]: str(r["rate"]) for r in await conn.fetch(
            "SELECT county,rate FROM tank.tax_rules WHERE state='NV' AND county IS NOT NULL")}
        state = await conn.fetch("SELECT id,end_date FROM tank.tax_rules WHERE state='NV' AND county IS NULL")
    assert got == {"Churchill": "0.0075", "Clark": "0.01525"}
    assert [(r["id"], r["end_date"]) for r in state] == [("nv-state-2026", None)]
    assert counts["added"] == 2
