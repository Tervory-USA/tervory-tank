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
- ny: Publication 718 (combined rate and reporting code per county and city).
- fl: form DR-15DSS (each county's discretionary sales surtax for the calendar year).
- il: the Department of Revenue's county/municipality rate file (ordmache, fixed width).
- az: ADOR's TPT rate table, business code 605 (marketplace facilitated or remote retail sales).
- la: the Remote Sellers Commission's domicile rate listing (parish and city rates).
- sc: SCDOR's county rate table; va: Virginia Tax's locality rate workbook.
- hi: the county surcharge page; pa: the Department of Revenue's statement of the Allegheny and
  Philadelphia local taxes; al: the Simplified Sellers Use Tax flat rate.
- ak: the Alaska Remote Seller Sales Tax Commission's member rate sheet.
- mo: the Department of Revenue's quarterly rate table workbook (use tax rates, which remote
  sellers collect).
- nm: the Taxation and Revenue Department's gross receipts location layer (its own map service,
  published each January and July), behind its location code and rate map.
NOT_LOADED says, for each remaining state, why no official source can be read.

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
import unicodedata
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
# States with any local sales tax. Those not covered by a source above say local_rates_not_included;
# coverage() lists them, with NOT_LOADED's reason, for the founder and the skill.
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
    item_cap: Decimal | None = None   # highest taxable amount of one item (Florida surtax)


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
                    read.notes.append(f"tx: {label}: total fits without {', '.join(left)}, left out (it covers only"
                                      " part of the area, which needs an address, or is listed in error)")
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


# ---------- more states (each from its own tax agency's published file or page) ----------

def match_county(name: str, known: Iterable[str]) -> str | None:
    """Spell a county the Census way ('DE KALB' -> 'DeKalb'), so ship-to counties match."""
    def plain(text: str) -> str:
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        return re.sub(r"[^a-z]", "", text.lower().replace("saint", "st"))
    key = plain(county_name(name) or "")
    for census in known:
        if plain(census) == key:
            return census
    return None


def state_counties(counties: dict[tuple[str, str], str], state: str) -> list[str]:
    fips = next(k for k, v in STATE_FIPS.items() if v == state)
    return [name for (st, _), name in counties.items() if st == fips]


FRACTIONS = {"½": "0.5", "¼": "0.25", "¾": "0.75", "⅛": "0.125", "⅜": "0.375", "⅝": "0.625", "⅞": "0.875"}


def _percent(text: str) -> Decimal:
    text = text.strip()
    whole, frac = re.fullmatch(r"(\d*)\s*([½¼¾⅛⅜⅝⅞]?)", text).groups()
    return (Decimal(whole or 0) + Decimal(FRACTIONS.get(frac, "0"))) / 100


NY_PUB = "https://www.tax.ny.gov/pdf/publications/sales/pub718.pdf"
NY_STATE_RATE = Decimal("0.04")
NY_CITY_COUNTIES = ("Bronx", "Kings", "New York", "Queens", "Richmond")
NY_LINE = re.compile(r"^\s*\*?\s*(?P<name>[A-Z][A-Za-z.' ]+?)(?:\s*\((?P<city>city)\))?(?:\s*[–-]\s*except)?"
                     r"\s+(?P<rate>\d+\s*[½¼¾⅛⅜⅝⅞]?)\s+(?P<code>\d{4})\s*$")


def parse_ny(text: str, url: str, checked: date, minimum: int = 55) -> Read:
    """Publication 718 lists each county's combined rate with its reporting code; a city with its
    own rate is listed under its county. The city part is its rate over the county's."""
    read = Read("ny", {"NY"})
    start = quarter_start(checked)
    county, county_total, counties = None, None, 0
    for line in text.replace("\t", " ").splitlines():
        found = NY_LINE.match(line)
        if not found or found["name"].startswith("New York State"):
            continue
        total = _percent(found["rate"])
        name = " ".join(found["name"].split())
        if found["city"]:
            if county is None or total < county_total:
                read.skipped += 1
                continue
            read.rules.append(Rule("NY", f"city:{found['code']}", county, name, total - county_total, start, None,
                                   f"local:{found['code']}", url))
            continue
        county, county_total = name, total
        counties += 1
        targets = NY_CITY_COUNTIES if name == "New York City" else (name,)
        for each in targets:
            read.rules.append(Rule("NY", f"county:{found['code']}:{each}", each, None, total - NY_STATE_RATE, start,
                                   None, f"local:{found['code']}", url))
    if counties < minimum:
        raise ValueError("New York rate list looks incomplete")
    return read


FL_FILE = "https://floridarevenue.com/Forms_library/current/dr15dss_{yy}.pdf"
FL_LINE = re.compile(r"^(?P<county>[A-Z][A-Za-z.\- ]+?)\s+(?P<rate>\d*\.?\d+%|None)(?:\s|$)")


