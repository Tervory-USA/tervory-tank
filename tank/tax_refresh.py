"""Local sales tax rates from official government files, refreshed every quarter.

Tervory's own tax data (founder, 6 Dec 2026): every rate cites the government file it came
from and the date it was read. No tax company's data or brand is used. Rates land in
tank.tax_rules as dated versions, so an order is always assessed with the rate in force on
its sale date and older returns keep their old rates.

Sources (each one official, each one machine-readable):
- sst: the Streamlined Sales Tax Governing Board's rate files, posted by its member states
  (https://streamlinedsalestax.org/ratesandboundry/Rates/). Layout: state FIPS, jurisdiction
  type, jurisdiction FIPS, general rate intrastate, general rate interstate, food rate
  intrastate, food rate interstate, begin date, end date (CCYYMMDD). Type 45 is the state,
  00 a county, 01-09 a city, town, village, borough, township or other municipality; the
  rest are special districts. County and place names come from the US Census Bureau's FIPS
  reference files, the same codes the rate files use.
- tx: the Texas Comptroller's city rate table (city, county, transit and special district
  components with each city's total rate).
- ca: the California Department of Tax and Fee Administration's rate workbook for each
  effective date (city and unincorporated county totals).

Special districts that a rate file does not tie to a county or city name are counted and
reported, not guessed: assessments for those places keep the local_rates_not_included flag.
States without a source here keep statewide rates only and say so (coverage()).

The quarterly job runs at Tank start-up and then every six hours checks whether a source is
due: one successful read per quarter, plus one after the 10th of a quarter's last month,
when states post next quarter's files. TAX_REFRESH_ENABLED=false turns it off. The founder
can run it now with POST /v1/admin/tax/refresh and read each source's last run with
GET /v1/admin/tax/refresh.
"""
from __future__ import annotations

import asyncio
import csv
import html
import io
import logging
import os
import re
import zipfile
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException

log = logging.getLogger("tank.tax_refresh")

USER_AGENT = "Tervory/1.0 (+https://tervory.com)"
MAX_BYTES = 60_000_000
CHECK_EVERY_S = 6 * 3600
SST_INDEX = "https://streamlinedsalestax.org/ratesandboundry/Rates/"
CENSUS_COUNTIES = "https://www2.census.gov/geo/docs/reference/codes2020/national_county2020.txt"
CENSUS_PLACES = "https://www2.census.gov/geo/docs/reference/codes2020/national_place2020.txt"
TX_CITIES = "https://comptroller.texas.gov/taxes/sales/city.php"
CA_RATES = "https://www.cdtfa.ca.gov/taxes-and-fees/sales-use-tax-rates.htm"
TX_STATE_RATE = Decimal("0.0625")
CA_STATE_RATE = Decimal("0.0725")
CITY_TYPES = {"01", "02", "03", "04", "05", "09"}
STATE_FIPS = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE", "11": "DC",
    "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL", "18": "IN", "19": "IA", "20": "KS", "21": "KY",
    "22": "LA", "23": "ME", "24": "MD", "25": "MA", "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT",
    "31": "NE", "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND", "39": "OH",
    "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD", "47": "TN", "48": "TX", "49": "UT",
    "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI", "56": "WY",
}
# States whose local taxes are not in any source above yet. Assessments there say
# local_rates_not_included; coverage() lists them for the founder and the skill.
LOCAL_TAX_STATES = {"AL", "AK", "AZ", "AR", "CA", "CO", "FL", "GA", "HI", "ID", "IL", "IA", "KS", "LA", "MN", "MS",
                    "MO", "NE", "NV", "NM", "NY", "NC", "ND", "OH", "OK", "PA", "SC", "SD", "TN", "TX", "UT", "VT",
                    "VA", "WA", "WI", "WY", "MI", "NJ", "RI", "WV", "IN", "KY"}


def on() -> bool:
    return os.environ.get("TAX_REFRESH_ENABLED", "").strip().lower() != "false"


# ---------- names ----------

