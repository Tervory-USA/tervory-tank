"""FFL dealers for a buyer's transfer: nearest, search, dealer-licence verify, transfer requests.

Access layer routes (/v1/access/ffl). Every client read and write is scoped to the calling
tenant. The platform ATF reference and the derived dealer locations are public facts.
Licence rules live in the FFL engine (agents/base/engines/ffl/transfer.py), reached through
Base's corridor. A buyer's address is used only to search: never stored, never logged
(only its ZIP3 and the result count are logged). No model is called anywhere here.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import smtplib
import socket
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator

import census_geocoder
from access import Body, parse
from command import Actor, authorized_actor, identity, key_matches
from tenant_db import tenant_scope
from vendor_meter import PLATFORM

log = logging.getLogger("tank.ffl")
EZCHECK_URL = "https://fflezcheck.atf.gov"
LOOKUPS_PER_MINUTE = 60
MAX_SENDS = 3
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

async def caller(request: Request, tenant_id: uuid.UUID | None, *, room_allowed: bool) -> Actor:
    """Workspace (signed-in client) or, for buyer lookups, the Rig room that hosts Zin.Zan."""
    if room_allowed and key_matches(request.headers.get("x-tank-key", ""), os.environ.get("TANK_KEY_RIG", "")):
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
DEALER = f"""SELECT e.licence_key,e.licence_number,e.name AS licence_name,e.state,e.address,l.lat,l.lon,l.match,l.expires_on,
    coalesce((SELECT nullif(btrim(value),'') FROM {_RAW} WHERE {_KEY} IN ('{BUSINESS_KEY}','') AND btrim(value)<>'' LIMIT 1),e.name) AS name,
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


def dealer_out(row: Any, *, miles: float | None = None) -> dict[str, Any]:
    address = obj(row["address"]) or {}
    result = {"licence_key": row["licence_key"], "name": row["name"],
              "premises": {key: address.get(key, "") for key in ("street", "city", "state", "zip")},
              "phone": phone(row["phone"]), "has_email": dealer_email(row["email"]) is not None}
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
            point = await census_geocoder.geocode_line(runtime()._http, body.address)
        except census_geocoder.GeocoderUnavailable:
            raise HTTPException(503, "geocoder_unavailable") from None
        if point["lat"] is None or point.get("state") not in STATES:
            log.info("ffl nearest zip3=%s results=%d", zip3(body.address), 0)
            return {"status": "address_not_found", "dealers": []}
        state = point["state"]
        async with db().acquire() as conn:
            check = await state_check(conn, state, body.item_classes)
            if check["banned"]:
                log.info("ffl nearest zip3=%s results=%d", zip3(point.get("zip") or body.address), 0)
                return {"status": "item_banned_in_state", "state_check": check, "dealers": []}
            file = await latest_file(conn)
            rows = [] if file is None else await conn.fetch(f"""SELECT * FROM (SELECT d.*,
                3958.8*2*asin(least(1.0,sqrt(power(sin(radians(d.lat-$4::float8)/2),2)+cos(radians($4::float8))*cos(radians(d.lat))
                *power(sin(radians(d.lon-$5::float8)/2),2)))) AS miles FROM ({DEALER} AND l.lat BETWEEN $4::float8-$6::float8 AND $4::float8+$6::float8
                AND l.lon BETWEEN $5::float8-$7::float8 AND $5::float8+$7::float8 AND e.state=$9::text) d) ranked
                WHERE miles <= $8::float8 ORDER BY miles,licence_key LIMIT $10::int""",
                PLATFORM, file["id"], today(), point["lat"], point["lon"], body.radius_miles / 69.0,
                body.radius_miles / max(69.172 * abs(math.cos(math.radians(point["lat"]))), 1.0),
                body.radius_miles, state, body.limit)
    dealers = [dealer_out(row, miles=row["miles"]) for row in rows]
    log.info("ffl nearest zip3=%s results=%d", zip3(point.get("zip") or body.address), len(dealers))
    return {"status": "found" if dealers else "no_dealers", "state_check": check, "dealers": dealers}