def parse_fl(text: str, url: str, year: int, minimum: int = 60, known_counties: Iterable[str] | None = None) -> Read:
    """DR-15DSS lists each county's total discretionary sales surtax for one calendar year."""
    read = Read("fl", {"FL"})
    if f"Calendar Year {year}" not in text:
        raise ValueError(f"surtax table is not for {year}")
    seen, counted = 0, set()
    for line in text.splitlines():
        found = FL_LINE.match(line.strip())
        if not found or found["county"].strip() in {"Total", "County"}:
            continue
        county = county_name(found["county"].strip())
        if known_counties is not None:
            county = match_county(county, known_counties)
            if county is None:
                read.notes.append(f"fl: not a county: {line.strip()[:80]}")
                continue
        if county in counted:
            read.notes.append(f"fl: {county} listed twice; first kept: {line.strip()[:80]}")
            continue
        counted.add(county)
        seen += 1
        if found["rate"] == "None":
            continue
        read.rules.append(Rule("FL", "county:" + county, county, None, rate(found["rate"]), date(year, 1, 1),
                               date(year, 12, 31), "local:county:" + county, url, FL_SURTAX_CAP))
    if seen < minimum:
        raise ValueError("Florida surtax table looks incomplete")
    read.notes.append("Florida surtax applies to the first $5,000 of each single item (item_cap); the rest of an"
                      " item over that pays state tax only")
    return read


# s. 212.054(2)(b)1., Florida Statutes: the surtax applies only to the first $5,000 of the sales amount of any
# single item; DR-15DSS repeats it. The ledger caps each item's taxable amount at this figure.
FL_SURTAX_CAP = Decimal("5000")

IL_FILE = ("https://tax.illinois.gov/content/dam/soi/en/web/tax/research/taxrates/documents/salestaxrates/"
           "ordmache-current.txt")
IL_STATE_RATE = Decimal("0.0625")


def _il_periods(line: str) -> list[tuple[date, date | None, Decimal | None]]:
    """(start, end, general merchandise rate on receipts) for the current and prior rate."""
    def gm(at: int) -> Decimal | None:
        high, low = line[at:at + 5], line[at + 10:at + 15]
        return Decimal(int(high)) / 100000 if high == low and high.isdigit() else None
    out = [(ymd(line[61:69]), None, gm(69))]
    if line[132:140].strip():
        out.append((ymd(line[132:140]), ymd(line[140:148]), gm(148)))
    return [p for p in out if p[0] is not None]


def parse_il(text: str, url: str, checked: date, known_counties: Iterable[str], minimum: int = 1000) -> Read:
    """Illinois' jurisdiction rate file (one fixed-width row per location: ID, name, county, then the
    current and prior Retailers' Occupation Tax rates). Remote retailers collect the receipts rate at
    the buyer's location. A county's unincorporated rate less 6.25% is its part; a city's rate less
    its county's unincorporated rate is the city part."""
    read = Read("il", {"IL"})
    known = list(known_counties)
    rows = []
    for line in text.splitlines():
        if len(line) < 132 or not re.match(r"\d{3}-\d{4}-\d", line):
            continue
        rows.append((line[:10], line[10:35].strip(), line[35:60].strip(), line[60] == "Y", _il_periods(line)))
    if len(rows) < minimum:
        raise ValueError("Illinois rate file looks incomplete")

    def at(periods, day):
        for start, end, value in periods:
            if start <= day and (end is None or end >= day):
                return start, value
        return None, None

    from collections import Counter
    why: Counter[str] = Counter()
    days = sorted({checked} | {p[0] for r in rows for p in r[4] if p[0] > checked})
    for day in days:
        county_rate: dict[str, tuple[date, Decimal]] = {}
        for code, name, county, override, periods in rows:
            if code[4:8] == "5000" or name == f"{county} COUNTY":
                start, value = at(periods, day)
                if value is not None:
                    county_rate[county] = (start, value)
        for code, name, county, override, periods in rows:
            start, value = at(periods, day)
            census = match_county(county, known)
            if value is None or override or census is None:
                if day == checked:
                    read.skipped += 1
                    why["rates vary by address in the location" if override else
                        "no single general merchandise rate" if value is None else
                        f"county {county or '(blank)'} not found"] += 1
                continue
            if code[4:8] == "5000" or name == f"{county} COUNTY":
                read.rules.append(Rule("IL", "county:" + code, census, None, value - IL_STATE_RATE, start, None,
                                       "local:" + code, url))
                continue
            base = county_rate.get(county)
            if base is None or value < base[1]:
                if day == checked:
                    read.skipped += 1
                    why["no county rate" if base is None else "below the county's unincorporated rate"] += 1
                continue
            read.rules.append(Rule("IL", f"city:{code}", census, name.title(), value - base[1], max(start, base[0]),
                                   None, "local:" + code, url))
    read.rules = list(dict.fromkeys(read.rules))
    read.notes += [f"il: {count} locations left out: {reason}" for reason, count in why.most_common()]
    return read