COUNTY_WORDS = re.compile(r"\s+(county|parish|borough|census area|municipality|city and borough|co\.?)$", re.I)
# Census writes the place type in lower case after the name ("Kansas City city"); "Kansas City" as
# people write it keeps its "City".
PLACE_WORDS = re.compile(r"\s+(city|town|village|borough|CDP|municipality|township|urban county|"
                         r"consolidated government|metropolitan government|unified government)$")


def county_name(value: str | None) -> str | None:
    """'Hill County', 'Hill Co' and 'Hill' all become 'Hill'. Ship-to counties go through the same."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    return COUNTY_WORDS.sub("", text) or None


def place_name(value: str | None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s*\(balance\)$", "", " ".join(str(value).split()), flags=re.I)
    return PLACE_WORDS.sub("", text) or None


def rate(value: Any) -> Decimal:
    text = str(value).strip().replace(",", "")
    percent = text.endswith("%")
    try:
        number = Decimal(text.rstrip("%").strip())
    except InvalidOperation:
        raise ValueError(f"not a rate: {value!r}") from None
    if percent or number >= 1:
        number /= 100
    if not (0 <= number < Decimal("0.2")):
        raise ValueError(f"rate out of range: {value!r}")
    return number.normalize() if number else Decimal(0)


def ymd(value: str) -> date | None:
    value = value.strip()
    if not value or value.startswith("9999"):
        return None
    return date(int(value[:4]), int(value[4:6]), int(value[6:8]))


# ---------- what a source returns ----------

@dataclass(frozen=True)
class Rule:
    state: str
    code: str              # the government's code for the jurisdiction (FIPS, local code); "state" for the state rate
    county: str | None
    city: str | None
    rate: Decimal
    start: date
    end: date | None
    form_line: str
    source_url: str


@dataclass
class Read:
    source: str
    states: set[str]
    rules: list[Rule] = field(default_factory=list)
    skipped: int = 0
    notes: list[str] = field(default_factory=list)


# ---------- parsers (pure; tests feed them fixtures, CI feeds them the live files) ----------

def parse_census_counties(text: str, minimum: int = 3000) -> dict[tuple[str, str], str]:
    rows = csv.DictReader(io.StringIO(text), delimiter="|")
    names = {(r["STATEFP"].zfill(2), r["COUNTYFP"].zfill(3)): county_name(r["COUNTYNAME"]) for r in rows}
    if len(names) < minimum:
        raise ValueError("Census county file looks incomplete")
    return names


def parse_census_places(text: str, minimum: int = 20000) -> dict[tuple[str, str], str]:
    rows = csv.DictReader(io.StringIO(text), delimiter="|")
    names = {(r["STATEFP"].zfill(2), r["PLACEFP"].zfill(5)): place_name(r["PLACENAME"]) for r in rows}
    if len(names) < minimum:
        raise ValueError("Census place file looks incomplete")
    return names


SST_FILE = re.compile(r"\b([A-Z]{2})R(\d{4})Q([1-4])([A-Za-z]{3})(\d{1,2})\.(csv|zip)\b")


def sst_files(index_html: str) -> dict[str, str]:
    """Newest rate file per state from the Governing Board's directory listing."""
    best: dict[str, tuple[tuple, str]] = {}
    for match in SST_FILE.finditer(index_html):
        state, year, quarter = match.group(1), int(match.group(2)), int(match.group(3))
        key = (year, quarter, match.group(0))
        if state in STATE_FIPS.values() and (state not in best or key > best[state][0]):
            best[state] = (key, match.group(0))
    return {state: SST_INDEX + name for state, (_, name) in sorted(best.items())}


def sst_text(name: str, body: bytes) -> str:
    if name.lower().endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            members = [m for m in archive.namelist() if m.lower().endswith((".csv", ".txt"))]
            if len(members) != 1:
                raise ValueError("expected one rate file in the archive")
            body = archive.read(members[0])
    return body.decode("utf-8-sig", errors="strict") if body[:3] == b"\xef\xbb\xbf" else body.decode("latin-1")


