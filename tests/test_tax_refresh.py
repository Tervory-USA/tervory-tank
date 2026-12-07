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
    assert {"TX", "NY", "FL", "IL", "AZ", "LA"} <= set(cover["local_rates_loaded"])
    assert set(cover["statewide_only"]) == set(cover["why_not_loaded"])  # every gap says why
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


NY_TEXT = """Publication 718
 New York State only 4 0021
 Albany 8 0181
 Allegany 8½ 0221
 *Bronx – see New York City
 Cattaraugus – except 8 0481
  Olean (city) 8 0441
 *New York City 8⅞ 8081
 Oneida – except 8¾ 3010
  Rome (city) 8¾ 3015
 *Westchester – except 8⅜ 5581
  *Yonkers (city) 8⅞ 6511
\t *Suffolk\t 8¾\t 4711
"""


def test_new_york_publication_718_becomes_county_and_city_parts():
    read = tr.parse_ny(NY_TEXT, tr.NY_PUB, date(2026, 12, 7), minimum=1)
    got = {(r.county, r.city, r.rate) for r in read.rules}
    assert ("Albany", None, Decimal("0.04")) in got
    assert ("Allegany", None, Decimal("0.045")) in got
    assert ("Kings", None, Decimal("0.04875")) in got and ("Richmond", None, Decimal("0.04875")) in got
    assert ("Westchester", "Yonkers", Decimal("0.005")) in got
    assert ("Oneida", "Rome", Decimal("0")) in got
    assert ("Suffolk", None, Decimal("0.0475")) in got
    assert all(r.start == date(2026, 10, 1) for r in read.rules)


FL_TEXT = """Discretionary Sales Surtax Information
for Calendar Year 2026
Alachua 1.5%          (.5%) Jan 1, 2019    Dec 31, 2030
(1%) Jan 1, 2023    Dec 31, 2032
Citrus None
Miami-Dade 1% (.5%) Jan 1, 1992    None
(.5%) Jan 1, 2003    None
St. Johns .5% Jan 1, 2016    Dec 31, 2035
  County       Surtax Rate    Date   Date
"""


def test_florida_surtax_table_is_one_rate_per_county_for_its_year():
    read = tr.parse_fl(FL_TEXT, "https://floridarevenue.com/x.pdf", 2026, minimum=1)
    got = {(r.county, r.rate, r.start, r.end) for r in read.rules}
    assert got == {("Alachua", Decimal("0.015"), date(2026, 1, 1), date(2026, 12, 31)),
                   ("Miami-Dade", Decimal("0.01"), date(2026, 1, 1), date(2026, 12, 31)),
                   ("St. Johns", Decimal("0.005"), date(2026, 1, 1), date(2026, 12, 31))}
    assert {r.item_cap for r in read.rules} == {Decimal("5000")}
    with pytest.raises(ValueError):
        tr.parse_fl(FL_TEXT, "x", 2027, minimum=1)


IL_TEXT = "\n".join([
    "022-0002-3ADDISON                  DUPAGE                   N2026080109000020000900002000N06250010000625001000"
    "N08500072500000000000Y202507012026073108750017500875001750N06250010000625001000N08250070000000000000Y",
    "043-5000-0DUPAGE COUNTY            DUPAGE                   N2025070107000010000700001000N06250010000625001000"
    "N06250062500000000000N201507012025063007000010000700001000N06250010000625001000N06250062500000000000N",
    "019-0010-1SYCAMORE                 DE KALB                  N2026070108750010000875001000N06250010000625001000"
    "N06250062500000000000N201507012026063008250010000825001000N06250010000625001000N06250062500000000000N",
    "019-5000-7DE KALB COUNTY           DE KALB                  N2015070106250010000625001000N06250010000625001000"
    "N06250062500000000000N199001012015063006250010000625001000N06250010000625001000N06250062500000000000N",
])


def test_illinois_rate_file_gives_county_and_city_parts_for_each_period():
    read = tr.parse_il(IL_TEXT, tr.IL_FILE, date(2026, 7, 15), ["DuPage", "DeKalb"], minimum=1)
    got = {(r.county, r.city, r.rate, r.start) for r in read.rules}
    assert ("DuPage", None, Decimal("0.0075"), date(2025, 7, 1)) in got
    assert ("DuPage", "Addison", Decimal("0.0175"), date(2025, 7, 1)) in got   # 8.75% before 1 Aug 2026
    assert ("DuPage", "Addison", Decimal("0.02"), date(2026, 8, 1)) in got     # 9% from 1 Aug 2026
    assert ("DeKalb", "Sycamore", Decimal("0.025"), date(2026, 7, 1)) in got
    assert ("DeKalb", None, Decimal("0"), date(2015, 7, 1)) in got