LA_FILE = "https://remotesellers.louisiana.gov/Documents/Domicile Rate Listing 08-25-25.xlsx"
LA_DOCUMENTS = "https://remotesellers.louisiana.gov/Document"
LA_AREA_WORDS = re.compile(r"\b(district|dist|edd|dd|tif|ward|area|areas|annex\w*|within|outside|parish|hosp|fire|"
                           r"school|mall|corridor|common|sales|zone|opportunity|economic|development|only|law)\b",
                           re.I)


def la_city(name: str) -> str | None:
    """'City of Crowley', 'Town of Iota', 'Eunice city limits in Acadia Parish', 'Shreveport inside Bossier
    Parish' and plain 'Church Point' name a city; districts, wards and annexed areas need an address."""
    text = re.sub(r"\s*\([^)]*\)", "", name).strip()
    found = (re.match(r"^(?:city|town|village) of\s+(.+?)(?:\s+in\s+.+parish)?$", text, re.I)
             or re.match(r"^(.+?)\s+city limits in\s+.+$", text, re.I)
             or re.match(r"^(.+?)\s+inside\s+.+parish$", text, re.I))
    city = found.group(1) if found else text
    if LA_AREA_WORDS.search(city) or not re.fullmatch(r"[A-Za-z.' -]{2,40}", city):
        return None
    return city.title() if city.isupper() else city


LA_PARISH = re.compile(r"^(?:Unincorporated|Balance of)\s+(?P<name>.+?)\s*$")


def parse_la(rows: Iterable[Iterable[Any]], url: str, start: date, known_counties: Iterable[str],
             minimum: int = 200) -> Read:
    """The Remote Sellers Commission's domicile listing: each parish's local rate by area. The
    unincorporated (balance of parish) rate is the parish part; a city's rate over it is the city
    part. Areas named by road, district or 'outside' a town need an address and are counted."""
    read = Read("la", {"LA"})
    known = list(known_counties)
    header, areas, jurisdiction = None, [], {}
    for row in rows:
        cells = list(row)
        if header is None:
            if cells and cells[0] == "Jurisdiction Code":
                header = {str(c).strip(): i for i, c in enumerate(cells) if c}
            continue
        if not cells or cells[header["Jurisdiction Name"]] in (None, "Louisiana State"):
            continue
        areas.append((str(cells[header["Jurisdiction Name"]]).strip(), str(cells[header["Domicile Code"]]),
                      " ".join(str(cells[header["Domicile Name"]]).split()), rate(cells[header["Tax Rate"]])))
        jurisdiction.setdefault(areas[-1][0], str(cells[header["Jurisdiction Code"]]))
    if header is None or len(areas) < minimum:
        raise ValueError("Louisiana domicile listing looks incomplete")
    parish_rate: dict[str, Decimal] = {}
    for parish, code, name, value in areas:
        found = LA_PARISH.match(name)
        census = match_county(parish, known)
        whole = code == jurisdiction.get(parish)
        if census and (whole or (found and match_county(found["name"], known) == census)):
            parish_rate[parish] = value
            read.rules.append(Rule("LA", "parish:" + code, census, None, value, start, None, "local:" + code, url))
    left: list[str] = []
    done: set[tuple[str, str]] = set()
    jurisdiction_rows = {p for p, c, _, _ in areas if c == jurisdiction.get(p)} | set(parish_rate)
    for parish, code, name, value in areas:
        if code == jurisdiction.get(parish) or LA_PARISH.match(name):
            continue
        census = match_county(parish, known)
        # A parish with no parish-wide row: the city's whole local rate is its own part.
        base = parish_rate.get(parish, Decimal(0) if parish not in jurisdiction_rows else None)
        city = la_city(name)
        if not city or census is None or base is None or value < base or (census, city) in done:
            read.skipped += 1
            left.append(f"{parish}: {name}")
            continue
        done.add((census, city))
        read.rules.append(Rule("LA", f"city:{code}", census, city.strip(), value - base, start, None,
                               "local:" + code, url))
    if left:
        read.notes.append(f"la: {len(left)} areas need an address or have no parish-wide rate, e.g. "
                          + "; ".join(left[:60]))
    return read


SC_PAGE = "https://dor.sc.gov/tax/sales-and-use"
SC_STATE_RATE = Decimal("0.06")


def _us_date(text: str) -> date:
    month, day, year = (int(x) for x in text.split("/"))
    return date(2000 + year if year < 100 else year, month, day)