def parse_sst(state: str, text: str, url: str, counties: dict, places: dict) -> Read:
    read = Read("sst", {state})
    fips = next(k for k, v in STATE_FIPS.items() if v == state)
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0].strip().isdigit():
            continue  # header or blank line
        if len(row) < 9:
            raise ValueError("rate file row has fewer than 9 fields")
        st, kind, code = row[0].strip().zfill(2), row[1].strip().zfill(2), row[2].strip()
        if st != fips:
            raise ValueError("rate file holds another state's rows")
        value = rate(row[4])  # interstate: what a remote seller's buyer in this state pays
        start, end = ymd(row[7]), ymd(row[8])
        if start is None:
            raise ValueError("rate row without a begin date")
        if kind == "45":
            read.rules.append(Rule(state, "state", None, None, value, start, end, "state", url))
        elif kind == "00":
            name = counties.get((st, code.zfill(3)))
            if name is None:
                read.skipped += 1
                continue
            read.rules.append(Rule(state, "county:" + code.zfill(3), name, None, value, start, end,
                                   f"local:county:{code.zfill(3)}", url))
        elif kind in CITY_TYPES:
            name = places.get((st, code.zfill(5)))
            if name is None:
                read.skipped += 1  # townships and other non-place codes have no name to match
                continue
            read.rules.append(Rule(state, "city:" + code.zfill(5), None, name, value, start, end,
                                   f"local:city:{code.zfill(5)}", url))
        else:
            read.skipped += 1  # special district: no county or city name to place it by
    if not any(r.code == "state" for r in read.rules):
        raise ValueError("rate file has no state rate")
    return read


class _Cells:
    """Minimal table reader for official HTML pages (stdlib only)."""

    def rows(self, page: str) -> list[list[str]]:
        out = []
        for tr in re.findall(r"<tr\b.*?</tr>", page, flags=re.S | re.I):
            cells = re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
            out.append([html.unescape(re.sub(r"<[^>]+>", " ", c)).strip() for c in cells])
        return [[" ".join(c.split()) for c in row] for row in out if row]


TX_COMPONENT = re.compile(r"^(?P<name>.*?)\s*(?P<code>\d{7})\s*(?P<rate>\.\d+)\s*(?P<total>\.\d+)?$")


TX_TEST_ROWS = re.compile(r"^(Error Tax|Unspecified)\b", re.I)


def _tx_ok(city: dict) -> bool:
    return TX_STATE_RATE + city["rate"] + sum((p[2] for p in city["parts"]), Decimal(0)) == city["total"]


