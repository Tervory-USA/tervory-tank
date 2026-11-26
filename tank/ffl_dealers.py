"""FFL dealers for a buyer's transfer: nearest, search, dealer-licence verify, state rules, locations.

Access layer routes (/v1/access/ffl). Every client read and write is scoped to the calling
tenant. The platform ATF reference and the derived dealer locations are public facts.
Licence rules live in the FFL engine (agents/base/engines/ffl/transfer.py), reached through
Base's corridor. A buyer's address is used only to search: never stored, never logged
(only its ZIP3 and the result count are logged). No model is called anywhere here.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

import census_geocoder
from access import Body, parse
from command import Actor, authorized_actor, identity, key_matches
from tenant_db import tenant_scope
from vendor_meter import PLATFORM

log = logging.getLogger("tank.ffl")
LOOKUPS_PER_MINUTE = 60
LOCATE_BATCH = census_geocoder.BATCH_LIMIT
LOCATE_BATCHES_PER_PASS = 20
LOCATE_INTERVAL_S = 6 * 3600
ItemClass = Literal["none", "suppressor", "sbr", "sbs", "aow"]
STATES = frozenset("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
                   "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR VI GU MP AS".split())
PHONE_KEY = "voice_phone"
BUSINESS_KEY = "business_name"
_HASH = "encode(sha256(convert_to(e.address::text,'UTF8')),'hex')"


def today() -> date:
    return date.today()


def db():
    from main import pool
    return pool()


def runtime():
    import main
    return main


# --- callers -----------------------------------------------------------------------------

def room_key(request: Request) -> bool:
    """The Rig room's own Tank key (the room that hosts Zin.Zan)."""
    return key_matches(request.headers.get("x-tank-key", ""), os.environ.get("TANK_KEY_RIG", ""))


async def caller(request: Request, tenant_id: uuid.UUID | None, *, room_allowed: bool) -> Actor:
    """Workspace (signed-in client) or, for buyer lookups, the Rig room that hosts Zin.Zan."""
    if room_allowed and room_key(request):
        if tenant_id is None:
            raise HTTPException(422, "A workspace is required.")
        actor = Actor(tenant_id, "rig-room", False)
        with tenant_scope(tenant_id):
            async with db().acquire() as conn:
                actor = await authorized_actor(actor, conn)
    else:
        actor = await identity(request)
        if tenant_id not in {None, actor.tenant_id}:
            raise HTTPException(403, "This room is not enabled for this account.")
    if not actor.founder and "rig" not in actor.squads:
        raise HTTPException(403, "This room is not enabled for this account.")
    return actor


async def limit(conn, tenant: uuid.UUID, route: str) -> None:
    accepted = await conn.fetchval("""INSERT INTO tank.ffl_lookup_limits(tenant_id,route,window_start,hits)
        VALUES($1,$2,date_trunc('minute',now()),1) ON CONFLICT(tenant_id,route,window_start)
        DO UPDATE SET hits=tank.ffl_lookup_limits.hits+1 WHERE tank.ffl_lookup_limits.hits < $3 RETURNING hits""",
        tenant, route, LOOKUPS_PER_MINUTE)
    await conn.execute("DELETE FROM tank.ffl_lookup_limits WHERE tenant_id=$1 AND window_start < now()-interval '5 minutes'", tenant)
    if accepted is None:
        raise HTTPException(429, "rate_limited")


# --- engine and reference ----------------------------------------------------------------

async def engine_facts(numbers: list[str], snapshot: date, today: date) -> list[dict[str, Any]]:
    rt = runtime()
    try:
        response = await rt._http.post(rt.BASE_AGENT_URL.rstrip("/") + "/reference/ffl/transfer",
            json={"licences": numbers, "snapshot": snapshot.isoformat(), "today": today.isoformat()},
            headers={"X-Tank-Key": os.environ.get("TANK_KEY_BASE", "")}, timeout=60, follow_redirects=False)
    except Exception:
        raise HTTPException(503, "base_unreachable") from None
    try:
        facts = response.json().get("licences") if response.status_code == 200 else None
    except ValueError:
        facts = None
    if not isinstance(facts, list) or len(facts) != len(numbers):
        raise HTTPException(503, "base_unreachable")
    return facts


async def latest_file(conn) -> Any:
    return await conn.fetchrow("SELECT id,published_on FROM tank.base_reference_files WHERE owner_id=$1 "
                               "ORDER BY published_on DESC LIMIT 1", PLATFORM)