LA_ROWS = [
    ("Posted Rates Effective 7/1/2025", None, None, None, None),
    ("Jurisdiction Code", "Jurisdiction Name", "Domicile Code", "Domicile Name", "Tax Rate"),
    (0, "Louisiana State", 0, "Louisiana State", 0.05),
    (100, "Acadia Parish", 108, "Eunice city limits in Acadia Parish (included in St. Landry Parish)", 0.0325),
    (100, "Acadia Parish", 100, "Unincorporated Acadia Parish", 0.0425),
    (100, "Acadia Parish", 101, "City of Crowley", 0.055),
    (100, "Acadia Parish", 102, "Church Point ", 0.0525),
    (200, "Allen Parish", 200, "Balance of Allen Parish", 0.047),
    (200, "Allen Parish", 203, "Town of Oberlin ", 0.06),
    (300, "Ascension Parish", 304, "East Ascension Outside Gonzales or Sorrento", 0.045),
]


def test_louisiana_domicile_listing_gives_parish_and_city_parts():
    read = tr.parse_la(LA_ROWS, tr.LA_FILE, date(2025, 7, 1), ["Acadia", "Allen", "Ascension"], minimum=1)
    got = {(r.county, r.city, r.rate) for r in read.rules}
    assert ("Acadia", None, Decimal("0.0425")) in got
    assert ("Acadia", "Crowley", Decimal("0.0125")) in got
    assert ("Acadia", "Church Point", Decimal("0.01")) in got
    assert ("Allen", "Oberlin", Decimal("0.013")) in got
    assert read.skipped == 2  # Eunice's part of Acadia is below the parish rate; Ascension has no balance row


SC_PAGE = """<table><tr><td></td><td>5/1/26 &amp; after</td><td>7/1/25 - 4/30/26</td></tr>
<tr><td>Abbeville</td><td>7%</td><td>7%</td></tr>
<tr><td>Clarendon</td><td>7%</td><td>8%</td></tr>
<tr><td>Greenville</td><td>6%</td><td>6%</td></tr></table>"""


def test_south_carolina_county_totals_become_dated_local_parts():
    read = tr.parse_sc(SC_PAGE, tr.SC_PAGE, minimum=1)
    got = {(r.county, r.rate, r.start, r.end) for r in read.rules}
    assert ("Abbeville", Decimal("0.01"), date(2026, 5, 1), None) in got
    assert ("Clarendon", Decimal("0.02"), date(2025, 7, 1), date(2026, 4, 30)) in got
    assert not any(r.county == "Greenville" for r in read.rules)


VA_ROWS = [
    ("State Code (FIPS)", "County or City Code (FIPS)", "Locality Name", "Total General Sales Tax"),
    ("51", "001", "Accomack County", 0.053),
    ("51", "013", "Arlington County", 0.06),
    ("51", "037", "Charlotte County", 0.063),
    ("51", "830", "Williamsburg City", 0.07),
]


def test_virginia_localities_keep_only_what_is_over_the_statewide_rate():
    read = tr.parse_va(VA_ROWS, tr.VA_FILE, date(2026, 10, 1), minimum=1)
    got = {(r.county, r.city, r.rate) for r in read.rules}
    assert got == {("Arlington", None, Decimal("0.007")), ("Charlotte", None, Decimal("0.01")),
                   (None, "Williamsburg", Decimal("0.017"))}


HI_PAGE = """<p>The following counties have adopted the surcharge: City and County of Honolulu: The county
surcharge at the rate of 0.5% is effective from January 1, 2007 to December 31, 2030. County of Kauai: The
county surcharge at the rate of 0.5% is effective from January 1, 2019 to December 31, 2030. County of Hawaii:
The county surcharge at the rate of 0.25% is effective from January 1, 2019 to December 31, 2019, and at the rate
of 0.5% from January 1, 2020 &#8211; December 31, 2030. County of Maui: The county surcharge at the rate of 0.5%
is effective from January 1, 2024 to December 31, 2030.</p><h2>Maximum Pass-On Rates</h2>"""


