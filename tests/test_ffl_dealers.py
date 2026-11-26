"""FFL nearest dealer, dealer transfer email and licence check. Offline: no live call is made.

Fixtures (tests/fixtures/ffl_dealers/):
- atf-kansas-city.tsv: ten rows copied byte for byte from the saved September 2025 ATF list
  (tests/fixtures/base-atf/0925-ffl-list-complete.txt.gz), businesses on both sides of the
  Kansas/Missouri state line plus one ammunition-only licence.
- census-batch-published.csv: rows 3-5 are Census Geocoder batch output rows as published in
  the University of Alabama Libraries Scholarly API Cookbook (us-census-geocoding); rows 6-7
  are the documented No_Match and Tie row shapes. The workspace network refuses
  geocoding.geo.census.gov, so no new recording could be made here.
- census-oneline-ks.json: the documented single-line JSON shape with a placeholder address.
POSITIONS below are test positions for the fixture rows, not geocoder results.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
import sys
import uuid
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import census_geocoder  # noqa: E402
import command  # noqa: E402
import ffl_dealers  # noqa: E402
import ffl_transfer_wording  # noqa: E402
from agents.base.engines.ffl import reference, transfer  # noqa: E402
from test_command import command_pool as command_pool  # noqa: E402,F401
from trigger_signin_fakes import set_founders  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/ffl_dealers"
TENANT = uuid.UUID("31111111-1111-4111-8111-111111111111")
OTHER = uuid.UUID("32222222-2222-4222-8222-222222222222")
PLATFORM = uuid.UUID("00000000-0000-0000-0000-000000000001")
TODAY = date(2026, 4, 15)
SNAPSHOT = date(2025, 9, 1)
BUYER = "4900 Placeholder St, Westwood, KS 66205"
POSITIONS = {  # street -> (lat, lon); test positions
    "800 NE JONES INDUSTRIAL DRIVE": (38.990, -94.330), "551 FOREST AVE": (39.104, -94.570),
    "434 N E 32ND ST": (39.152, -94.578), "6223 E TRUMAN RD": (39.094, -94.508),
    "4205 E TRUMAN": (39.094, -94.535), "230 N 15TH ST": (39.115, -94.646),
    "5101 LEAVENWORTH RD": (39.137, -94.700), "10300 CABELA DRIVE": (39.120, -94.810),
    "7907 STATE AVE": (39.118, -94.737),
}  # 3824 CR 2500 is deliberately absent: a No_Match row kept for a later pass
WORDS = {key: f"placeholder {key}" for key in ffl_transfer_wording.WORDING}
KEY = "placeholder-link-key-" + "0" * 24


# --- the rule (engine) --------------------------------------------------------------------

@pytest.mark.parametrize("kind,ok", [("01", True), ("02", True), ("03", False), ("06", False), ("07", True),
                                     ("08", True), ("09", True), ("10", True), ("11", True)])
def test_transfer_types_follow_atf_licence_definitions(kind, ok):
    facts = transfer.status(f"5-48-209-{kind}-7E-05600", SNAPSHOT, TODAY)
    assert facts["type_transfers"] is ok and facts["transfers"] is ok
    assert facts["reason"] == (None if ok else "type")
    assert transfer.TRANSFER_TYPES | transfer.EXCLUDED_TYPES == reference.TYPES
    assert "478.41" in transfer.__doc__ and "atf.gov" in transfer.__doc__


def test_expiry_comes_from_the_licence_number_itself():
    assert transfer.status("5-43-095-01-6B-17943", SNAPSHOT, TODAY) | {} == {
        "licence_number": "5-43-095-01-6B-17943", "licence_key": "5-43-17943", "licence_type": "01",
        "expires_on": "2026-02-28", "type_transfers": True, "transfers": False, "reason": "expired"}
    assert transfer.status("548209016F05985", SNAPSHOT, TODAY)["expires_on"] == "2026-06-30"
    assert transfer.status("548209016F05985", SNAPSHOT, date(2026, 7, 1))["reason"] == "expired"
    assert transfer.status("5-48-209-01-6I-05985", SNAPSHOT, TODAY)["reason"] == "invalid"  # no month I
    assert transfer.status("not a licence", SNAPSHOT, TODAY)["reason"] == "invalid"


def test_engine_key_matches_the_reference_projection():
    rows = reference.parse_file((FIXTURES / "atf-kansas-city.tsv").read_bytes())
    for row in rows:
        assert transfer.parts(row["licence_number"])["licence_key"] == row["licence_key"]


@pytest.mark.asyncio
async def test_engine_route_requires_the_corridor_key(monkeypatch):
    monkeypatch.setenv("TANK_KEY", "placeholder-base-key")
    app = FastAPI()
    reference.register(app)  # Base mounts the engine through reference.register; the transfer route rides along
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://placeholder-base") as http:
        body = {"licences": ["5-48-209-06-7G-05487"], "snapshot": "2025-09-01", "today": "2026-04-15"}
        assert (await http.post("/reference/ffl/transfer", json=body)).status_code == 401
        ok = await http.post("/reference/ffl/transfer", json=body, headers={"X-Tank-Key": "placeholder-base-key"})
    assert ok.json()["licences"][0]["reason"] == "type"


# --- the geocoder client -------------------------------------------------------------------

def test_batch_output_parses_match_quality_and_keeps_unmatched_rows():
    parsed = census_geocoder.parse_batch((FIXTURES / "census-batch-published.csv").read_text())
    assert parsed["3"] == {"match": "exact", "lat": 40.747848600317, "lon": -73.985077152891,
                           "matched_address": "350 5TH AVE, NEW YORK, NY, 10118"}
    assert parsed["5"]["match"] == "non_exact"
    assert parsed["6"] == {"match": "no_match", "lat": None, "lon": None, "matched_address": None}
    assert parsed["7"]["match"] == "tie" and parsed["7"]["lat"] is None


@pytest.mark.asyncio
async def test_client_posts_the_documented_batch_and_single_line_requests():
    seen = []

    def census(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/addressbatch"):
            return httpx.Response(200, text=(FIXTURES / "census-batch-published.csv").read_text())
        return httpx.Response(200, json=json.loads((FIXTURES / "census-oneline-ks.json").read_text()))
    async with httpx.AsyncClient(transport=httpx.MockTransport(census)) as http:
        rows = [("3", {"street": "350 Fifth Avenue", "city": "New York", "state": "NY", "zip": "10118"}),
                ("9", {"street": "1 Dropped Rd", "city": "X", "state": "KS", "zip": "66000"})]
        batch = await census_geocoder.geocode_batch(http, rows)
        point = await census_geocoder.geocode_line(http, BUYER)
    assert batch["3"]["match"] == "exact" and batch["9"]["match"] == "no_match"
    assert point == {"match": "match", "lat": 39.06, "lon": -94.615, "matched_address": "4900 PLACEHOLDER ST, WESTWOOD, KS, 66205",
                     "zip": "66205", "state": "KS"}
    assert seen[0].url == "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
    assert b'name="benchmark"' in seen[0].content and b"Public_AR_Current" in seen[0].content
    assert b"3,350 Fifth Avenue,New York,NY,10118\n" in seen[0].content
    assert seen[1].url.params["format"] == "json" and seen[1].url.params["benchmark"] == "Public_AR_Current"
    with pytest.raises(ValueError):
        census_geocoder.batch_file([])


# --- database-backed journey ----------------------------------------------------------------

def census_answer(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/addressbatch"):
        text = request.content.decode()
        part = text.split("\r\n\r\n", 2)[-1]
        out = io.StringIO()
        writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\n")
        for row in csv.reader(io.StringIO(part)):
            if len(row) != 5 or not row[0].isdigit():
                continue
            point = POSITIONS.get(row[1])
            line = ", ".join(row[1:])
            writer.writerow([row[0], line, "Match", "Exact", line.upper(), f"{point[1]},{point[0]}", "0", "L"]
                            if point else [row[0], line, "No_Match"])
        return httpx.Response(200, text=out.getvalue())
    if "NOWHERE" in request.url.params["address"].upper():
        return httpx.Response(200, json={"result": {"addressMatches": []}})
    return httpx.Response(200, json=json.loads((FIXTURES / "census-oneline-ks.json").read_text()))


class Corridor(httpx.AsyncBaseTransport):
    """Base's engine runs in-process; Census answers from fixtures; anything else fails the test."""

    def __init__(self, engine: FastAPI):
        self.engine = httpx.ASGITransport(app=engine)
        self.calls: list[str] = []

    async def handle_async_request(self, request):
        self.calls.append(request.url.host)
        if request.url.host == "placeholder-base":
            return await self.engine.handle_async_request(request)
        if request.url.host == "geocoding.geo.census.gov":
            await request.aread()
            response = census_answer(request)
            response.stream = httpx.ByteStream(response.content)
            return response
        raise AssertionError("live network call: " + request.url.host)