class Search(Body):
    tenant_id: uuid.UUID | None = None
    query: str = Field(min_length=2, max_length=80)
    state: str = Field(pattern=r"^[A-Z]{2}$")
    item_classes: list[ItemClass] = Field(default_factory=list, max_length=50)
    page: int = Field(default=1, ge=1, le=200)
    page_size: int = Field(default=10, ge=1, le=25)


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
            "dealers": [dealer_out(row) for row in rows]}


class Verify(Body):
    tenant_id: uuid.UUID | None = None
    licence_number: str = Field(min_length=15, max_length=40)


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
            row = await conn.fetchrow("""SELECT licence_key,licence_number,licence_type,name,state,address
                FROM tank.base_reference_entries WHERE file_id=$1 AND licence_key=$2""", file["id"], entered["licence_key"])
        if row is None:
            return {"result": "not_found"}
        facts = (await engine_facts([row["licence_number"]], file["published_on"], today()))[0]
    result = "found" if facts["transfers"] else "expired" if facts["reason"] == "expired" else "wrong_type"
    address = obj(row["address"]) or {}
    return {"result": result, "licence_type": row["licence_type"], "expires_on": facts["expires_on"],
            "active": facts["reason"] not in {"expired", "expiry_unknown"}, "type_transfers": facts["type_transfers"],
            "number_matches": entered["licence_number"] == row["licence_number"], "name": row["name"],
            "premises": {key: address.get(key, "") for key in ("street", "city", "state", "zip")}}


# --- transfer requests ---------------------------------------------------------------------