def parse_sc(page: str, url: str, minimum: int = 46) -> Read:
    """SCDOR's table of each county's total rate by period (state 6% plus local)."""
    read = Read("sc", {"SC"})
    rows = _Cells().rows(page)
    header = next((r for r in rows if any("& after" in c for c in r)), None)
    if header is None:
        raise ValueError("no South Carolina rate table")
    periods = []
    for cell in header:
        after = re.fullmatch(r"(\d+/\d+/\d+) & after", cell)
        span = re.fullmatch(r"(\d+/\d+/\d+) - (\d+/\d+/\d+)", cell)
        periods.append((_us_date(after[1]), None) if after else (_us_date(span[1]), _us_date(span[2])) if span
                       else None)
    counties = 0
    for row in rows[rows.index(header) + 1:]:
        if len(row) != len(header) or not row[0] or not re.match(r"[A-Z]", row[0]):
            continue
        counties += 1
        county = county_name(row[0])
        for cell, period in zip(row, periods):
            if period is None or not cell.endswith("%"):
                continue
            local = rate(cell) - SC_STATE_RATE
            if local > 0:
                read.rules.append(Rule("SC", "county:" + county, county, None, local, period[0], period[1],
                                       "local:county:" + county, url))
    if counties < minimum:
        raise ValueError("South Carolina rate table looks incomplete")
    return read


VA_FILE = "https://www.tax.virginia.gov/sites/default/files/inline-files/sales-tax-rates.xlsx"
VA_BASE_RATE = Decimal("0.053")  # 4.3% state + 1% local everywhere (the statewide rule)


def parse_va(rows: Iterable[Iterable[Any]], url: str, start: date, minimum: int = 130) -> Read:
    """Virginia Tax's locality table: each county's and independent city's total general rate. The
    regional and local option taxes over the statewide 5.3% are the local part."""
    read = Read("va", {"VA"})
    header, seen = None, 0
    for row in rows:
        cells = list(row)
        if header is None:
            if "Locality Name" in cells:
                header = {str(c).strip(): i for i, c in enumerate(cells) if c}
            continue
        name, total = cells[header["Locality Name"]], cells[header["Total General Sales Tax"]]
        code = cells[header["County or City Code (FIPS)"]]
        if not name or total is None:
            continue
        seen += 1
        local = rate(total) - VA_BASE_RATE
        if local <= 0:
            continue
        name = " ".join(str(name).split())
        if re.search(r"\bcounty$", name, re.I):
            county = county_name(name)
            read.rules.append(Rule("VA", f"county:{code}", county, None, local, start, None, f"local:{code}", url))
        else:
            city = re.sub(r"\s+city$", "", name, flags=re.I)
            read.rules.append(Rule("VA", f"city:{code}", None, city, local, start, None, f"local:{code}", url))
    if seen < minimum:
        raise ValueError("Virginia locality table looks incomplete")
    return read


HI_PAGE = "https://tax.hawaii.gov/geninfo/countysurcharge/"
HI_SPAN = re.compile(r"([\d.]+)% (?:is effective )?from (\w+ \d+, \d{4}) (?:to|–|-) (\w+ \d+, \d{4})")


def parse_hi(page: str, url: str) -> Read:
    """Hawaii's county surcharge page: each county's surcharge rate and the dates it runs."""
    read = Read("hi", {"HI"})
    text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))
    text = text.split("Maximum Pass-On Rates")[0]
    parts = re.split(r"(City and County of Honolulu|County of Kauai|County of Hawaii|County of Maui):", text)
    for label, body in zip(parts[1::2], parts[2::2]):
        county = label.split()[-1]
        for value, begin, end in HI_SPAN.findall(body):
            read.rules.append(Rule("HI", "county:" + county, county, None, rate(value + "%"),
                                   datetime.strptime(begin, "%B %d, %Y").date(),
                                   datetime.strptime(end, "%B %d, %Y").date(), "local:county:" + county, url))
    if len({r.county for r in read.rules}) < 4:
        raise ValueError("Hawaii county surcharge page looks changed")
    return read


PA_PAGE = ("https://www.pa.gov/agencies/revenue/resources/tax-types-and-information/"
           "sales-use-and-hotel-occupancy-tax")


def parse_pa(page: str, url: str, checked: date) -> Read:
    """The Department of Revenue's statement of Pennsylvania's two local sales taxes."""
    read = Read("pa", {"PA"})
    text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))
    found = re.search(r"(\d+) percent local tax is added to purchases made in Allegheny County, and (\d+) percent"
                      r" local tax is added to purchases made in Philadelphia", text)
    if not found:
        raise ValueError("Pennsylvania local tax statement not found")
    start = quarter_start(checked)
    for county, value in (("Allegheny", found[1]), ("Philadelphia", found[2])):
        read.rules.append(Rule("PA", "county:" + county, county, None, rate(value + "%"), start, None,
                               "local:county:" + county, url))
    return read


AL_SSUT = "https://www.revenue.alabama.gov/sales-use/simplified-sellers-use-tax-ssut/"
AL_STATE_RATE = Decimal("0.04")