_RAW = "jsonb_each_text(CASE WHEN jsonb_typeof(coalesce(e.raw,b.raw))='object' THEN coalesce(e.raw,b.raw) ELSE '{}'::jsonb END)"
_KEY = "regexp_replace(lower(btrim(key)),'[[:space:]-]+','_','g')"
# The trading name a buyer recognises; ATF's September 2025 file left that column's header blank.
TRADING = f"coalesce((SELECT nullif(btrim(value),'') FROM {_RAW} WHERE {_KEY} IN ('{BUSINESS_KEY}','') AND btrim(value)<>'' LIMIT 1),e.name)"
DEALER = f"""SELECT e.licence_key,e.licence_number,e.name AS licence_name,e.state,e.address,l.lat,l.lon,l.match,l.expires_on,
    {TRADING} AS name,
    (SELECT value FROM {_RAW} WHERE {_KEY}='{PHONE_KEY}' LIMIT 1) AS phone,
    (SELECT r.fields->'email' FROM tank.base_record_results r WHERE r.tenant_id=$1 AND r.licence_key=e.licence_key
        ORDER BY r.checked_at DESC LIMIT 1) AS email
    FROM tank.ffl_dealer_locations l
    JOIN tank.base_reference_entries e ON e.file_id=$2 AND e.licence_key=l.licence_key AND e.licence_number=l.licence_number
    LEFT JOIN base.records b ON b.id=e.legacy_record_id AND b.tenant_id=$1
    WHERE l.type_transfers AND l.expires_on >= $3"""


def obj(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def dealer_email(value: Any) -> str | None:
    field = obj(value)
    if not isinstance(field, dict) or field.get("verified") is not True:
        return None
    found = field.get("value")
    for item in found if isinstance(found, list) else [found]:
        if isinstance(item, str) and re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,253}\.[A-Za-z]{2,63}", item):
            return item.lower()
    return None


def phone(value: Any) -> str | None:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-10:] if len(digits) == 10 or (len(digits) == 11 and digits.startswith("1")) else None


def point(lat: Any, lon: Any) -> dict[str, float | None]:
    """A map point, rounded to 3 decimals (about 110 m). Missing stays missing."""
    if lat is None or lon is None:
        return {"lat": None, "lon": None}
    return {"lat": round(float(lat), 3), "lon": round(float(lon), 3)}


def dealer_out(row: Any, *, miles: float | None = None, points: bool = False) -> dict[str, Any]:
    address = obj(row["address"]) or {}
    result = {"licence_key": row["licence_key"], "name": row["name"],
              "premises": {key: address.get(key, "") for key in ("street", "city", "state", "zip")},
              "phone": phone(row["phone"]), "has_email": dealer_email(row["email"]) is not None}
    if points:
        result.update(point(row["lat"], row["lon"]))
    if miles is not None:
        result["distance_miles"] = round(miles, 1)
    return result


# --- state rules -----------------------------------------------------------------------

async def state_check(conn, state: str, items: list[str]) -> dict[str, Any]:
    """Counsel-confirmed rows only. No confirmed row means unknown, never assumed legal."""
    classes = sorted(set(items) - {"none"})
    rows = {r["item_class"]: r for r in await conn.fetch("""SELECT item_class,rule,citation_url,as_of FROM tank.ffl_state_rules
        WHERE state=$1 AND item_class=ANY($2::text[]) AND confirmed_by IS NOT NULL""", state, classes)} if classes else {}
    checked = []
    for item in classes:
        row = rows.get(item)
        checked.append({"item_class": item, "rule": row["rule"] if row else "unknown",
                        "citation_url": row["citation_url"] if row else None,
                        "as_of": row["as_of"].isoformat() if row else None})
    banned = [c["item_class"] for c in checked if c["rule"] == "banned"]
    review = [c for c in checked if c["rule"] in {"registration_required", "unknown"}]
    return {"state": state, "items": checked, "banned": banned, "client_check": bool(review)}


# --- buyer lookups -------------------------------------------------------------------------

class Nearest(Body):
    tenant_id: uuid.UUID | None = None
    address: str = Field(min_length=5, max_length=200)
    item_classes: list[ItemClass] = Field(default_factory=list, max_length=50)
    limit: int = Field(default=10, ge=1, le=25)
    radius_miles: float = Field(default=50, gt=0, le=250)
    map_points: bool = False  # adds lat/lon to each row and the matched address's location; off keeps the old shape