class Buyer(Body):
    name: str = Field(min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    state: str = Field(pattern=r"^[A-Z]{2}$")

    @model_validator(mode="after")
    def contact(self):
        if not (self.email or self.phone) or any(c in (self.name + (self.email or "") + (self.phone or "")) for c in "\r\n"):
            raise ValueError("contact")
        return self


class NewTransfer(Body):
    order_reference: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._:/#-]+$")
    licence_key: str = Field(pattern=r"^\d-\d{2}-\d{5}$")
    buyer: Buyer
    item_classes: list[ItemClass] = Field(default_factory=list, max_length=50)
    reply_hours: int = Field(ge=1, le=720)


def mail_settings(tenant: uuid.UUID) -> tuple[dict[str, Any] | None, list[str]]:
    def mapping(name: str) -> str:
        try:
            value = json.loads(os.environ.get(name) or "{}")
        except ValueError:
            return ""
        found = value.get(str(tenant)) if isinstance(value, dict) else None
        return found.strip() if isinstance(found, str) and "@" in found and not any(c in found for c in "\r\n") else ""
    values = {"SMTP_HOST": os.environ.get("SMTP_HOST", "").strip(), "FFL_TRANSFER_SENDERS": mapping("FFL_TRANSFER_SENDERS"),
              "FFL_TRANSFER_LINK_KEY": os.environ.get("FFL_TRANSFER_LINK_KEY", ""),
              "FFL_TRANSFER_DECISION_URL": os.environ.get("FFL_TRANSFER_DECISION_URL", "").strip()}
    url = urlsplit(values["FFL_TRANSFER_DECISION_URL"])
    if url.scheme != "https" or not url.hostname or url.query or url.fragment:
        values["FFL_TRANSFER_DECISION_URL"] = ""
    if len(values["FFL_TRANSFER_LINK_KEY"]) < 32:
        values["FFL_TRANSFER_LINK_KEY"] = ""
    missing = sorted(name for name, value in values.items() if not value)
    if missing:
        return None, missing
    return {**values, "reply_to": mapping("FFL_TRANSFER_REPLY_TO"),
            "port": int(os.environ.get("SMTP_PORT") or "587"), "user": os.environ.get("SMTP_USER", "").strip(),
            "password": os.environ.get("SMTP_PASSWORD", "")}, []


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign(key: str, claims: dict[str, Any]) -> str:
    payload = b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    return payload + "." + b64(hmac.new(key.encode(), payload.encode(), hashlib.sha256).digest())


def unsign(key: str, token: str) -> dict[str, Any] | None:
    try:
        payload, signature = token.split(".")
        expected = b64(hmac.new(key.encode(), payload.encode(), hashlib.sha256).digest())
        if not key or not hmac.compare_digest(expected, signature):
            return None
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return claims if isinstance(claims, dict) else None
    except (ValueError, TypeError):
        return None


def letter(wording: dict[str, str], request: Any, links: dict[str, str]) -> dict[str, str]:
    buyer = obj(request["buyer"])
    contact = " ".join(part for part in (buyer.get("email"), buyer.get("phone")) if part)
    lines = [wording["intro"], "", f"{wording['order_label']} {request['order_reference']}",
             f"{wording['buyer_label']} {buyer['name']}", f"{wording['contact_label']} {contact}",
             f"{wording['licence_label']} {request['licence_number']}", "",
             f"{wording['accept_label']} {links['accept']}", f"{wording['decline_label']} {links['decline']}",
             wording["link_expiry_note"], "", wording["closing"]]
    return {"subject": f"{wording['subject']} {request['order_reference']}", "text": "\n".join(lines)}


async def send_letter(conn, actor: Actor, request: Any, settings: dict[str, Any], kind: str) -> str:
    from ffl_transfer_wording import WORDING
    from trigger_bot_shared import SmtpMailer
    nonce = secrets.token_urlsafe(24)
    await conn.execute("UPDATE tank.ffl_transfer_links SET expires_at=least(expires_at,now()) WHERE tenant_id=$1 AND request_id=$2 AND used_at IS NULL",
                       actor.tenant_id, request["id"])
    await conn.execute("INSERT INTO tank.ffl_transfer_links(tenant_id,request_id,nonce,expires_at) VALUES($1,$2,$3,$4)",
                       actor.tenant_id, request["id"], nonce, request["reply_by"])
    expiry = int(request["reply_by"].timestamp())
    links = {action: settings["FFL_TRANSFER_DECISION_URL"] + "?" + urlencode({"token": sign(settings["FFL_TRANSFER_LINK_KEY"],
             {"t": str(actor.tenant_id), "r": str(request["id"]), "n": nonce, "a": action, "e": expiry})})
             for action in ("accept", "decline")}
    mail = {**letter(WORDING, request, links), "to": request["dealer_email"], "reply_to": settings["reply_to"],
            "message_id": f"<ffl.{actor.tenant_id}.{request['id']}.{request['send_count'] + 1}@tervory.com>"}
    mailer = SmtpMailer(settings["SMTP_HOST"], settings["port"], settings["user"], settings["password"], settings["FFL_TRANSFER_SENDERS"])
    try:
        async with asyncio.timeout(30):
            await mailer.send(mail)
        state = "sent"
    except (smtplib.SMTPDataError, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPAuthenticationError,
            smtplib.SMTPConnectError, smtplib.SMTPHeloError, smtplib.SMTPNotSupportedError, ConnectionRefusedError, socket.gaierror):
        state = "failed"  # definitely not accepted
    except Exception:
        state = "uncertain"  # may have been accepted; never resent automatically
    await conn.execute("""UPDATE tank.ffl_transfer_requests SET mail_state=$3,send_count=send_count+1,last_sent_at=now(),
        updated_at=now() WHERE tenant_id=$1 AND id=$2""", actor.tenant_id, request["id"], state)
    await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind,actor) VALUES($1,$2,$3,$4)",
                       actor.tenant_id, request["id"], kind, actor.user_id)
    return state


async def expire_overdue(conn, tenant: uuid.UUID) -> None:
    rows = await conn.fetch("""UPDATE tank.ffl_transfer_requests SET status='no_reply',updated_at=now()
        WHERE tenant_id=$1 AND status='requested' AND reply_by <= now() RETURNING id""", tenant)
    for row in rows:
        await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind) VALUES($1,$2,'no_reply')", tenant, row["id"])