def parse_al(page: str, url: str, checked: date) -> Read:
    """Alabama's Simplified Sellers Use Tax: an eligible remote seller collects one flat rate on every
    sale into Alabama in place of each city's and county's rate. Its local part is that flat rate
    over the 4% state rate."""
    read = Read("al", {"AL"})
    text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))
    found = re.search(r"remit a flat (\d+(?:\.\d+)?) percent sellers use tax on all sales made into Alabama", text)
    if not found:
        raise ValueError("Alabama SSUT rate statement not found")
    read.rules.append(Rule("AL", "ssut", None, None, rate(found[1] + "%") - AL_STATE_RATE, quarter_start(checked),
                           None, "local:ssut", url))
    read.notes.append("Alabama: flat Simplified Sellers Use Tax rate; the seller must be enrolled in SSUT")
    return read


AZ_TABLE = "https://azdor.gov/business/transaction-privilege-tax/tax-rate-table"
AZ_FILE = re.compile(r"TPT_RATETABLE_ALL_(\d{2})(\d{2})(\d{4})\.csv")
AZ_STATE_RATE = Decimal("0.056")
AZ_REMOTE = "605"  # marketplace facilitated or remote retail sales


def parse_az(text: str, url: str, minimum: int = 80) -> Read:
    """ADOR's rate table, remote retail business code 605. A three-letter region is a county (its rate
    includes the 5.6% state rate); a two-letter region is a city (its own rate). Tribal areas and
    special districts need an address and are counted."""
    read = Read("az", {"AZ"})
    for row in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
        if row.get("BusinessCode") != AZ_REMOTE:
            continue
        code, name = row["RegionCode"].strip(), " ".join(row["RegionName"].split())
        start = datetime.strptime(row["RateStartDate"].split()[0], "%m/%d/%Y").date()
        end = None if row["RateEndDate"].startswith("12/31/9999") else \
            datetime.strptime(row["RateEndDate"].split()[0], "%m/%d/%Y").date()
        value = rate(row["TaxRate"] + "%")
        if "(" in name or re.search(r"district", name, re.I) or len(code) not in (2, 3):
            read.skipped += 1
            continue
        if len(code) == 3:
            read.rules.append(Rule("AZ", "county:" + code, name.title(), None, value - AZ_STATE_RATE, start, end,
                                   "local:" + code, url))
        else:
            read.rules.append(Rule("AZ", "city:" + code, None, name.title(), value, start, end, "local:" + code, url))
    if len(read.rules) < minimum:
        raise ValueError("Arizona rate table looks incomplete")
    return read


AK_RATES = "https://arsstc.org/business-sellers/tax-rates/"
AK_FILE = re.compile(r"https://arsstc\.org/wp-content/uploads/\d{4}/\d{2}/ARSSTC-Sales-Tax-Rate-Sheet-"
                     r"(\d{1,2})-(\d{1,2})-(\d{2,4})\.xlsx")


def parse_ak(rows: Iterable[Iterable[Any]], url: str, start: date, minimum: int = 40) -> Read:
    """The Alaska Remote Seller Sales Tax Commission's rate sheet: each member borough's and city's
    rate (Alaska has no state sales tax). Seasonal rates and rural areas need more than a city name
    and are counted."""
    read = Read("ak", {"AK"})
    header = None
    for row in rows:
        cells = list(row) + [None] * 13
        if header is None:
            if cells and str(cells[0]).startswith("Borough / Census Tract Name"):
                header = cells
            continue
        if not cells or not cells[0]:
            continue
        borough, borough_rate, borough_code = cells[0], cells[1], cells[2]
        city, city_rate, city_code = cells[6], cells[7], cells[8]
        if city:
            if not isinstance(city_rate, (int, float)) or city_code is None:
                read.skipped += 1
                continue
            name = re.sub(r"\s+City$", "", " ".join(str(city).split()))
            read.rules.append(Rule("AK", f"city:{city_code}", None, name, rate(city_rate), start, None,
                                   f"local:{city_code}", url))
        elif borough_rate is not None:
            if not isinstance(borough_rate, (int, float)) or " - " in str(borough):
                read.skipped += 1
                continue
            county = county_name(" ".join(str(borough).split()))
            read.rules.append(Rule("AK", f"borough:{borough_code}", county, None, rate(borough_rate), start, None,
                                   f"local:{borough_code}", url))
    if header is None or len(read.rules) < minimum:
        raise ValueError("Alaska rate sheet looks incomplete")
    return read


MO_TABLES = "https://dor.mo.gov/taxation/business/tax-types/sales-use/rate-tables/{year}/"
MO_FILE = re.compile(r"/pdf/rates/(\d{4})/([a-z]+)(\d{4})\.xlsx")
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
          "nov": 11, "dec": 12}
MO_STATE_RATE = Decimal("0.04225")