def zip3(value: str | None) -> str:
    found = re.findall(r"\b(\d{5})(?:-\d{4})?\b", value or "")
    return found[-1][:3] if found else "none"


async def nearest(request: Request) -> dict[str, Any]:
    body = await parse(request, Nearest)
    actor = await caller(request, body.tenant_id, room_allowed=True)
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            await limit(conn, actor.tenant_id, "nearest")
        try:
            matched = await census_geocoder.geocode_line(runtime()._http, body.address)
        except census_geocoder.GeocoderUnavailable:
            raise HTTPException(503, "geocoder_unavailable") from None
        if matched["lat"] is None or matched.get("state") not in STATES:
            log.info("ffl nearest zip3=%s results=%d", zip3(body.address), 0)
            return {"status": "address_not_found", "dealers": []}
        state = matched["state"]
        # The buyer's point is only returned for the map: never logged, never stored.
        location = {"location": point(matched["lat"], matched["lon"])} if body.map_points else {}
        async with db().acquire() as conn:
            check = await state_check(conn, state, body.item_classes)
            if check["banned"]:
                log.info("ffl nearest zip3=%s results=%d", zip3(matched.get("zip") or body.address), 0)
                return {"status": "item_banned_in_state", "state_check": check, **location, "dealers": []}
            file = await latest_file(conn)
            rows = [] if file is None else await conn.fetch(f"""SELECT * FROM (SELECT d.*,
                3958.8*2*asin(least(1.0,sqrt(power(sin(radians(d.lat-$4::float8)/2),2)+cos(radians($4::float8))*cos(radians(d.lat))
                *power(sin(radians(d.lon-$5::float8)/2),2)))) AS miles FROM ({DEALER} AND l.lat BETWEEN $4::float8-$6::float8 AND $4::float8+$6::float8
                AND l.lon BETWEEN $5::float8-$7::float8 AND $5::float8+$7::float8 AND e.state=$9::text) d) ranked
                WHERE miles <= $8::float8 ORDER BY miles,licence_key LIMIT $10::int""",
                PLATFORM, file["id"], today(), matched["lat"], matched["lon"], body.radius_miles / 69.0,
                body.radius_miles / max(69.172 * abs(math.cos(math.radians(matched["lat"]))), 1.0),
                body.radius_miles, state, body.limit)
    dealers = [dealer_out(row, miles=row["miles"], points=body.map_points) for row in rows]
    log.info("ffl nearest zip3=%s results=%d", zip3(matched.get("zip") or body.address), len(dealers))
    return {"status": "found" if dealers else "no_dealers", "state_check": check, **location, "dealers": dealers}


class Search(Body):
    tenant_id: uuid.UUID | None = None
    query: str = Field(min_length=2, max_length=80)
    state: str = Field(pattern=r"^[A-Z]{2}$")
    item_classes: list[ItemClass] = Field(default_factory=list, max_length=50)
    page: int = Field(default=1, ge=1, le=200)
    page_size: int = Field(default=10, ge=1, le=25)
    map_points: bool = False  # adds lat/lon to each row; off keeps the old shape


def like(text: str) -> str:
    return re.sub(r"([\\%_])", r"\\\1", text)


async def search(request: Request) -> dict[str, Any]:
    body = await parse(request, Search)
    actor = await caller(request, body.tenant_id, room_allowed=True)
    if body.state not in STATES:
        raise HTTPException(422, "Check the fields. Nothing was changed.")
    query = " ".join(body.query.split())
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            await limit(conn, actor.tenant_id, "search")
            check = await state_check(conn, body.state, body.item_classes)
            if check["banned"]:
                return {"status": "item_banned_in_state", "state_check": check, "dealers": [], "total": 0}
            file = await latest_file(conn)
            zip_query = bool(re.fullmatch(r"\d{3,5}", query))
            rows = [] if file is None else await conn.fetch(f"""SELECT *,count(*) OVER() AS total FROM ({DEALER}
                AND e.state=$7::text) d WHERE CASE WHEN $6::boolean THEN d.address->>'zip' LIKE $4::text||'%' ELSE
                    (d.name ILIKE '%'||$4::text||'%' OR d.licence_name ILIKE '%'||$4::text||'%'
                     OR (d.address->>'city') ILIKE $4::text||'%') END
                ORDER BY name,licence_key OFFSET $5::int LIMIT $8::int""",
                PLATFORM, file["id"], today(), like(query), (body.page - 1) * body.page_size,
                zip_query, body.state, body.page_size)
    log.info("ffl search results=%d", len(rows))
    return {"status": "found" if rows else "no_dealers", "state_check": check, "page": body.page,
            "page_size": body.page_size, "total": rows[0]["total"] if rows else 0,
            "dealers": [dealer_out(row, points=body.map_points) for row in rows]}


