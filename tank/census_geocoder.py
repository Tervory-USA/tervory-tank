"""US Census Bureau Geocoder client: batch and single-line address lookups.

Tool: Census Geocoder, U.S. Census Bureau. Public domain (U.S. Government work,
17 U.S.C. 105); free, no key. Source: https://geocoding.geo.census.gov/geocoder/
API reference: https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.html
No industry knowledge lives here. Addresses are sent, never logged or stored.
"""
from __future__ import annotations

import csv
import io
from typing import Any, Iterable

import httpx

BASE = "https://geocoding.geo.census.gov/geocoder/locations"
BENCHMARK = "Public_AR_Current"
USER_AGENT = "Tervory/1.0 (+https://tervory.com)"
BATCH_LIMIT = 1000  # the service accepts up to 10,000; smaller files finish well inside the timeout
MAX_BYTES = 5_000_000


class GeocoderUnavailable(RuntimeError):
    pass


def _clean(value: Any) -> str:
    return " ".join(str(value or "").replace(",", " ").split())


def batch_file(rows: Iterable[tuple[str, dict[str, str]]]) -> bytes:
    """Census input format: Unique ID, Street address, City, State, ZIP. No header row."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    count = 0
    for ident, address in rows:
        writer.writerow([ident, _clean(address.get("street")), _clean(address.get("city")),
                         _clean(address.get("state")), _clean(address.get("zip"))[:10]])
        count += 1
    if not 0 < count <= BATCH_LIMIT:
        raise ValueError("A batch holds 1 to 1,000 addresses.")
    return out.getvalue().encode()


def _coordinates(text: str) -> tuple[float, float] | None:
    try:
        lon, lat = (float(part) for part in text.split(","))
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def parse_batch(text: str) -> dict[str, dict[str, Any]]:
    """Output: ID, input address, Match|No_Match|Tie, Exact|Non_Exact, matched address, "lon,lat", ..."""
    results: dict[str, dict[str, Any]] = {}
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0].strip():
            continue
        ident = row[0].strip()
        indicator = row[2].strip().lower() if len(row) > 2 else ""
        found = None
        if indicator == "match" and len(row) > 5:
            exact = row[3].strip().lower()
            found = _coordinates(row[5])
            quality = "exact" if exact == "exact" else "non_exact"
        if found:
            results[ident] = {"match": quality, "lat": found[0], "lon": found[1],
                              "matched_address": row[4].strip()[:300]}
        else:
            results[ident] = {"match": "tie" if indicator == "tie" else "no_match",
                              "lat": None, "lon": None, "matched_address": None}
    return results


def parse_single(data: Any) -> dict[str, Any]:
    matches = (((data or {}).get("result") or {}).get("addressMatches") or []) if isinstance(data, dict) else []
    usable = []
    for item in matches:
        point = item.get("coordinates") if isinstance(item, dict) else None
        try:
            lat, lon = float(point["y"]), float(point["x"])
        except (TypeError, KeyError, ValueError):
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            components = item.get("addressComponents") or {}
            usable.append({"lat": lat, "lon": lon, "matched_address": str(item.get("matchedAddress") or "")[:300],
                           "zip": str(components.get("zip") or ""), "state": str(components.get("state") or "").upper()})
    if not usable:
        return {"match": "no_match", "lat": None, "lon": None, "matched_address": None, "zip": None, "state": None}
    return {"match": "match" if len(usable) == 1 else "tie", **usable[0]}


async def geocode_batch(http: httpx.AsyncClient, rows: list[tuple[str, dict[str, str]]]) -> dict[str, dict[str, Any]]:
    content = batch_file(rows)
    try:
        response = await http.post(BASE + "/addressbatch", data={"benchmark": BENCHMARK},
                                   files={"addressFile": ("addresses.csv", content, "text/csv")},
                                   headers={"User-Agent": USER_AGENT}, timeout=300, follow_redirects=False)
    except httpx.HTTPError:
        raise GeocoderUnavailable("census_unreachable") from None
    if response.status_code != 200 or len(response.content) > MAX_BYTES:
        raise GeocoderUnavailable("census_refused")
    results = parse_batch(response.text)
    # Every submitted row has an answer; a row the service dropped is a no-match for a later pass.
    return {ident: results.get(ident, {"match": "no_match", "lat": None, "lon": None, "matched_address": None})
            for ident, _ in rows}


async def geocode_line(http: httpx.AsyncClient, address: str) -> dict[str, Any]:
    try:
        response = await http.get(BASE + "/onelineaddress", params={"address": address, "benchmark": BENCHMARK,
                                  "format": "json"}, headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=False)
    except httpx.HTTPError:
        raise GeocoderUnavailable("census_unreachable") from None
    if response.status_code != 200 or len(response.content) > MAX_BYTES:
        raise GeocoderUnavailable("census_refused")
    try:
        return parse_single(response.json())
    except ValueError:
        raise GeocoderUnavailable("census_refused") from None