def parse_mo(rows: Iterable[Iterable[Any]], url: str, start: date, known_counties: Iterable[str],
             minimum: int = 500) -> Read:
    """The Department of Revenue's rate table. Each row is a place (5-digit code, or 00000 for the
    county outside cities) in a county, with its sales and use tax rates. A remote seller collects
    use tax, so the use rate is read. Rows ending -000 are a whole place; others are districts that
    cover part of it and need an address. The county's use rate less 4.225% is its part; a city's
    use rate over its county's is the city part."""
    read = Read("mo", {"MO"})
    known = list(known_counties)
    header, places = None, []
    for row in rows:
        cells = list(row)
        if header is None:
            if "Jurisdiction Name" in cells:
                header = {str(c).split("\n")[0].strip(): i for i, c in enumerate(cells) if c}
            continue
        name, code = cells[header["Jurisdiction Name"]], cells[header["Jurisdiction Code"]]
        if not name or not code or not re.fullmatch(r"\d{5}-\d{3}-\d{3}", str(code)):
            continue
        lines = [" ".join(x.split()) for x in str(name).split("\n") if x.strip()]
        places.append((str(code), lines, rate(cells[header["Use"]])))
    if len(places) < minimum:
        raise ValueError("Missouri rate table looks incomplete")
    county_use: dict[str, Decimal] = {}
    for code, lines, use in places:
        place, county, part = code.split("-")
        census = match_county(lines[0], known) if place == "00000" else None
        if place == "00000" and part == "000" and census:
            county_use[county] = use
            read.rules.append(Rule("MO", "county:" + county, census, None, use - MO_STATE_RATE, start, None,
                                   "local:" + code, url))
    for code, lines, use in places:
        place, county, part = code.split("-")
        if place == "00000":
            continue
        census = match_county(lines[1], known) if len(lines) > 1 else None
        base = county_use.get(county)
        if part != "000" or place.startswith("9") or census is None or base is None or use < base:
            read.skipped += 1
            continue
        read.rules.append(Rule("MO", f"city:{place}:{county}", census, lines[0].title(), use - base, start, None,
                               "local:" + code, url))
    return read


def mo_files(page: str) -> list[tuple[date, str]]:
    found = set()
    for match in MO_FILE.finditer(page):
        month = MONTHS.get(match.group(2)[:3])
        if month:
            found.add((date(int(match.group(3)), month, 1), "https://dor.mo.gov" + match.group(0)))
    return sorted(found)


NM_SERVICES = "https://services5.arcgis.com/f4lpEvI6fkgVYigk/arcgis/rest/services"
NM_MAP = "https://www.tax.newmexico.gov/governments/gross-receipts-location-code-and-tax-rate-map/"
NM_SERVICE = re.compile(r"^New_Mexico_gross_receipts_tax_([A-Za-z]+)_(?:(\d{4})_)?[A-Za-z]+_(\d{4})_pub_WM$")
NM_STATE_RATE = Decimal("0.04875")


def nm_service(listing: dict, today: date) -> tuple[date, str] | None:
    """The Taxation and Revenue Department's rate layer in force today, from its map service listing."""
    best = None
    for service in listing.get("services", []):
        found = NM_SERVICE.match(service.get("name", ""))
        month = found and MONTHS.get(found.group(1)[:3].lower())
        if not month:
            continue
        start = date(int(found.group(2) or found.group(3)), month, 1)
        if start <= today and (best is None or start > best[0]):
            best = (start, f"{NM_SERVICES}/{service['name']}/FeatureServer")
    return best


def parse_nm(features: Iterable[dict], url: str, start: date, known_counties: Iterable[str],
             minimum: int = 30) -> Read:
    """Each gross receipts location: name, county, location code and total rate. 'Remainder of
    County' is the county outside its towns: its rate less 4.875% is the county part; a town's rate
    over it is the town part. Tribal areas need an address and are counted."""
    read = Read("nm", {"NM"})
    known = list(known_counties)
    places: dict[str, tuple[str, str, Decimal]] = {}
    for feature in features:
        a = feature.get("attributes", feature)
        code = (a.get("locat_cdr") or "").strip()
        if not code or (a.get("locat_cd1") or "").strip() or a.get("grt_rate") in (None, 0):
            read.skipped += 1
            continue
        places[code] = (" ".join(str(a["name"]).replace("*", "").split()), str(a["county"]).strip(),
                        Decimal(str(a["grt_rate"])) / 100)
    county_rate: dict[str, Decimal] = {}
    for code, (name, county, value) in places.items():
        census = match_county(county, known)
        if census and (name.startswith("Remainder of County") or name.endswith("City and County")):
            county_rate[county] = value
            read.rules.append(Rule("NM", "county:" + code, census, None, value - NM_STATE_RATE, start, None,
                                   "local:" + code, url))
    for code, (name, county, value) in places.items():
        if name.startswith("Remainder of County") or name.endswith("City and County"):
            continue
        census = match_county(county, known)
        base = county_rate.get(county)
        city = re.sub(r"\s*\((?:City|Town|Village|" + re.escape(county) + r")\)$", "", name)
        if census is None or base is None or value < base or "(" in city:
            read.skipped += 1
            continue
        read.rules.append(Rule("NM", "city:" + code, census, city, value - base, start, None, "local:" + code, url))
    if len(county_rate) < minimum:
        raise ValueError("New Mexico rate layer looks incomplete")
    return read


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