class Verify(Body):
    tenant_id: uuid.UUID | None = None
    licence_number: str = Field(min_length=15, max_length=40)
    item_classes: list[ItemClass] = Field(default_factory=list, max_length=50)


async def verify(request: Request) -> dict[str, Any]:
    body = await parse(request, Verify)
    actor = await caller(request, body.tenant_id, room_allowed=True)
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            await limit(conn, actor.tenant_id, "verify")
            file = await latest_file(conn)
        if file is None:
            raise HTTPException(503, "reference_unavailable")
        entered = (await engine_facts([body.licence_number], file["published_on"], today()))[0]
        if not entered.get("licence_key"):
            return {"result": "invalid"}
        async with db().acquire() as conn:
            row = await conn.fetchrow(f"""SELECT e.licence_key,e.licence_number,e.licence_type,e.name,e.state,e.address,
                {TRADING} AS dealer_name
                FROM tank.base_reference_entries e LEFT JOIN base.records b ON b.id=e.legacy_record_id AND b.tenant_id=$3
                WHERE e.file_id=$1 AND e.licence_key=$2""", file["id"], entered["licence_key"], PLATFORM)
            if row is None:
                return {"result": "not_found"}
            check = await state_check(conn, row["state"], body.item_classes)
        facts = (await engine_facts([row["licence_number"]], file["published_on"], today()))[0]
    result = "found" if facts["transfers"] else "expired" if facts["reason"] == "expired" else "wrong_type"
    address = obj(row["address"]) or {}
    # name stays the licence name (existing callers); dealer_name is the trading name nearest and search show.
    # licence_number is the entered number in the engine's normal form; number_matches compares it with ATF's.
    return {"result": result, "licence_type": row["licence_type"], "expires_on": facts["expires_on"],
            "active": facts["reason"] not in {"expired", "expiry_unknown"}, "type_transfers": facts["type_transfers"],
            "number_matches": entered["licence_number"] == row["licence_number"], "name": row["name"],
            "premises": {key: address.get(key, "") for key in ("street", "city", "state", "zip")},
            "licence_key": row["licence_key"], "licence_number": entered["licence_number"], "dealer_name": row["dealer_name"],
            "state_check": check}


# --- state rules (founder, counsel-confirmed) ---------------------------------------------

class StateRule(Body):
    state: str = Field(pattern=r"^[A-Z]{2}$")
    item_class: Literal["suppressor", "sbr", "sbs", "aow"]
    rule: Literal["allowed", "banned", "registration_required"]
    citation_url: str = Field(max_length=500)
    citation: str = Field(min_length=3, max_length=300)
    as_of: date
    confirmed_by: str = Field(min_length=2, max_length=120)
    confirmed_on: date


class StateRules(Body):
    rules: list[StateRule] = Field(min_length=1, max_length=500)