def _tx_resolve(cities: list[dict], read: Read) -> list[dict]:
    """Put the Comptroller's own components back together where its table lists them oddly, and
    report every place that still does not add up to its total. Nothing here invents a rate: each
    fix only uses components and totals from the same table, and the total must match exactly."""
    county_rates: dict[str, set[tuple[str, str, Decimal]]] = {}
    for city in cities:
        for name, code, value in city["parts"]:
            if code and code.startswith("4") and re.search(r"\bCo\.?$", name):
                county_rates.setdefault(code[1:4], set()).add((name, code, value))
    out: list[dict] = []
    consumed: set[int] = set()
    for i, city in enumerate(cities):
        if i in consumed:
            continue
        label = f"{city['name']} ({city['code'] or 'no code'})"
        if TX_TEST_ROWS.match(city["name"]):
            read.notes.append(f"tx: {label}: the Comptroller's test or placeholder row, not a place")
            read.skipped += 1
            continue
        # The same component listed twice under one place.
        city["parts"] = list(dict.fromkeys(city["parts"]))
        following = cities[i + 1] if i + 1 < len(cities) else None
        if not _tx_ok(city) and following and following["code"] and following["code"][0] in "56" \
                and not following["parts"] and following["name"].split()[0] == city["name"].split()[0] \
                and _tx_ok({**city, "parts": city["parts"] + [(following["name"], following["code"], following["rate"])]}):
            # A district inside the city (Northlake Mun Dev Dist) printed as its own row.
            city["parts"].append((following["name"], following["code"], following["rate"]))
            consumed.add(i + 1)
            read.notes.append(f"tx: {label}: {following['name']} is the district inside it")
        if not _tx_ok(city) and not city["parts"] and following and following["parts"] \
                and TX_STATE_RATE + following["rate"] == following["total"] \
                and _tx_ok({**city, "parts": following["parts"]}):
            # Components printed under the next place in the list (Fort Davis's under Fruitvale).
            city["parts"], following["parts"] = following["parts"], []
            read.notes.append(f"tx: {label}: its components were listed under {following['name']}")
        if not _tx_ok(city) and city["parts"]:
            hint = city["county"]
            parts = [p for p in city["parts"]
                     if not (hint and re.search(r"\bCo\.?$", p[0]) and county_name(p[0]) != hint)]
            fits = [combo for n in range(len(parts) + 1) for combo in _combinations(parts, n)
                    if _tx_ok({**city, "parts": list(combo)})]
            if len(fits) == 1:
                other = [p[0] for p in city["parts"] if p not in parts]
                left = [p[0] for p in parts if p not in fits[0]]
                city["parts"] = list(fits[0])
                if other:
                    read.notes.append(f"tx: {label}: {', '.join(other)} listed under it is not its county ({hint})")
                if left:
                    read.skipped += 1  # the area the left-out part covers is not loaded
                    read.notes.append(f"tx: {label}: total fits without {', '.join(left)}"
                                      " (applies only in part of the area; needs an address)")
        if not _tx_ok(city) and city["code"] and city["code"].startswith("2") \
                and not any(p[1] and p[1].startswith("4") for p in city["parts"]):
            known = county_rates.get(city["code"][1:4], set())
            gap = city["total"] - TX_STATE_RATE - city["rate"] - sum((p[2] for p in city["parts"]), Decimal(0))
            if len(known) == 1 and next(iter(known))[2] == gap:
                part = next(iter(known))
                city["parts"].append(part)
                read.notes.append(f"tx: {label}: county part {part[0]} taken from its code ({city['code'][1:4]})")
        if city["code"] and not city["code"].startswith("2"):
            read.notes.append(f"tx: {label}: an area inside a special district, not a city; needs an address")
            read.skipped += 1
            continue
        if not _tx_ok(city):
            parts = ", ".join(f"{p[0]} {p[2]}" for p in city["parts"]) or "none listed"
            read.notes.append(f"tx: {label}: total {city['total']} does not equal 0.0625 + city {city['rate']}"
                              f" + components ({parts}); left out")
            read.skipped += 1
            continue
        out.append(city)
    return out


def _combinations(items: list, n: int) -> list[tuple]:
    from itertools import combinations
    return list(combinations(items, n))


def parse_tx(page: str, url: str, checked: date, minimum: int = 1000) -> Read:
    """City rows carry a local code, the city rate and the total; the rows after a city are the
    county, transit (MTA) and special district (SPD) parts that apply in it."""
    read = Read("tx", {"TX"})
    start = quarter_start(checked)
    cities: list[dict] = []
    for cells in _Cells().rows(page):
        if len(cells) < 4 or cells[0] == "Name":
            continue
        coded = bool(re.fullmatch(r"\d{7}", cells[1]))
        if not coded and not (cells[1] == cells[2] == "" and cells[3]):
            continue
        # A row without a code but with a total is a place with no city tax (an unincorporated
        # community); the rows after it are the county and district parts that apply there.
        name, code = cells[0], cells[1] or None
        local = rate(cells[2]) if cells[2] else Decimal(0)
        total = rate(cells[3]) if cells[3] else None
        if total is not None:
            county = None
            # "Abbott (Hill Co)"; "Corral City (Denton Co) - formerly Draper" keeps only its name.
            hint = re.search(r"\(([^)]*?)\s+Co\.?\)", name)
            if hint:
                county, name = county_name(hint.group(1)), name[:hint.start()].strip()
            cities.append({"name": name, "county": county, "code": code, "rate": local, "total": total, "parts": []})
        elif cities:
            cities[-1]["parts"].append((name, code, local))
    cities = _tx_resolve(cities, read)
    seen_counties: set[str] = set()
    for city in cities:
        parts = city["parts"]
        county = city["county"]
        for name, code, value in parts:
            if re.search(r"\bCo\.?$", name):
                county = county or county_name(name)
                if code not in seen_counties:
                    seen_counties.add(code)
                    read.rules.append(Rule("TX", "county:" + code, county_name(name), None, value, start, None,
                                           f"local:{code}", url))
        if city["code"]:
            read.rules.append(Rule("TX", f"city:{city['code']}:{county or ''}", county if city["county"] else None,
                                   city["name"], city["rate"], start, None, f"local:{city['code']}", url))
        for name, code, value in parts:
            if not re.search(r"\bCo\.?$", name):
                read.rules.append(Rule("TX", f"district:{code}:{city['name']}:{county or ''}",
                                       county if city["county"] else None, city["name"], value, start, None,
                                       f"local:{code}", url))
    if len(cities) < minimum:
        raise ValueError("Texas city table looks incomplete")
    return read