def pdf_text(body: bytes) -> str:
    import pypdf
    return "\n".join(page.extract_text() or "" for page in pypdf.PdfReader(io.BytesIO(body)).pages)


def workbook_rows(body: bytes, sheets: int | None = None) -> list[tuple]:
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    return [row for sheet in book.worksheets[:sheets] for row in sheet.iter_rows(values_only=True)]


async def census_counties(client: httpx.AsyncClient) -> dict[tuple[str, str], str]:
    return parse_census_counties((await fetch(client, CENSUS_COUNTIES)).decode("latin-1"))


async def read_ny(client: httpx.AsyncClient, today: date) -> list[Read]:
    return [parse_ny(pdf_text(await fetch(client, NY_PUB)), NY_PUB, today)]


async def read_fl(client: httpx.AsyncClient, today: date) -> list[Read]:
    known = state_counties(await census_counties(client), "FL")
    reads = []
    for year in (today.year, today.year + 1):
        url = FL_FILE.format(yy=f"{year % 100:02d}")
        try:
            body = await fetch(client, url)
        except httpx.HTTPStatusError:
            if year == today.year:
                raise
            continue  # next year's table is posted late in the year
        reads.append(parse_fl(pdf_text(body), url, year, known_counties=known))
    return reads


async def read_il(client: httpx.AsyncClient, today: date) -> list[Read]:
    known = state_counties(await census_counties(client), "IL")
    return [parse_il((await fetch(client, IL_FILE)).decode("latin-1"), IL_FILE, today, known)]


LA_LISTING = re.compile(r"Domicile Rate Listing (\d{1,2})-(\d{1,2})-(\d{2})\.xlsx", re.I)


async def read_la(client: httpx.AsyncClient, today: date) -> list[Read]:
    page = (await fetch(client, LA_DOCUMENTS)).decode("utf-8", errors="replace")
    files = sorted((date(2000 + int(y), int(m), int(d)), f) for f, m, d, y in
                   ((x.group(0), *x.groups()) for x in LA_LISTING.finditer(page)))
    if not files:
        raise ValueError("no Louisiana domicile listing linked")
    url = "https://remotesellers.louisiana.gov/Documents/" + files[-1][1]
    rows = workbook_rows(await fetch(client, url.replace(" ", "%20")))
    posted = next((re.search(r"Effective (\d+/\d+/\d+)", str(c)) for r in rows[:3] for c in r
                   if c and "Effective" in str(c)), None)
    start = _us_date(posted[1]) if posted else quarter_start(today)
    known = state_counties(await census_counties(client), "LA")
    return [parse_la(rows, url, start, known)]


async def read_sc(client: httpx.AsyncClient, today: date) -> list[Read]:
    return [parse_sc((await fetch(client, SC_PAGE)).decode("utf-8", errors="replace"), SC_PAGE)]


async def read_va(client: httpx.AsyncClient, today: date) -> list[Read]:
    return [parse_va(workbook_rows(await fetch(client, VA_FILE)), VA_FILE, quarter_start(today))]


async def read_hi(client: httpx.AsyncClient, today: date) -> list[Read]:
    return [parse_hi((await fetch(client, HI_PAGE)).decode("utf-8", errors="replace"), HI_PAGE)]


async def read_pa(client: httpx.AsyncClient, today: date) -> list[Read]:
    return [parse_pa((await fetch(client, PA_PAGE)).decode("utf-8", errors="replace"), PA_PAGE, today)]


async def read_al(client: httpx.AsyncClient, today: date) -> list[Read]:
    return [parse_al((await fetch(client, AL_SSUT)).decode("utf-8", errors="replace"), AL_SSUT, today)]

async def read_az(client: httpx.AsyncClient, today: date) -> list[Read]:
    page = (await fetch(client, AZ_TABLE)).decode("utf-8", errors="replace")
    files = sorted({(date(int(y), int(m), int(d)), f"https://azdor.gov/sites/default/files/document/{x}")
                    for x, m, d, y in ((g.group(0), *g.groups()) for g in AZ_FILE.finditer(page))})
    current = [f for f in files if f[0] <= today]
    if not current:
        raise ValueError("no Arizona rate table linked")
    url = current[-1][1]
    return [parse_az((await fetch(client, url)).decode("utf-8", errors="replace"), url)]


async def read_ak(client: httpx.AsyncClient, today: date) -> list[Read]:
    page = (await fetch(client, AK_RATES)).decode("utf-8", errors="replace")
    files = []
    for found in AK_FILE.finditer(page):
        month, day, year = (int(x) for x in found.groups())
        files.append((date(year if year > 99 else 2000 + year, month, day), found.group(0)))
    current = sorted(f for f in files if f[0] <= today)
    if not current:
        raise ValueError("no Alaska rate sheet linked")
    start, url = current[-1]
    return [parse_ak(workbook_rows(await fetch(client, url), sheets=1), url, start)]