def test_hawaii_county_surcharges_carry_their_dates():
    read = tr.parse_hi(HI_PAGE, tr.HI_PAGE)
    got = {(r.county, r.rate, r.start, r.end) for r in read.rules}
    assert ("Honolulu", Decimal("0.005"), date(2007, 1, 1), date(2030, 12, 31)) in got
    assert ("Hawaii", Decimal("0.0025"), date(2019, 1, 1), date(2019, 12, 31)) in got
    assert ("Hawaii", Decimal("0.005"), date(2020, 1, 1), date(2030, 12, 31)) in got
    assert ("Maui", Decimal("0.005"), date(2024, 1, 1), date(2030, 12, 31)) in got


def test_pennsylvania_and_alabama_read_their_official_statements():
    pa = tr.parse_pa("<p>The Pennsylvania sales tax rate is 6 percent. By law, a 1 percent local tax is added to"
                     " purchases made in Allegheny County, and 2 percent local tax is added to purchases made in"
                     " Philadelphia.</p>", tr.PA_PAGE, date(2026, 12, 7))
    assert {(r.county, r.rate) for r in pa.rules} == {("Allegheny", Decimal("0.01")), ("Philadelphia", Decimal("0.02"))}
    al = tr.parse_al("<p>allows eligible sellers to participate in a program to collect, report and remit a flat 8"
                     " percent sellers use tax on all sales made into Alabama.</p>", tr.AL_SSUT, date(2026, 12, 7))
    assert [(r.county, r.city, r.rate) for r in al.rules] == [(None, None, Decimal("0.04"))]
    with pytest.raises(ValueError):
        tr.parse_pa("<p>changed</p>", tr.PA_PAGE, date(2026, 12, 7))


AZ_CSV = """﻿RegionCode,RegionName,BusinessCode,BusinessCodesName,TaxRate,TaxRateType,RateStartDate,RateEndDate
AJ,APACHE JUNCTION,605,MARKETPLACE FACILITATED OR REMOTE RETAIL SALES,2.4,Percent,10/01/2019 0:00,12/31/9999 0:00
AJ,APACHE JUNCTION,017,RETAIL,2.4,Percent,3/01/2015 0:00,12/31/9999 0:00
MAR,MARICOPA,605,MARKETPLACE FACILITATED OR REMOTE RETAIL SALES,6.3,Percent,10/01/2019 0:00,12/31/9999 0:00
MP,MARICOPA,605,MARKETPLACE FACILITATED OR REMOTE RETAIL SALES,2.5,Percent,10/01/2025 0:00,12/31/9999 0:00
MAH,GILA RIVER (MARICOPA),605,MARKETPLACE FACILITATED OR REMOTE RETAIL SALES,6.3,Percent,10/01/2019 0:00,12/31/9999 0:00
PZ,SPECIAL TAX DISTRICT PHOENIX,605,MARKETPLACE FACILITATED OR REMOTE RETAIL SALES,2.8,Percent,10/01/2025 0:00,12/31/2055 0:00
"""


def test_arizona_remote_retail_rates_split_counties_from_cities():
    read = tr.parse_az(AZ_CSV, "https://azdor.gov/x.csv", minimum=1)
    got = {(r.county, r.city, r.rate, r.start) for r in read.rules}
    assert got == {(None, "Apache Junction", Decimal("0.024"), date(2019, 10, 1)),
                   ("Maricopa", None, Decimal("0.007"), date(2019, 10, 1)),
                   (None, "Maricopa", Decimal("0.025"), date(2025, 10, 1))}
    assert read.skipped == 2  # tribal area and special district need an address


AK_ROWS = [
    ("ALASKA REMOTE SELLERS SALES TAX",),
    ("Borough / Census Tract Name", "Borough Tax Rate", "Tax Filing Code", None, None, None, "City/Taxing Area",
     "City / Taxing Area Sales Tax Rate", "Tax Filing Code"),
    ("Aleutians West", None, None, None, None, None, "Adak City", 0.04, 9001),
    ("Haines Borough", 0.045, 800032, None, None, None, None, None, None),
    ("Haines Borough - Rural", 0.03, 800034, None, None, None, None, None, None),
    ("Prince of Wales", None, None, None, None, None, "Craig City", "7% April - September", 9015),
]


def test_alaska_member_rates_and_what_needs_more_than_a_name():
    read = tr.parse_ak(AK_ROWS, "https://arsstc.org/x.xlsx", date(2026, 11, 1), minimum=1)
    got = {(r.county, r.city, r.rate) for r in read.rules}
    assert got == {(None, "Adak", Decimal("0.04")), ("Haines", None, Decimal("0.045"))}
    assert read.skipped == 2  # rural area and seasonal rate