def transfer_out(row: Any) -> dict[str, Any]:
    key = row["licence_key"].split("-")
    return {"id": str(row["id"]), "order_reference": row["order_reference"], "status": row["status"],
            "channel": row["channel"], "mail_state": row["mail_state"], "send_count": row["send_count"],
            "sends_left": max(0, MAX_SENDS - row["send_count"]) if row["channel"] == "email" else 0,
            "dealer": {"licence_key": row["licence_key"], "name": row["dealer_name"], "phone": row["dealer_phone"],
                       "has_email": row["dealer_email"] is not None},
            "buyer": obj(row["buyer"]), "state_check": obj(row["state_check"]),
            "reply_by": row["reply_by"].isoformat(), "created_at": row["created_at"].isoformat(),
            # The client types these into ATF FFL eZ Check; Tank never submits to it.
            "ezcheck": {"url": EZCHECK_URL, "first_three": f"{key[0]}-{key[1]}", "last_five": key[2],
                        "licence_number": row["licence_number"],
                        "expires_on": row["licence_expires_on"].isoformat() if row["licence_expires_on"] else None,
                        "checked_by_client": row["ezcheck_confirmed_at"] is not None,
                        "checked_at": row["ezcheck_confirmed_at"].isoformat() if row["ezcheck_confirmed_at"] else None}}


async def create_transfer(request: Request) -> dict[str, Any]:
    from ffl_transfer_wording import missing as missing_wording
    actor = await caller(request, None, room_allowed=False)
    body = await parse(request, NewTransfer)
    if body.buyer.state not in STATES:
        raise HTTPException(422, "Check the fields. Nothing was changed.")
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            check = await state_check(conn, body.buyer.state, body.item_classes)
            if check["banned"]:
                raise HTTPException(409, "item_banned_in_state")
            file = await latest_file(conn)
            row = None if file is None else await conn.fetchrow(DEALER + " AND e.licence_key=$4::text", PLATFORM, file["id"], today(), body.licence_key)
        if row is None:
            raise HTTPException(409, "dealer_not_eligible")
        if row["state"] != body.buyer.state:
            raise HTTPException(409, "dealer_out_of_state")
        email = dealer_email(row["email"])
        settings = None
        if email:
            missing = missing_wording()
            if missing:
                return {"status": "wording_not_approved", "missing": missing}
            settings, absent = mail_settings(actor.tenant_id)
            if absent:
                return {"status": "mail_not_configured", "missing": absent}
        async with db().acquire() as conn:
            try:
                saved = await conn.fetchrow("""INSERT INTO tank.ffl_transfer_requests(tenant_id,order_reference,licence_key,
                    licence_number,licence_expires_on,dealer_name,dealer_phone,dealer_email,channel,buyer,item_classes,
                    state_check,status,reply_by,created_by) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11,$12::jsonb,
                    'requested',now()+make_interval(hours=>$13),$14) RETURNING *""",
                    actor.tenant_id, body.order_reference, row["licence_key"], row["licence_number"], row["expires_on"],
                    row["name"], phone(row["phone"]), email, "email" if email else "call",
                    json.dumps(body.buyer.model_dump()), sorted(set(body.item_classes)), json.dumps(check),
                    body.reply_hours, actor.user_id)
            except Exception as exc:
                if exc.__class__.__name__ == "UniqueViolationError":
                    raise HTTPException(409, "order_has_open_request") from None
                raise
            if email:
                await send_letter(conn, actor, saved, settings, "sent")
            saved = await conn.fetchrow("SELECT * FROM tank.ffl_transfer_requests WHERE tenant_id=$1 AND id=$2", actor.tenant_id, saved["id"])
    return {"status": saved["status"], "transfer": transfer_out(saved)}