CA_FILE = re.compile(r"SalesTaxRates(\d{1,2})-(\d{1,2})-(\d{2})\.xlsx", re.I)


def ca_files(page: str) -> dict[date, str]:
    found = {}
    for match in CA_FILE.finditer(page):
        month, day, year = int(match.group(1)), int(match.group(2)), 2000 + int(match.group(3))
        found[date(year, month, day)] = "https://cdtfa.ca.gov/taxes-and-fees/" + match.group(0)
    return dict(sorted(found.items()))


def parse_ca(rows: Iterable[Iterable[Any]], url: str, start: date, minimum: tuple[int, int] = (50, 400)) -> Read:
    """Each row is a location's total rate. The county's unincorporated rate less 7.25% is the
    county part; a city's total less its county's unincorporated rate is the city part."""
    read = Read("ca", {"CA"})
    header, data = None, []
    for row in rows:
        cells = ["" if c is None else str(c).strip() for c in row]
        lowered = [c.lower() for c in cells]
        if header is None:
            if "location" in lowered and "rate" in lowered and "county" in lowered:
                header = {name: lowered.index(name) for name in ("location", "rate", "county")}
                header["type"] = lowered.index("type") if "type" in lowered else None
            continue
        if not any(cells):
            continue
        data.append(cells)
    if header is None:
        raise ValueError("California rate workbook has no Location/Rate/County header")
    totals: dict[str, Decimal] = {}
    places: list[tuple[str, str, Decimal]] = []
    for cells in data:
        location, county = cells[header["location"]], county_name(cells[header["county"]])
        try:
            value = rate(cells[header["rate"]])
        except ValueError:
            read.skipped += 1
            continue
        kind = cells[header["type"]].lower() if header["type"] is not None else ""
        if "unincorporated" in location.lower() or "unincorporated" in kind or "county" == kind:
            totals[county] = value
        else:
            places.append((place_name(re.sub(r"\s*\*+$", "", location)), county, value))
    for county, total in sorted(totals.items()):
        if total < CA_STATE_RATE:
            read.skipped += 1
            continue
        read.rules.append(Rule("CA", "county:" + county, county, None, total - CA_STATE_RATE, start, None,
                               "local:county:" + county, url))
    for city, county, total in places:
        base = totals.get(county)
        if base is None or total < base:
            read.skipped += 1
            continue
        if total > base:
            read.rules.append(Rule("CA", f"city:{county}:{city}", county, city, total - base, start, None,
                                   f"local:city:{county}:{city}", url))
    if len(totals) < minimum[0] or len(places) < minimum[1]:
        raise ValueError("California rate workbook looks incomplete")
    return read


def quarter_start(day: date) -> date:
    return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)


# ---------- fetching ----------

async def fetch(client: httpx.AsyncClient, url: str) -> bytes:
    async with client.stream("GET", url, headers={"User-Agent": USER_AGENT}) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > MAX_BYTES:
                raise ValueError("file too large")
    return bytes(body)


async def read_sst(client: httpx.AsyncClient, only: set[str] | None = None) -> list[Read]:
    index = (await fetch(client, SST_INDEX)).decode("latin-1")
    files = sst_files(index)
    if len(files) < 15:
        raise ValueError("SST rate file listing looks incomplete")
    counties = parse_census_counties((await fetch(client, CENSUS_COUNTIES)).decode("latin-1"))
    places = parse_census_places((await fetch(client, CENSUS_PLACES)).decode("latin-1"))
    reads = []
    for state, url in files.items():
        if only and state not in only:
            continue
        try:
            reads.append(parse_sst(state, sst_text(url, await fetch(client, url)), url, counties, places))
        except Exception as error:  # one state's bad file never blocks the others
            failed = Read("sst", {state})
            failed.notes.append(f"failed: {type(error).__name__}: {str(error)[:200]}")
            reads.append(failed)
    return reads