async def read_mo(client: httpx.AsyncClient, today: date) -> list[Read]:
    files: list[tuple[date, str]] = []
    for year in (today.year, today.year - 1):
        try:
            files += mo_files((await fetch(client, MO_TABLES.format(year=year))).decode("utf-8", errors="replace"))
        except httpx.HTTPStatusError:
            continue
    current = [f for f in sorted(files) if f[0] <= today]
    if not current:
        raise ValueError("no Missouri rate table linked")
    start, url = current[-1]
    known = state_counties(await census_counties(client), "MO")
    return [parse_mo(workbook_rows(await fetch(client, url)), url, start, known)]

async def read_nm(client: httpx.AsyncClient, today: date) -> list[Read]:
    import json
    found = nm_service(json.loads(await fetch(client, NM_SERVICES + "?f=json")), today)
    if found is None:
        raise ValueError("no New Mexico rate layer in force")
    start, server = found
    layer = json.loads(await fetch(client, server + "?f=json"))["layers"][0]["id"]
    features, offset = [], 0
    while True:
        page = json.loads(await fetch(client, f"{server}/{layer}/query?where=1%3D1&outFields=name,county,locat_cdr,"
                                              f"locat_cd1,grt_rate&returnGeometry=false&resultOffset={offset}&f=json"))
        features += page.get("features", [])
        if not page.get("exceededTransferLimit"):
            break
        offset = len(features)
    known = state_counties(await census_counties(client), "NM")
    return [parse_nm(features, f"{server}/{layer}", start, known)]


SOURCES = {"sst": read_sst, "tx": read_tx, "ca": read_ca, "ny": read_ny, "fl": read_fl, "il": read_il,
           "la": read_la, "sc": read_sc, "va": read_va, "hi": read_hi, "pa": read_pa, "al": read_al,
           "az": read_az, "ak": read_ak, "mo": read_mo, "nm": read_nm}


# States with local taxes that no official machine-readable source covers, and exactly why.
# Assessments there say local_rates_not_included.
NOT_LOADED = {
    "CO": "tax.colorado.gov refuses automated readers (HTTP 403 to every request from CI), and its location"
          " rate table (DR 1002) is now an interactive report; home-rule cities also collect their own tax",
    "ID": "Idaho's local sales taxes are resort-city taxes run by each city; the State Tax Commission"
          " publishes no rates for them, only each city's phone number",
    "MS": "Mississippi has no local use tax: a remote seller collects the 7% state rate only; city levies"
          " apply to sales made by businesses located in the city",
}


def coverage() -> dict[str, Any]:
    """Which states' local rates Tervory loads, and which still have statewide rates only (and why)."""
    sst = {"AR", "GA", "IN", "IA", "KS", "KY", "MI", "MN", "NC", "ND", "NE", "NJ", "NV", "OH", "OK", "RI", "SD", "TN",
           "UT", "VT", "WA", "WI", "WV", "WY"}
    loaded = sst | {s.upper() for s in SOURCES if len(s) == 2}
    return {"local_rates_loaded": sorted(loaded), "statewide_only": sorted(LOCAL_TAX_STATES - loaded),
            "why_not_loaded": {k: v for k, v in sorted(NOT_LOADED.items()) if k not in loaded}}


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
            row = await conn.fetchrow("SELECT rate,end_date,item_cap FROM tank.tax_rules WHERE id=$1", ident)
            if row is not None:
                cap = None if row["item_cap"] is None else Decimal(row["item_cap"])
                if Decimal(row["rate"]) != rule.rate or row["end_date"] != rule.end or cap != rule.item_cap:
                    await conn.execute("UPDATE tank.tax_rules SET rate=$2,end_date=$3,source_url=$4,source_date=$5,"
                                       "item_cap=$6 WHERE id=$1", ident, rule.rate, rule.end, rule.source_url, checked,
                                       rule.item_cap)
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
                " AND (end_date IS NULL OR end_date>=$3) AND end_date IS NOT DISTINCT FROM $4"
                " AND item_cap IS NOT DISTINCT FROM $5::numeric LIMIT 1",
                pattern, rule.rate, rule.start, rule.end, rule.item_cap)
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
                "end_date,form_code,frequency,portal,form_line,source_url,source_date,item_cap) VALUES"
                "($1,'US',$2,$3,$4,'product','sales','net',$5,$6,$7,$8,$9,'assigned',$10,$11,$12,$13,$14)",
                ident, rule.state, rule.county, rule.city, rule.rate,
                "retailer" if rule.state in {"AZ", "HI", "NM"} else "buyer", rule.start, rule.end,
                rule.state + "-SUT", portal(rule.state), rule.form_line, rule.source_url, checked, rule.item_cap)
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