MO_ROWS = [
    (None, "Jurisdiction Name", "Jurisdiction Code", "Sales\nTax\nRate \n(0000) ", "Use\nTax\nRate\n(0000) \n(0010) "),
    (None, "ADAIR COUNTY \nADAIR COUNTY AMBULANCE DISTRICT", "00000-001-000", 0.05975, "5.4750%"),
    (None, "BATES COUNTY", "00000-013-000", "5.2250%", "5.2250%"),
    (None, "BATES COUNTY \nSOME AMBULANCE DISTRICT", "00000-013-001", "5.7250%", "5.2250%"),
    (None, "ST LOUIS COUNTY", "00000-189-000", "7.7380%", "7.2250%"),
    (None, "ST LOUIS COUNTY (T1) \nST LOUIS COUNTY\nAFFTON FIR", "90001-189-000", "8.7380%", "4.2250%"),
    (None, "ADRIAN \nBATES COUNTY", "00244-013-000", "7.9750%", "5.2250%"),
    (None, "AMSTERDAM \nBATES COUNTY", "01090-013-000", "7.2250%", "6.2250%"),
    (None, "AMSTERDAM \nBATES COUNTY\nAMSTERDAM CID", "01090-013-001", "8.2250%", "6.2250%"),
]


def test_missouri_use_tax_rates_give_county_and_city_parts():
    read = tr.parse_mo(MO_ROWS, "https://dor.mo.gov/pdf/rates/2026/october2026.xlsx", date(2026, 10, 1),
                       ["Adair", "Bates", "St. Louis"], minimum=1)
    got = {(r.county, r.city, r.rate) for r in read.rules}
    assert ("Adair", None, Decimal("0.0125")) in got
    assert ("Bates", None, Decimal("0.01")) in got
    assert ("St. Louis", None, Decimal("0.03")) in got
    assert ("Bates", "Adrian", Decimal("0")) in got  # no city use tax
    assert ("Bates", "Amsterdam", Decimal("0.01")) in got
    assert read.skipped == 2  # an unincorporated tax area and a district inside a city need an address
    assert tr.mo_files('<a href="/pdf/rates/2026/october2026.xlsx">x</a><a href="/pdf/rates/2026/july2026.xlsx">')[-1] \
        == (date(2026, 10, 1), "https://dor.mo.gov/pdf/rates/2026/october2026.xlsx")


NM_FEATURES = [
    {"attributes": {"name": "Remainder of County - Dona Ana", "county": "Dona Ana", "locat_cdr": "07-007",
                    "locat_cd1": " ", "grt_rate": 6.4975}},
    {"attributes": {"name": "Las Cruces", "county": "Dona Ana", "locat_cdr": "07-104", "locat_cd1": " ",
                    "grt_rate": 8.3125}},
    {"attributes": {"name": "Remainder of County - Harding", "county": "Harding", "locat_cdr": "31-031",
                    "locat_cd1": " ", "grt_rate": 5.875}},
    {"attributes": {"name": "Mosquero (Harding)", "county": "Harding", "locat_cdr": "31-208", "locat_cd1": " ",
                    "grt_rate": 6.6875}},
    {"attributes": {"name": "Los Alamos City and County*", "county": "Los Alamos", "locat_cdr": "32-032",
                    "locat_cd1": " ", "grt_rate": 7.6875}},
    {"attributes": {"name": "Isleta Pueblo", "county": "Bernalillo", "locat_cdr": "02-302", "locat_cd1": "02-902",
                    "grt_rate": 7.1}},
]


def test_new_mexico_locations_give_county_and_town_parts():
    read = tr.parse_nm(NM_FEATURES, tr.NM_MAP, date(2026, 7, 1), ["Doña Ana", "Harding", "Los Alamos"], minimum=1)
    got = {(r.county, r.city, r.rate) for r in read.rules}
    assert ("Doña Ana", None, Decimal("0.016225")) in got
    assert ("Doña Ana", "Las Cruces", Decimal("0.01815")) in got
    assert ("Harding", "Mosquero", Decimal("0.008125")) in got
    assert ("Los Alamos", None, Decimal("0.028125")) in got
    assert read.skipped == 1  # tribal area
    listing = {"services": [{"name": "New_Mexico_gross_receipts_tax_July_2026_June_2027_pub_WM"},
                            {"name": "New_Mexico_gross_receipts_tax_Jan_June_2026_pub_WM"},
                            {"name": "New_Mexico_gross_receipts_tax_July_2026_June_2027_pub_Spanish_WM"}]}
    assert tr.nm_service(listing, date(2026, 12, 7))[0] == date(2026, 7, 1)
    assert tr.nm_service(listing, date(2026, 3, 1))[0] == date(2026, 1, 1)