class Mailer:
    sent: list[dict] = []
    fail: type[BaseException] | None = None

    def __init__(self, host, port, username, password, sender):
        self.sender = sender

    async def send(self, letter):
        if Mailer.fail:
            raise Mailer.fail()
        Mailer.sent.append({**letter, "from": self.sender})


@pytest_asyncio.fixture
async def journey(command_pool, monkeypatch):
    pool = command_pool
    monkeypatch.setenv("TANK_KEY", "placeholder-base-key")
    monkeypatch.setenv("TANK_KEY_BASE", "placeholder-base-key")
    monkeypatch.setenv("TANK_KEY_RIG", "placeholder-rig-key")
    engine = FastAPI()
    transfer.register(engine)
    corridor = Corridor(engine)
    http = httpx.AsyncClient(transport=corridor)
    runtime = SimpleNamespace(TANK_API_KEY="placeholder-workspace-key", box_region=lambda: "us-east",
                              _http=http, BASE_AGENT_URL="http://placeholder-base", pool=lambda: pool)
    monkeypatch.setitem(sys.modules, "main", runtime)
    set_founders(monkeypatch, "placeholder-founder")
    monkeypatch.setattr(command, "db", lambda: pool)
    monkeypatch.setattr(ffl_dealers, "db", lambda: pool)
    monkeypatch.setattr(ffl_dealers, "today", lambda: TODAY)
    import trigger_bot_shared
    Mailer.sent, Mailer.fail = [], None
    monkeypatch.setattr(trigger_bot_shared, "SmtpMailer", Mailer)
    rows = reference.parse_file((FIXTURES / "atf-kansas-city.tsv").read_bytes())
    file_id = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO tank.base_reference_files(id,owner_id,published_on,source_url,sha256,checked_at,row_count)
            VALUES($1,$2,$3,'https://www.atf.gov/firearms/listing-federal-firearms-licensees/complete',$4,now(),$5)""",
            file_id, PLATFORM, SNAPSHOT, "0" * 64, len(rows))
        await conn.executemany("""INSERT INTO tank.base_reference_entries(file_id,licence_key,licence_number,state,licence_type,name,address,raw)
            VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb)""", [(file_id, r["licence_key"], r["licence_number"], r["state"],
            r["licence_type"], r["name"], json.dumps(r["address"]), json.dumps(r["raw"])) for r in rows])
        for tenant in (TENANT, OTHER):
            await conn.execute("INSERT INTO tank.tenant_squad(tenant_id,agent,enabled_by) VALUES($1,'rig','placeholder-founder')", tenant)
        # Platform enrichment result (test data): Base holds a verified email for one dealer only.
        await conn.execute("""INSERT INTO tank.base_record_results(tenant_id,record_id,licence_key,state,licence_type,name,status,fields,
            source_revision,attempted_at,checked_at) VALUES($1,$2,'5-48-05600','KS','01','placeholder','done',$3::jsonb,'r',now(),now())""",
            PLATFORM, uuid.uuid4(), json.dumps({"email": {"value": ["placeholder@dealer.test"], "source_url": "https://placeholder.test/",
            "checked_at": "2026-04-01", "verified": True}}))
    counts = await ffl_dealers.locate_pass()
    app = FastAPI()
    app.include_router(ffl_dealers.router)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank")
    yield SimpleNamespace(pool=pool, client=client, corridor=corridor, counts=counts, file_id=file_id)
    await client.aclose()
    await http.aclose()


def workspace(tenant=TENANT, user="placeholder-client"):
    return {"x-tank-key": "placeholder-workspace-key", "x-tervory-tenant": str(tenant), "x-tervory-user": user}


ROOM = {"x-tank-key": "placeholder-rig-key"}


@pytest.mark.asyncio
async def test_locations_geocode_once_and_keep_unmatched_rows(journey):
    assert journey.counts == {"geocoded": 9, "refreshed": 0, "no_match": 1}
    async with journey.pool.acquire() as conn:
        rows = {r["licence_key"]: r for r in await conn.fetch("SELECT * FROM tank.ffl_dealer_locations")}
        assert rows["5-48-05487"]["match"] == "no_match" and rows["5-48-05487"]["type_transfers"] is False
        assert rows["5-43-17943"]["expires_on"] == date(2026, 2, 28)
        # A renewal (new expiry in the number) refreshes facts only; a move re-geocodes.
        await conn.execute("UPDATE tank.base_reference_entries SET licence_number='5-48-209-01-8E-05600' WHERE licence_key='5-48-05600'")
        await conn.execute("""UPDATE tank.base_reference_entries SET address=jsonb_set(address,'{street}','"551 FOREST AVE"')
            WHERE licence_key='5-48-01732'""")
    journey.corridor.calls.clear()
    assert await ffl_dealers.locate_pass() == {"geocoded": 1, "refreshed": 1, "no_match": 0}
    assert journey.corridor.calls.count("geocoding.geo.census.gov") == 1
    assert await ffl_dealers.locate_pass() == {"geocoded": 0, "refreshed": 0, "no_match": 0}
    async with journey.pool.acquire() as conn:
        renewed = await conn.fetchrow("SELECT * FROM tank.ffl_dealer_locations WHERE licence_key='5-48-05600'")
        assert renewed["expires_on"] == date(2028, 5, 31) and renewed["lat"] == rows["5-48-05600"]["lat"]


@pytest.mark.asyncio
async def test_nearest_offers_only_home_state_dealers_near_a_state_line(journey, caplog):
    caplog.set_level(logging.INFO, logger="tank.ffl")
    answer = await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(), json={"address": BUYER})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["status"] == "found" and body["state_check"]["state"] == "KS"
    names = [d["name"] for d in body["dealers"]]
    # Missouri shops sit closer across State Line Road; none is offered. Type 06 and the far row never appear.
    assert all(d["premises"]["state"] == "KS" for d in body["dealers"])
    assert names == ["A&D TACTICAL", "LITTLE JOES PAWN & GUN EAST", "LITTLE JOE'S PAWN & GUN", "BASS PRO OUTDOOR WORLD 408"]
    lat, lon = 39.06, -94.615
    randolph = 3958.8 * 2 * math.asin(math.sqrt(math.sin(math.radians(39.104 - lat) / 2) ** 2 + math.cos(math.radians(lat))
                                                * math.cos(math.radians(39.104)) * math.sin(math.radians(-94.570 - lon) / 2) ** 2))
    assert randolph < body["dealers"][0]["distance_miles"]  # the Missouri shop is nearer, and still not offered
    distances = [d["distance_miles"] for d in body["dealers"]]
    assert distances == sorted(distances) and distances[0] < 5
    bass = next(d for d in body["dealers"] if d["licence_key"] == "5-48-05600")
    assert bass["has_email"] is True and bass["phone"] == "4178735598" and "email" not in bass
    assert set(bass) == {"licence_key", "name", "premises", "phone", "has_email", "distance_miles"}
    capped = await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(),
                                       json={"address": BUYER, "limit": 2})
    assert [d["licence_key"] for d in capped.json()["dealers"]] == ["5-48-05985", "5-48-06199"]
    close = await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(), json={"address": BUYER, "radius_miles": 6})
    assert [d["licence_key"] for d in close.json()["dealers"]] == ["5-48-05985"]
    far = await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(), json={"address": BUYER, "radius_miles": 1})
    assert far.json() == {"status": "no_dealers", "state_check": far.json()["state_check"], "dealers": []}
    none = await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(), json={"address": "1 Nowhere Rd, Nowhere"})
    assert none.json() == {"status": "address_not_found", "dealers": []}
    too_many = await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(), json={"address": BUYER, "limit": 26})
    assert too_many.status_code == 422
    logged = " ".join(r.getMessage() for r in caplog.records if r.name == "tank.ffl")
    assert "zip3=662 results=4" in logged and "Placeholder" not in logged and "4900" not in logged


@pytest.mark.asyncio
async def test_buyer_address_is_not_stored_anywhere(journey):
    await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(), json={"address": BUYER})
    async with journey.pool.acquire() as conn:
        tables = await conn.fetch("""SELECT table_schema,table_name FROM information_schema.tables
            WHERE table_type='BASE TABLE' AND table_schema NOT IN ('pg_catalog','information_schema')""")
        for table in tables:
            found = await conn.fetchval(f'SELECT count(*) FROM "{table["table_schema"]}"."{table["table_name"]}" t WHERE t::text ILIKE $1',
                                        "%4900 Placeholder%")
            assert found == 0, table["table_name"]


@pytest.mark.asyncio
async def test_banned_item_stops_before_the_dealer_step_and_unknown_is_marked(journey):
    rule = {"state": "KS", "item_class": "sbs", "rule": "banned", "citation_url": "https://placeholder.ks.gov/statute",
            "citation": "placeholder citation", "as_of": "2026-01-01", "confirmed_by": "placeholder counsel", "confirmed_on": "2026-01-02"}
    assert (await journey.client.post("/v1/access/ffl/state-rules", headers=workspace(), json={"rules": [rule]})).status_code == 403
    unofficial = await journey.client.post("/v1/access/ffl/state-rules", headers=workspace(user="placeholder-founder"),
                                           json={"rules": [{**rule, "citation_url": "https://placeholder.example.com/"}]})
    assert unofficial.status_code == 422
    saved = await journey.client.post("/v1/access/ffl/state-rules", headers=workspace(user="placeholder-founder"), json={"rules": [rule]})
    assert saved.json() == {"saved": 1}
    banned = (await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(),
                                        json={"address": BUYER, "item_classes": ["none", "sbs"]})).json()
    assert banned["status"] == "item_banned_in_state" and banned["dealers"] == [] and banned["state_check"]["banned"] == ["sbs"]
    search = (await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(),
                                        json={"query": "pawn", "state": "KS", "item_classes": ["sbs"]})).json()
    assert search["status"] == "item_banned_in_state" and search["dealers"] == []
    order = {"order_reference": "placeholder-order-ban", "licence_key": "5-48-06199", "reply_hours": 48,
             "buyer": {"name": "Placeholder Buyer", "phone": "5550100000", "state": "KS"}, "item_classes": ["sbs"]}
    refused = await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order)
    assert refused.status_code == 409 and refused.json()["detail"] == "item_banned_in_state"
    # Suppressor in KS has no confirmed row: dealers are shown, never assumed legal, and the order is marked.
    unknown = (await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(),
                                         json={"address": BUYER, "item_classes": ["suppressor"]})).json()
    assert unknown["dealers"] and unknown["state_check"]["client_check"] is True
    assert unknown["state_check"]["items"] == [{"item_class": "suppressor", "rule": "unknown", "citation_url": None, "as_of": None}]
    created = await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json={**order, "item_classes": ["suppressor"]})
    assert created.json()["transfer"]["state_check"]["client_check"] is True
    # An unconfirmed row is still unknown.
    async with journey.pool.acquire() as conn:
        await conn.execute("""INSERT INTO tank.ffl_state_rules(state,item_class,rule,citation_url,citation,as_of,saved_by)
            VALUES('KS','aow','allowed','https://placeholder.ks.gov/aow','placeholder','2026-01-01','placeholder')""")
    aow = (await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(), json={"address": BUYER, "item_classes": ["aow"]})).json()
    assert aow["state_check"]["items"][0]["rule"] == "unknown"
    machine_gun = await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(),
                                            json={"address": BUYER, "item_classes": ["machine_gun"]})
    assert machine_gun.status_code == 422


@pytest.mark.asyncio
async def test_search_pages_by_name_city_and_zip_in_the_home_state(journey):
    first = (await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(),
                                       json={"query": "kansas", "state": "KS", "page_size": 2})).json()
    second = (await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(),
                                        json={"query": "kansas", "state": "KS", "page_size": 2, "page": 2})).json()
    assert first["total"] == second["total"] == 4 and len(first["dealers"]) == len(second["dealers"]) == 2
    assert not {d["licence_key"] for d in first["dealers"]} & {d["licence_key"] for d in second["dealers"]}
    assert all("distance_miles" not in d for d in first["dealers"])
    zipped = (await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(), json={"query": "66111", "state": "KS"})).json()
    assert [d["licence_key"] for d in zipped["dealers"]] == ["5-48-05600"]
    named = (await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(), json={"query": "national pawn", "state": "MO"})).json()
    assert [d["name"] for d in named["dealers"]] == ["NATIONAL PAWN"] and named["total"] == 1
    wildcard = (await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(), json={"query": "%%", "state": "KS"})).json()
    assert wildcard["total"] == 0
    cartridge = (await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(), json={"query": "meister", "state": "KS"})).json()
    assert cartridge["dealers"] == []  # ammunition-only licence


@pytest.mark.asyncio
@pytest.mark.parametrize("number,result", [("5-48-209-01-7E-05600", "found"), ("5-43-095-01-6B-17943", "expired"),
                                           ("548125067G05487", "wrong_type"), ("5-48-209-01-7E-99999", "not_found"),
                                           ("5-48-209-01-7I-05600", "invalid")])
async def test_dealer_buyer_verifies_their_own_licence(journey, number, result):
    answer = await journey.client.post("/v1/access/ffl/dealers/verify", headers=ROOM,
                                       json={"tenant_id": str(TENANT), "licence_number": number})
    assert answer.status_code == 200, answer.text
    assert answer.json()["result"] == result


@pytest.mark.asyncio
async def test_room_and_workspace_callers_are_tenant_bound_and_rate_limited(journey):
    assert (await journey.client.post("/v1/access/ffl/dealers/nearest", json={"address": BUYER})).status_code == 401
    assert (await journey.client.post("/v1/access/ffl/dealers/nearest", headers=ROOM, json={"address": BUYER})).status_code == 422
    stranger = uuid.uuid4()
    assert (await journey.client.post("/v1/access/ffl/dealers/nearest", headers=ROOM,
                                      json={"tenant_id": str(stranger), "address": BUYER})).status_code == 403
    assert (await journey.client.post("/v1/access/ffl/dealers/nearest", headers=workspace(),
                                      json={"tenant_id": str(OTHER), "address": BUYER})).status_code == 403
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=ROOM, json={})).status_code == 401
    async with journey.pool.acquire() as conn:
        await conn.execute("""INSERT INTO tank.ffl_lookup_limits(tenant_id,route,window_start,hits)
            VALUES($1,'search',date_trunc('minute',now()),$2)""", TENANT, ffl_dealers.LOOKUPS_PER_MINUTE)
    limited = await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(), json={"query": "pawn", "state": "KS"})
    assert limited.status_code == 429
    other = await journey.client.post("/v1/access/ffl/dealers/search", headers=workspace(OTHER), json={"query": "pawn", "state": "KS"})
    assert other.status_code == 200


def order(**changes):
    return {"order_reference": "placeholder-order-1", "licence_key": "5-48-05600", "reply_hours": 48, "item_classes": [],
            "buyer": {"name": "Placeholder Buyer", "email": "buyer@placeholder.test", "state": "KS"}, **changes}


def mail_env(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "placeholder-smtp")
    monkeypatch.setenv("FFL_TRANSFER_SENDERS", json.dumps({str(TENANT): "orders@placeholder.test"}))
    monkeypatch.setenv("FFL_TRANSFER_REPLY_TO", json.dumps({str(TENANT): "help@placeholder.test"}))
    monkeypatch.setenv("FFL_TRANSFER_LINK_KEY", KEY)
    monkeypatch.setenv("FFL_TRANSFER_DECISION_URL", "https://placeholder.test/ffl/decision")


def token(letter, action):
    return re.search(rf"placeholder {action}_label (\S+)", letter["text"])[1].split("token=")[1]


@pytest.mark.asyncio
async def test_send_refuses_until_every_wording_key_and_sender_setting_is_set(journey, monkeypatch):
    assert set(ffl_transfer_wording.missing()) == set(ffl_transfer_wording.WORDING)  # nothing approved yet
    refused = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())).json()
    assert refused == {"status": "wording_not_approved", "missing": sorted(ffl_transfer_wording.WORDING)}
    monkeypatch.setattr(ffl_transfer_wording, "WORDING", WORDS)
    unset = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())).json()
    assert unset == {"status": "mail_not_configured", "missing": ["FFL_TRANSFER_DECISION_URL", "FFL_TRANSFER_LINK_KEY",
                                                                  "FFL_TRANSFER_SENDERS", "SMTP_HOST"]}
    async with journey.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM tank.ffl_transfer_requests") == 0
    assert Mailer.sent == []


@pytest.mark.asyncio
async def test_transfer_lifecycle_links_resend_and_tenant_boundary(journey, monkeypatch):
    monkeypatch.setattr(ffl_transfer_wording, "WORDING", WORDS)
    mail_env(monkeypatch)
    created = await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())
    assert created.status_code == 200, created.text
    item = created.json()["transfer"]
    assert item["status"] == "requested" and item["channel"] == "email" and item["mail_state"] == "sent"
    assert item["ezcheck"] == {"url": "https://fflezcheck.atf.gov", "first_three": "5-48", "last_five": "05600",
                               "licence_number": "5-48-209-01-7E-05600", "expires_on": "2027-05-31",
                               "checked_by_client": False, "checked_at": None}
    letter = Mailer.sent[-1]
    assert letter["to"] == "placeholder@dealer.test" and letter["from"] == "orders@placeholder.test"
    assert letter["reply_to"] == "help@placeholder.test" and "placeholder-order-1" in letter["subject"]
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())).json()["detail"] == "order_has_open_request"
    # Other tenants cannot read or act on it.
    assert (await journey.client.get(f"/v1/access/ffl/transfers/{item['id']}", headers=workspace(OTHER))).status_code == 404
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/resend", headers=workspace(OTHER))).status_code == 404
    assert (await journey.client.get("/v1/access/ffl/transfers", headers=workspace(OTHER))).json() == {"transfers": []}
    # Resend: new links, the old ones stop working, then the limit holds.
    first = token(letter, "accept")
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/resend", headers=workspace())).json()["transfer"]["send_count"] == 2
    assert (await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": first})).json()["detail"] == "link_expired"
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/resend", headers=workspace())).status_code == 200
    limit = await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/resend", headers=workspace())
    assert limit.status_code == 429 and limit.json()["detail"] == "resend_limit"
    # Tampered, then accepted once, then reused.
    latest = Mailer.sent[-1]
    tampered = token(latest, "accept")[:-2] + "AA"
    assert (await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": tampered})).status_code == 403
    accepted = await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": token(latest, "accept")},
                                         headers={"user-agent": "placeholder-mail-client", "x-forwarded-for": "8.8.8.8"})
    assert accepted.json() == {"status": "accepted"}
    reused = await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": token(latest, "decline")})
    assert reused.status_code == 409 and reused.json()["detail"] == "link_used"
    async with journey.pool.acquire() as conn:
        event = await conn.fetchrow("SELECT * FROM tank.ffl_transfer_events WHERE kind='accepted'")
        assert event["user_agent"] == "placeholder-mail-client" and event["at"] is not None
        assert event["ip_class"] == "8.8.8.0/24"
        kinds = [r["kind"] for r in await conn.fetch("SELECT kind FROM tank.ffl_transfer_events ORDER BY at,kind")]
    assert kinds.count("sent") == 1 and kinds.count("resent") == 2 and "accepted" in kinds
    # The client records the eZ Check they did themselves; Tank never submits to it.
    checked = (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/ezcheck", headers=workspace())).json()
    assert checked["transfer"]["ezcheck"]["checked_by_client"] is True
    assert all(host != "fflezcheck.atf.gov" for host in journey.corridor.calls)


@pytest.mark.asyncio
async def test_decline_expired_link_no_reply_and_call_channel(journey, monkeypatch):
    monkeypatch.setattr(ffl_transfer_wording, "WORDING", WORDS)
    mail_env(monkeypatch)
    created = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="placeholder-order-2"))).json()
    declined = await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": token(Mailer.sent[-1], "decline")})
    assert declined.json() == {"status": "declined"}
    # Expired link: signed expiry in the past.
    stale = ffl_dealers.sign(KEY, {"t": str(TENANT), "r": created["transfer"]["id"], "n": "x", "a": "accept", "e": 1})
    assert (await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": stale})).json()["detail"] == "link_expired"
    # No reply after the client's set time.
    again = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="placeholder-order-3"))).json()
    letter = Mailer.sent[-1]
    async with journey.pool.acquire() as conn:
        await conn.execute("UPDATE tank.ffl_transfer_requests SET reply_by=now()-interval '1 minute' WHERE id=$1", uuid.UUID(again["transfer"]["id"]))
        await conn.execute("UPDATE tank.ffl_transfer_links SET expires_at=now()+interval '1 day' WHERE request_id=$1", uuid.UUID(again["transfer"]["id"]))
    listed = (await journey.client.get("/v1/access/ffl/transfers", headers=workspace(), params={"order_reference": "placeholder-order-3"})).json()
    assert listed["transfers"][0]["status"] == "no_reply"
    late = await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": token(letter, "accept")})
    assert late.status_code == 409 and late.json()["detail"] == "link_expired"
    # No dealer email on file: the request is a phone call and the status tracks it.
    call = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(),
                                      json=order(order_reference="placeholder-order-4", licence_key="5-48-06199"))).json()
    assert call["transfer"]["channel"] == "call" and call["transfer"]["dealer"]["phone"] == "9132878922"
    assert call["transfer"]["sends_left"] == 0
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{call['transfer']['id']}/resend", headers=workspace())).status_code == 409
    logged = (await journey.client.post(f"/v1/access/ffl/transfers/{call['transfer']['id']}/call", headers=workspace(),
                                        json={"outcome": "accepted"})).json()
    assert logged["status"] == "accepted"
    # Out-of-state, expired and ammunition-only dealers cannot be chosen.
    for key, reason in (("5-43-10932", "dealer_out_of_state"), ("5-43-17943", "dealer_not_eligible"), ("5-48-05487", "dealer_not_eligible")):
        refused = await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="placeholder-order-5", licence_key=key))
        assert refused.json()["detail"] == reason


@pytest.mark.asyncio
async def test_uncertain_smtp_is_not_resent_silently(journey, monkeypatch):
    monkeypatch.setattr(ffl_transfer_wording, "WORDING", WORDS)
    mail_env(monkeypatch)
    Mailer.fail = TimeoutError
    created = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="placeholder-order-6"))).json()
    assert created["transfer"]["mail_state"] == "uncertain" and Mailer.sent == []


def test_schema_region_and_rls_rollout_text():
    schema = (ROOT / "tank/schema.sql").read_text()
    block = schema[schema.index("-- BEGIN base"):schema.index("-- END base")]
    for table in ("ffl_lookup_limits", "ffl_transfer_requests", "ffl_transfer_links", "ffl_transfer_events"):
        assert f"CREATE TABLE IF NOT EXISTS tank.{table}" in block and f"'{table}'" in block
    assert "FORCE ROW LEVEL SECURITY" in block and "AS RESTRICTIVE" in block
    assert "DROP " not in block and "RENAME" not in block


@pytest.mark.asyncio
async def test_rls_on_every_new_tenant_table(command_pool):
    async with command_pool.acquire() as conn:
        await conn.execute("ALTER TABLE tank.ledger ENABLE ROW LEVEL SECURITY")
        schema = (ROOT / "tank/schema.sql").read_text()
        await conn.execute(schema)
        await conn.execute(schema)
        tables = ("ffl_lookup_limits", "ffl_transfer_requests", "ffl_transfer_links", "ffl_transfer_events")
        rows = await conn.fetch("SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class WHERE relname = ANY($1::text[])", list(tables))
        assert len(rows) == 4 and all(r["relrowsecurity"] and r["relforcerowsecurity"] for r in rows)
        await conn.execute("DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='placeholder_ffl_reader') THEN "
                           "CREATE ROLE placeholder_ffl_reader NOSUPERUSER NOBYPASSRLS; END IF; END $$")
        await conn.execute("GRANT USAGE ON SCHEMA tank TO placeholder_ffl_reader")
        await conn.execute("GRANT SELECT,INSERT ON " + ",".join("tank." + t for t in tables) + " TO placeholder_ffl_reader")
        ids = {}
        for tenant in (TENANT, OTHER):
            ids[tenant] = await conn.fetchval("""INSERT INTO tank.ffl_transfer_requests(tenant_id,order_reference,licence_key,licence_number,
                dealer_name,channel,buyer,status,reply_by,created_by) VALUES($1,'placeholder','5-48-05600','5-48-209-01-7E-05600',
                'placeholder','call','{}','requested',now(),'placeholder') RETURNING id""", tenant)
            await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind) VALUES($1,$2,'called')", tenant, ids[tenant])
            await conn.execute("INSERT INTO tank.ffl_transfer_links(tenant_id,request_id,nonce,expires_at) VALUES($1,$2,$3,now())",
                               tenant, ids[tenant], str(tenant))
            await conn.execute("INSERT INTO tank.ffl_lookup_limits(tenant_id,route,window_start,hits) VALUES($1,'search',now(),1)", tenant)
        async with conn.transaction():
            await conn.execute("SET LOCAL ROLE placeholder_ffl_reader")
            await conn.execute("SELECT set_config('app.tenant_id',$1,true)", str(TENANT))
            for table in tables:
                assert {r["tenant_id"] for r in await conn.fetch(f"SELECT tenant_id FROM tank.{table}")} == {TENANT}, table
            with pytest.raises(__import__("asyncpg").InsufficientPrivilegeError):
                async with conn.transaction():
                    await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind) VALUES($1,$2,'called')", OTHER, ids[OTHER])