async def owned(conn, actor: Actor, transfer_id: uuid.UUID, *, lock: bool = False) -> Any:
    row = await conn.fetchrow("SELECT * FROM tank.ffl_transfer_requests WHERE tenant_id=$1 AND id=$2" + (" FOR UPDATE" if lock else ""),
                              actor.tenant_id, transfer_id)
    if row is None:
        raise HTTPException(404, "Not found")
    return row


async def resend(request: Request, transfer_id: uuid.UUID) -> dict[str, Any]:
    from ffl_transfer_wording import missing as missing_wording
    actor = await caller(request, None, room_allowed=False)
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            await expire_overdue(conn, actor.tenant_id)
            row = await owned(conn, actor, transfer_id, lock=True)
            if row["channel"] != "email" or row["status"] != "requested":
                raise HTTPException(409, "not_resendable")
            if row["send_count"] >= MAX_SENDS:
                raise HTTPException(429, "resend_limit")
            missing = missing_wording()
            if missing:
                return {"status": "wording_not_approved", "missing": missing}
            settings, absent = mail_settings(actor.tenant_id)
            if absent:
                return {"status": "mail_not_configured", "missing": absent}
            await send_letter(conn, actor, row, settings, "resent")
            row = await owned(conn, actor, transfer_id)
    return {"status": row["status"], "transfer": transfer_out(row)}


class CallOutcome(Body):
    outcome: Literal["accepted", "declined"]


async def call_outcome(request: Request, transfer_id: uuid.UUID) -> dict[str, Any]:
    actor = await caller(request, None, room_allowed=False)
    body = await parse(request, CallOutcome)
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            await expire_overdue(conn, actor.tenant_id)
            row = await owned(conn, actor, transfer_id, lock=True)
            if row["channel"] != "call" or row["status"] != "requested":
                raise HTTPException(409, "not_open")
            await conn.execute("UPDATE tank.ffl_transfer_requests SET status=$3,updated_at=now() WHERE tenant_id=$1 AND id=$2",
                               actor.tenant_id, transfer_id, body.outcome)
            await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind,actor) VALUES($1,$2,'called',$3)",
                               actor.tenant_id, transfer_id, actor.user_id)
            row = await owned(conn, actor, transfer_id)
    return {"status": row["status"], "transfer": transfer_out(row)}


async def ezcheck_confirm(request: Request, transfer_id: uuid.UUID) -> dict[str, Any]:
    actor = await caller(request, None, room_allowed=False)
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            row = await owned(conn, actor, transfer_id, lock=True)
            if row["status"] != "accepted":
                raise HTTPException(409, "not_accepted")
            if row["ezcheck_confirmed_at"] is None:
                await conn.execute("""UPDATE tank.ffl_transfer_requests SET ezcheck_confirmed_at=now(),ezcheck_confirmed_by=$3,
                    updated_at=now() WHERE tenant_id=$1 AND id=$2""", actor.tenant_id, transfer_id, actor.user_id)
                await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind,actor) VALUES($1,$2,'ezcheck_confirmed',$3)",
                                   actor.tenant_id, transfer_id, actor.user_id)
            row = await owned(conn, actor, transfer_id)
    return {"status": row["status"], "transfer": transfer_out(row)}


async def transfers(request: Request) -> dict[str, Any]:
    actor = await caller(request, None, room_allowed=False)
    order = request.query_params.get("order_reference")
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            await expire_overdue(conn, actor.tenant_id)
            rows = await conn.fetch("""SELECT * FROM tank.ffl_transfer_requests WHERE tenant_id=$1
                AND ($2::text IS NULL OR order_reference=$2) ORDER BY created_at DESC,id LIMIT 100""", actor.tenant_id, order)
    return {"transfers": [transfer_out(row) for row in rows]}


async def transfer(request: Request, transfer_id: uuid.UUID) -> dict[str, Any]:
    actor = await caller(request, None, room_allowed=False)
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            await expire_overdue(conn, actor.tenant_id)
            row = await owned(conn, actor, transfer_id)
    return {"transfer": transfer_out(row)}