def official(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    return parsed.scheme == "https" and not parsed.username and not parsed.password and host.endswith((".gov", ".us"))


async def save_state_rules(request: Request) -> dict[str, Any]:
    actor = await identity(request)
    if not actor.founder:
        raise HTTPException(403, "founder_only")
    body = await parse(request, StateRules, limit=400_000)
    current = today()
    for rule in body.rules:
        if rule.state not in STATES or not official(rule.citation_url) or rule.as_of > current or rule.confirmed_on > current:
            raise HTTPException(422, "state_rule_unverified")
    async with db().acquire() as conn:
        for rule in body.rules:
            await conn.execute("""INSERT INTO tank.ffl_state_rules(state,item_class,rule,citation_url,citation,as_of,confirmed_by,confirmed_on,saved_by)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(state,item_class) DO UPDATE SET rule=$3,citation_url=$4,citation=$5,
                as_of=$6,confirmed_by=$7,confirmed_on=$8,saved_by=$9,saved_at=now()""", rule.state, rule.item_class, rule.rule,
                rule.citation_url, rule.citation, rule.as_of, rule.confirmed_by, rule.confirmed_on, actor.user_id)
    return {"saved": len(body.rules)}


# --- dealer locations ---------------------------------------------------------------------

async def locate_pass(*, batches: int = LOCATE_BATCHES_PER_PASS) -> dict[str, int]:
    """New or moved premises are geocoded; a renewed licence at the same address only refreshes its rule facts."""
    counts = {"geocoded": 0, "refreshed": 0, "no_match": 0}
    with tenant_scope(PLATFORM, administrative=True):
        for _ in range(batches):
            async with db().acquire() as conn:
                file = await latest_file(conn)
                if file is None:
                    return counts
                rows = await conn.fetch(f"""SELECT e.licence_key,e.licence_number,e.licence_type,e.address,{_HASH} AS address_sha256,
                    l.address_sha256 AS old_sha,l.match AS old_match,l.lat AS old_lat,l.lon AS old_lon,l.matched_address AS old_matched,
                    l.geocoded_at AS old_geocoded
                    FROM tank.base_reference_entries e LEFT JOIN tank.ffl_dealer_locations l ON l.licence_key=e.licence_key
                    WHERE e.file_id=$1 AND (l.licence_key IS NULL OR l.address_sha256<>{_HASH} OR l.licence_number<>e.licence_number)
                    ORDER BY e.licence_key LIMIT $2""", file["id"], LOCATE_BATCH)
            if not rows:
                return counts
            facts = await engine_facts([row["licence_number"] for row in rows], file["published_on"], today())
            moved = [(str(i), obj(row["address"]) or {}) for i, row in enumerate(rows) if row["old_sha"] != row["address_sha256"]]
            points = await census_geocoder.geocode_batch(runtime()._http, moved) if moved else {}
            values = []
            for i, (row, fact) in enumerate(zip(rows, facts)):
                point = points.get(str(i))
                if point is None:
                    point = {"match": row["old_match"], "lat": row["old_lat"], "lon": row["old_lon"], "matched_address": row["old_matched"]}
                    counts["refreshed"] += 1
                else:
                    counts["no_match" if point["lat"] is None else "geocoded"] += 1
                expires = date.fromisoformat(fact["expires_on"]) if fact.get("expires_on") else None
                values.append((row["licence_key"], file["id"], row["address_sha256"], row["licence_number"], row["licence_type"],
                               bool(fact.get("type_transfers")) and fact.get("licence_key") == row["licence_key"], expires,
                               point["match"], point["lat"], point["lon"], point["matched_address"], point is not None and str(i) in points))
            async with db().acquire() as conn:
                await conn.executemany("""INSERT INTO tank.ffl_dealer_locations(licence_key,file_id,address_sha256,licence_number,licence_type,
                    type_transfers,expires_on,match,lat,lon,matched_address,geocoded_at) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,now())
                    ON CONFLICT(licence_key) DO UPDATE SET file_id=$2,address_sha256=$3,licence_number=$4,licence_type=$5,type_transfers=$6,
                    expires_on=$7,match=$8,lat=$9,lon=$10,matched_address=$11,
                    geocoded_at=CASE WHEN $12 THEN now() ELSE tank.ffl_dealer_locations.geocoded_at END""", values)
    return counts


async def run_locations(request: Request) -> dict[str, Any]:
    actor = await identity(request)
    if not actor.founder:
        raise HTTPException(403, "founder_only")
    try:
        return await locate_pass(batches=1)
    except census_geocoder.GeocoderUnavailable:
        raise HTTPException(503, "geocoder_unavailable") from None


async def locate_loop() -> None:
    while True:
        await asyncio.sleep(LOCATE_INTERVAL_S)
        try:
            await locate_pass()
        except Exception as exc:  # the next pass resumes where this one stopped
            log.warning("ffl dealer locations paused: %s", exc.__class__.__name__)


@asynccontextmanager
async def ffl_lifespan(app):
    from contextlib import suppress
    task = asyncio.create_task(locate_loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


router = APIRouter(prefix="/v1/access/ffl", lifespan=ffl_lifespan)
router.add_api_route("/dealers/nearest", nearest, methods=["POST"])
router.add_api_route("/dealers/search", search, methods=["POST"])
router.add_api_route("/dealers/verify", verify, methods=["POST"])
router.add_api_route("/state-rules", save_state_rules, methods=["POST"])
router.add_api_route("/locations/run", run_locations, methods=["POST"])