async def read_tx(client: httpx.AsyncClient, today: date) -> list[Read]:
    return [parse_tx((await fetch(client, TX_CITIES)).decode("utf-8", errors="replace"), TX_CITIES, today)]


async def read_ca(client: httpx.AsyncClient, today: date) -> list[Read]:
    import openpyxl
    files = ca_files((await fetch(client, CA_RATES)).decode("utf-8", errors="replace"))
    if not files:
        raise ValueError("no California rate workbook linked")
    reads = []
    for start, url in files.items():
        book = openpyxl.load_workbook(io.BytesIO(await fetch(client, url)), read_only=True, data_only=True)
        rows = [row for sheet in book.worksheets for row in sheet.iter_rows(values_only=True)]
        reads.append(parse_ca(rows, url, start))
    return reads


SOURCES = {"sst": read_sst, "tx": read_tx, "ca": read_ca}


def coverage() -> dict[str, list[str]]:
    """Which states' local rates Tervory loads, and which still have statewide rates only."""
    sst = {"AR", "GA", "IN", "IA", "KS", "KY", "MI", "MN", "NC", "ND", "NE", "NJ", "NV", "OH", "OK", "RI", "SD", "TN",
           "UT", "VT", "WA", "WI", "WV", "WY"}
    loaded = sst | {"TX", "CA"}
    return {"local_rates_loaded": sorted(loaded), "statewide_only": sorted(LOCAL_TAX_STATES - loaded)}


# ---------- writing dated rule versions ----------

def rule_id(source: str, rule: Rule) -> str:
    code = re.sub(r"[^a-z0-9]+", "-", rule.code.lower()).strip("-")
    return f"{rule.state.lower()}-{source}-{code}-{rule.start:%Y%m%d}"[:200]