class Decision(Body):
    token: str = Field(min_length=20, max_length=1000)


def ip_class(request: Request) -> str:
    host = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(host)
        if not address.is_global:
            forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
            address = ipaddress.ip_address(forwarded) if forwarded else address
    except ValueError:
        return "unknown"
    if not address.is_global:
        return "private"
    prefix = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


async def decision(request: Request) -> dict[str, Any]:
    """Dealer's Accept or Decline. The signed single-use link is the only credential."""
    body = await parse(request, Decision)
    claims = unsign(os.environ.get("FFL_TRANSFER_LINK_KEY", ""), body.token)
    if claims is None or claims.get("a") not in {"accept", "decline"}:
        raise HTTPException(403, "link_invalid")
    try:
        tenant, request_id, nonce = uuid.UUID(str(claims["t"])), uuid.UUID(str(claims["r"])), str(claims["n"])
        expiry = int(claims["e"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(403, "link_invalid") from None
    if expiry <= int(datetime.now(timezone.utc).timestamp()):
        raise HTTPException(410, "link_expired")
    action = claims["a"]
    with tenant_scope(tenant):
        async with db().acquire() as conn:
            link = await conn.fetchrow("""SELECT * FROM tank.ffl_transfer_links WHERE tenant_id=$1 AND nonce=$2 AND request_id=$3
                FOR UPDATE""", tenant, nonce, request_id)
            if link is None:
                raise HTTPException(403, "link_invalid")
            if link["used_at"] is not None:
                raise HTTPException(409, "link_used")
            if link["expires_at"] <= datetime.now(timezone.utc):
                raise HTTPException(410, "link_expired")
            await expire_overdue(conn, tenant)
            row = await conn.fetchrow("SELECT status FROM tank.ffl_transfer_requests WHERE tenant_id=$1 AND id=$2 FOR UPDATE", tenant, request_id)
            if row is None or row["status"] != "requested":
                raise HTTPException(409, "link_used" if row and row["status"] in {"accepted", "declined"} else "link_expired")
            status = "accepted" if action == "accept" else "declined"
            await conn.execute("UPDATE tank.ffl_transfer_links SET used_at=now(),used_action=$3 WHERE tenant_id=$1 AND request_id=$2 AND used_at IS NULL",
                               tenant, request_id, action)
            await conn.execute("UPDATE tank.ffl_transfer_requests SET status=$3,updated_at=now() WHERE tenant_id=$1 AND id=$2",
                               tenant, request_id, status)
            await conn.execute("""INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind,ip_class,user_agent)
                VALUES($1,$2,$3,$4,$5)""", tenant, request_id, status, ip_class(request),
                (request.headers.get("user-agent") or "")[:300] or None)
    return {"status": status}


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
        raise HTTPException(403, "Only the founder may set state rules.")
    body = await parse(request, StateRules, limit=400_000)
    current = today()
    for rule in body.rules:
        if rule.state not in STATES or not official(rule.citation_url) or rule.as_of > current or rule.confirmed_on > current:
            raise HTTPException(422, "Each row needs an official state source, a past as-of date and counsel's confirmation.")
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
        raise HTTPException(403, "Only the founder may run this.")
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
router.add_api_route("/transfers", create_transfer, methods=["POST"])
router.add_api_route("/transfers", transfers, methods=["GET"])
router.add_api_route("/transfers/decision", decision, methods=["POST"])
router.add_api_route("/transfers/{transfer_id}", transfer, methods=["GET"])
router.add_api_route("/transfers/{transfer_id}/resend", resend, methods=["POST"])
router.add_api_route("/transfers/{transfer_id}/call", call_outcome, methods=["POST"])
router.add_api_route("/transfers/{transfer_id}/ezcheck", ezcheck_confirm, methods=["POST"])
router.add_api_route("/state-rules", save_state_rules, methods=["POST"])
router.add_api_route("/locations/run", run_locations, methods=["POST"])