async def apply(conn: Any, read: Read, checked: date) -> dict[str, int]:
    """Write one source's rules for its states as dated versions. Returns counts."""
    added = closed = corrected = 0
    present: set[str] = set()
    states = [r for r in read.rules if r.code == "state"]
    if states and all(r.rate == 0 for r in states):
        # Nevada's file puts 0 against the state and each county's full combined rate (state
        # share included). Keep only the local part over the statewide rate already in force.
        (state,) = {r.state for r in states}
        floor = await conn.fetchval(
            "SELECT rate FROM tank.tax_rules WHERE id=$1 AND (end_date IS NULL OR end_date>=$2)",
            state.lower() + "-state-2026", checked)
        if floor is None:
            raise ValueError("local rates include the state rate, but no statewide rate is in force")
        kept = []
        for rule in read.rules:
            if rule.code == "state":
                continue
            if rule.rate < floor:
                if rule.end is None or rule.end >= checked:
                    read.skipped += 1
                continue
            kept.append(replace(rule, rate=rule.rate - Decimal(floor)))
        read.rules = kept
        read.notes.append(f"local rates include the state rate; {floor} taken off each")
    async with conn.transaction():
        for rule in read.rules:
            if rule.end is not None and rule.end < rule.start:
                continue
            ident = rule_id(read.source, rule)
            present.add(ident)
            row = await conn.fetchrow("SELECT rate,end_date FROM tank.tax_rules WHERE id=$1", ident)
            if row is not None:
                if Decimal(row["rate"]) != rule.rate or row["end_date"] != rule.end:
                    await conn.execute("UPDATE tank.tax_rules SET rate=$2,end_date=$3,source_url=$4,source_date=$5"
                                       " WHERE id=$1", ident, rule.rate, rule.end, rule.source_url, checked)
                    corrected += 1
                continue
            if rule.code == "state":
                # The statewide rate may already be in force from another official page (schema.sql).
                current = await conn.fetchrow(
                    "SELECT id,rate,start_date FROM tank.tax_rules WHERE country='US' AND state=$1 AND county IS NULL"
                    " AND city IS NULL AND class_code IS NULL AND target='product' AND tax_type='sales' AND id<>$2"
                    " AND (end_date IS NULL OR end_date>=$3) AND ($4::date IS NULL OR start_date<=$4)"
                    " ORDER BY start_date DESC LIMIT 1",
                    rule.state, ident, rule.start, rule.end)
                if current is not None and Decimal(current["rate"]) == rule.rate:
                    present.add(current["id"])
                    continue
                if current is not None and current["start_date"] >= rule.start:
                    # Two official sources disagree over the same days: never charge both. Keep the
                    # rate in force and report it for the founder to check.
                    read.notes.append(f"state rate differs from {current['id']}")
                    read.skipped += 1
                    continue
                if current is not None:
                    await conn.execute("UPDATE tank.tax_rules SET end_date=$2 WHERE id=$1", current["id"],
                                       rule.start - timedelta(days=1))
                    closed += 1
            prefix = ident[: ident.rfind("-") + 1]
            pattern = prefix.replace("_", r"\_") + "%"
            # Same rate as the open version (a table re-read next quarter): nothing changed.
            same = await conn.fetchval(
                "SELECT id FROM tank.tax_rules WHERE id LIKE $1 AND rate=$2 AND start_date<=$3"
                " AND (end_date IS NULL OR end_date>=$3) AND end_date IS NOT DISTINCT FROM $4 LIMIT 1",
                pattern, rule.rate, rule.start, rule.end)
            if same is not None:
                present.add(same)
                continue
            # The newer version ends the open older version of the same jurisdiction.
            closed += int((await conn.execute(
                "UPDATE tank.tax_rules SET end_date=$3 WHERE id LIKE $1 AND id<>$2 AND start_date<$4"
                " AND (end_date IS NULL OR end_date>=$4)",
                pattern, ident, rule.start - timedelta(days=1), rule.start)).split()[-1])
            await conn.execute(
                "INSERT INTO tank.tax_rules(id,country,state,county,city,target,tax_type,basis,rate,payer,start_date,"
                "end_date,form_code,frequency,portal,form_line,source_url,source_date) VALUES"
                "($1,'US',$2,$3,$4,'product','sales','net',$5,$6,$7,$8,$9,'assigned',$10,$11,$12,$13)",
                ident, rule.state, rule.county, rule.city, rule.rate,
                "retailer" if rule.state in {"AZ", "HI", "NM"} else "buyer", rule.start, rule.end,
                rule.state + "-SUT", portal(rule.state), rule.form_line, rule.source_url, checked)
            added += 1
        if read.rules:
            # A jurisdiction missing from a complete file no longer taxes: end its open version.
            for state in read.states:
                closed += int((await conn.execute(
                    "UPDATE tank.tax_rules SET end_date=$3 WHERE id LIKE $1 AND end_date IS NULL"
                    " AND NOT (id = ANY($2::text[])) AND start_date<=$3",
                    f"{state.lower()}-{read.source}-%", list(present), checked)).split()[-1])
    return {"added": added, "closed": closed, "corrected": corrected, "skipped": read.skipped}


def portal(state: str) -> str:
    return PORTALS.get(state, "")


# Where each state's return is filed. Taken from the statewide rule's official source host.
PORTALS: dict[str, str] = {}


async def load_portals(conn: Any) -> None:
    rows = await conn.fetch("SELECT state,portal FROM tank.tax_rules WHERE id LIKE '%-state-2026'")
    PORTALS.update({r["state"]: r["portal"] for r in rows})


# ---------- the job ----------

async def run_source(pool: Any, name: str, today: date | None = None,
                     client: httpx.AsyncClient | None = None) -> list[dict[str, Any]]:
    today = today or datetime.now(UTC).date()
    own = client is None
    client = client or httpx.AsyncClient(timeout=120, follow_redirects=True)
    results = []
    try:
        try:
            reads = await (SOURCES[name](client) if name == "sst" else SOURCES[name](client, today))
        except Exception as error:
            reads = [Read(name, set())]
            reads[0].notes.append(f"failed: {type(error).__name__}: {str(error)[:200]}")
        async with pool.acquire() as conn:
            await load_portals(conn)
            for read in reads:
                failed = next((n for n in read.notes if n.startswith("failed")), None)
                counts = {"added": 0, "closed": 0, "corrected": 0, "skipped": read.skipped}
                if failed is None:
                    try:
                        counts = await apply(conn, read, today)
                    except Exception as error:
                        failed = f"failed: {type(error).__name__}: {str(error)[:200]}"
                url = read.rules[0].source_url if read.rules else None
                await conn.execute(
                    "INSERT INTO tank.sales_rate_refresh_runs(source,states,status,url,added,closed,corrected,skipped,detail)"
                    " VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                    name, sorted(read.states), "failed" if failed else "ok", url, counts["added"], counts["closed"],
                    counts["corrected"], counts["skipped"], failed)
                results.append({"source": name, "states": sorted(read.states), "status": "failed" if failed else "ok",
                                **counts, "detail": failed})
    finally:
        if own:
            await client.aclose()
    return results


def due(last_ok: datetime | None, now: datetime) -> bool:
    if last_ok is None:
        return True
    today = now.date()
    start = quarter_start(today)
    if last_ok.date() < start:
        return True
    posting = date(start.year, start.month + 2, 10)  # next quarter's files are posted by then
    return today >= posting and last_ok.date() < posting


async def refresh_due(pool: Any) -> list[dict[str, Any]]:
    now = datetime.now(UTC)
    results = []
    for name in SOURCES:
        async with pool.acquire() as conn:
            last = await conn.fetchval("SELECT max(finished_at) FROM tank.sales_rate_refresh_runs WHERE source=$1 AND status='ok'",
                                       name)
        if due(last, now):
            results += await run_source(pool, name)
    return results


async def loop(tank: Any) -> None:
    if not on():
        return
    while True:
        try:
            await refresh_due(getattr(tank, "admin_pool", tank.pool)())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Tax rate refresh unavailable; retrying")
        await asyncio.sleep(CHECK_EVERY_S)


# ---------- founder routes ----------

async def _founder(x_tank_key: str = Header(default=""), x_tervory_admin: str = Header(default="")) -> None:
    from admin import require_admin
    await require_admin(x_tank_key, x_tervory_admin)


router = APIRouter(prefix="/v1/admin/tax", include_in_schema=False, dependencies=[Depends(_founder)])


def _pool() -> Any:
    from main import admin_pool
    return admin_pool()


@router.get("/refresh")
async def refresh_status() -> dict[str, Any]:
    async with _pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT DISTINCT ON (source, states) source,states,status,url,added,closed,corrected,skipped,detail,finished_at"
            " FROM tank.sales_rate_refresh_runs ORDER BY source,states,finished_at DESC")
    return {"runs": [dict(r) for r in rows], **coverage()}


@router.post("/refresh")
async def refresh_now(source: str | None = None) -> dict[str, Any]:
    if source is not None and source not in SOURCES:
        raise HTTPException(422, "unknown source")
    results = []
    for name in ([source] if source else list(SOURCES)):
        results += await run_source(_pool(), name)
    return {"runs": results}


if __name__ == "__main__":
    # CI live check (tax-sources workflow): read every official source and print counts. Writes nothing.
    import json
    import sys

    async def check() -> int:
        today = datetime.now(UTC).date()
        bad = 0
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
            for name, reader in SOURCES.items():
                try:
                    reads = await (reader(client) if name == "sst" else reader(client, today))
                except Exception as error:
                    print(json.dumps({"source": name, "failed": f"{type(error).__name__}: {error}"}))
                    bad += 1
                    continue
                for read in reads:
                    failed = [n for n in read.notes if n.startswith("failed")]
                    bad += bool(failed)
                    print(json.dumps({"source": name, "states": sorted(read.states), "rules": len(read.rules),
                                      "counties": sum(1 for r in read.rules if r.county and not r.city),
                                      "cities": sum(1 for r in read.rules if r.city), "skipped": read.skipped,
                                      "notes": read.notes,
                                      "sample": [[r.code, r.county, r.city, str(r.rate), str(r.start)]
                                                 for r in read.rules[:3]]}))
        return 1 if bad else 0

    sys.exit(asyncio.run(check()))
