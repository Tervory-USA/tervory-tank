"""FFL transfer requests: the client's console asks the chosen dealer to take a buyer's transfer.

Access layer routes (/v1/access/ffl), scoped to the calling tenant. Workspace callers, plus the
Rig room that hosts Zin.Zan (its own key, tenant_id named) on two routes only: creating a transfer
and reading transfers by order_reference. Room calls are rate-limited like the dealer lookups.
Email wording is the approved Figma frame F (ffl_transfer_wording). The dealer answers through
a signed, single-use, expiring link. The ATF eZ Check is done by the client; Tank never submits to it.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import smtplib
import socket
import uuid
from datetime import date, datetime, timezone
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, ValidationError, model_validator

import ffl_dealers as dealers
import ffl_transfer_wording as wording
from access import Body, parse
from command import Actor
from tenant_db import tenant_scope
from vendor_meter import PLATFORM

EZCHECK_URL = "https://fflezcheck.atf.gov"
MAX_SENDS = 3
ORDER = r"^[A-Za-z0-9._:/#-]+$"


def clean(value: str | None) -> str | None:
    return " ".join(value.split()) if isinstance(value, str) and value.strip() else None


class Contact(Body):
    email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]{1,64}@[^@\s]{1,253}\.[A-Za-z]{2,63}$")
    phone: str | None = Field(default=None, max_length=40, pattern=r"^[0-9+(). -]{7,40}$")

    @model_validator(mode="after")
    def reachable(self):
        if not (self.email or self.phone):
            raise ValueError("contact")
        return self


class Buyer(Contact):
    name: str = Field(min_length=1, max_length=200)
    state: str = Field(pattern=r"^[A-Z]{2}$")


class Item(Body):
    name: str = Field(min_length=1, max_length=200)
    quantity: int = Field(ge=1, le=99)
    item_class: dealers.ItemClass = "none"


class OtherDealer(Contact):
    """A dealer the buyer named that is not in our list."""
    name: str = Field(min_length=1, max_length=200)
    licence_number: str = Field(min_length=15, max_length=40)
    state: str = Field(pattern=r"^[A-Z]{2}$")
    street: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=100)
    zip: str | None = Field(default=None, pattern=r"^\d{5}(-?\d{4})?$")


class NewTransfer(Body):
    tenant_id: uuid.UUID | None = None  # the Rig room names its tenant; a Workspace user may name only their own
    order_reference: str = Field(min_length=1, max_length=120, pattern=ORDER)
    licence_key: str | None = Field(default=None, pattern=r"^\d-\d{2}-\d{5}$")
    dealer: OtherDealer | None = None
    buyer: Buyer
    items: list[Item] = Field(min_length=1, max_length=50)
    reply_hours: int = Field(ge=1, le=720)

    @model_validator(mode="after")
    def one_dealer(self):
        if (self.licence_key is None) == (self.dealer is None):
            raise ValueError("dealer")
        return self


class Shipper(Body):
    client_name: str = Field(min_length=1, max_length=200)
    licence_number: str = Field(min_length=15, max_length=40)
    contact_email: str = Field(max_length=254, pattern=r"^[^@\s]{1,64}@[^@\s]{1,253}\.[A-Za-z]{2,63}$")
    contact_phone: str = Field(max_length=40, pattern=r"^[0-9+(). -]{7,40}$")


# --- signing, mail settings, letter -----------------------------------------------------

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


def premises(address: dict[str, Any]) -> str:
    place = " ".join(part for part in (address.get("state"), address.get("zip")) if part)
    return ", ".join(part for part in (address.get("street"), address.get("city"), place) if part)


def letter(request: Any, shipper: dict[str, Any], links: dict[str, str]) -> dict[str, str]:
    """Frame F, in order: title, intro, Order, Buyer, Shipping from, Accept, Decline, contact line."""
    w = wording.WORDING
    buyer = dealers.obj(request["buyer"])
    client = shipper["client_name"]
    contact = wording.CONTACT_SEPARATOR.join(part for part in (buyer.get("email"), buyer.get("phone")) if part)
    lines = [w["title"], "", w["intro"].format(client_name=client), "",
             w["order_heading"], w["order_line"].format(order_reference=request["order_reference"]),
             *(w["item_line"].format(product_name=item["name"], quantity=item["quantity"]) for item in dealers.obj(request["items"])), "",
             w["buyer_heading"], w["buyer_name_line"].format(buyer_name=buyer["name"]),
             w["buyer_contact_line"].format(buyer_contact=contact), "",
             w["shipping_heading"], w["shipping_name_line"].format(client_name=client),
             w["shipping_licence_line"].format(licence_number=shipper["licence_number"]),
             w["shipping_premises_line"].format(premises=premises(shipper["premises"])), "",
             w["accept"], links["accept"], "", w["decline"], links["decline"], "",
             w["contact_line"].format(client_name=client, client_email=shipper["contact_email"], client_phone=shipper["contact_phone"])]
    return {"subject": w["title"], "text": "\n".join(lines)}


async def shipper_record(conn, tenant: uuid.UUID) -> dict[str, Any] | None:
    """The client's own licence and premises come from the ATF reference, not from what was typed."""
    file = await dealers.latest_file(conn)
    if file is None:
        return None
    row = await conn.fetchrow("""SELECT s.client_name,s.contact_email,s.contact_phone,e.licence_number,e.address
        FROM tank.ffl_transfer_shippers s JOIN tank.base_reference_entries e ON e.file_id=$2 AND e.licence_key=s.licence_key
        WHERE s.tenant_id=$1""", tenant, file["id"])
    return {**dict(row), "premises": dealers.obj(row["address"]) or {}} if row else None


async def send_letter(conn, actor: Actor, request: Any, settings: dict[str, Any], shipper: dict[str, Any], kind: str) -> str:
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
    mail = {**letter(request, shipper, links), "to": request["dealer_email"], "reply_to": settings["reply_to"],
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


async def mail_ready(conn, tenant: uuid.UUID) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """(settings, shipper, refusal). Nothing is written while any piece is missing."""
    missing = wording.missing()
    if missing:
        return None, None, {"status": "wording_not_approved", "missing": missing}
    shipper = await shipper_record(conn, tenant)
    if shipper is None:
        return None, None, {"status": "shipper_not_set"}
    settings, absent = mail_settings(tenant)
    if absent:
        return None, None, {"status": "mail_not_configured", "missing": absent}
    return settings, shipper, None


# --- records ------------------------------------------------------------------------------

async def expire_overdue(conn, tenant: uuid.UUID) -> None:
    rows = await conn.fetch("""UPDATE tank.ffl_transfer_requests SET status='no_reply',updated_at=now()
        WHERE tenant_id=$1 AND status='requested' AND reply_by <= now() RETURNING id""", tenant)
    for row in rows:
        await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind) VALUES($1,$2,'no_reply')", tenant, row["id"])


def licence_check(row: Any) -> str:
    if row["ezcheck_confirmed_at"] is not None:
        return "ezcheck_confirmed"
    return "matched" if row["licence_on_record"] else "not_on_record"


def transfer_out(row: Any) -> dict[str, Any]:
    parts = re.fullmatch(r"(\d)-(\d{2})-\d{3}-\d{2}-[0-9A-Z]{2}-(\d{5})", row["licence_number"])
    check = licence_check(row)
    return {"id": str(row["id"]), "order_reference": row["order_reference"], "status": row["status"],
            "channel": row["channel"], "mail_state": row["mail_state"], "send_count": row["send_count"],
            "sends_left": max(0, MAX_SENDS - row["send_count"]) if row["channel"] == "email" else 0,
            "dealer": {"licence_key": row["licence_key"], "licence_number": row["licence_number"], "name": row["dealer_name"],
                       "state": row["dealer_state"], "premises": dealers.obj(row["dealer_premises"]),
                       "phone": row["dealer_phone"], "has_email": row["dealer_email"] is not None},
            "buyer": dealers.obj(row["buyer"]), "items": dealers.obj(row["items"]),
            "check_state_law": row["check_state_law"], "state_check": dealers.obj(row["state_check"]),
            "licence_check": check, "licence_check_label": wording.LICENCE_CHECK[check],
            "reply_by": row["reply_by"].isoformat(), "created_at": row["created_at"].isoformat(),
            # The client types these into ATF FFL eZ Check; Tank never submits to it.
            "ezcheck": {"url": EZCHECK_URL, "first_three": f"{parts[1]}-{parts[2]}" if parts else None,
                        "last_five": parts[3] if parts else None, "licence_number": row["licence_number"],
                        "expires_on": row["licence_expires_on"].isoformat() if row["licence_expires_on"] else None,
                        "checked_at": row["ezcheck_confirmed_at"].isoformat() if row["ezcheck_confirmed_at"] else None}}


async def resolve_dealer(conn, body: NewTransfer) -> dict[str, Any]:
    file = await dealers.latest_file(conn)
    if file is None:
        raise HTTPException(503, "reference_unavailable")
    key = body.licence_key
    other = body.dealer
    facts = None
    if other is not None:
        facts = (await dealers.engine_facts([other.licence_number], file["published_on"], dealers.today()))[0]
        if not facts.get("licence_key"):
            raise HTTPException(422, "licence_number_invalid")
        listed = await conn.fetchval("SELECT 1 FROM tank.base_reference_entries WHERE file_id=$1 AND licence_key=$2",
                                     file["id"], facts["licence_key"])
        key = facts["licence_key"] if listed else None
    if key is not None:
        row = await conn.fetchrow(dealers.DEALER + " AND e.licence_key=$4::text", PLATFORM, file["id"], dealers.today(), key)
        if row is None:
            raise HTTPException(409, "dealer_not_eligible")
        address = dealers.obj(row["address"]) or {}
        email = dealers.dealer_email(row["email"]) or (other.email.lower() if other and other.email else None)
        return {"licence_key": key, "licence_number": row["licence_number"], "expires_on": row["expires_on"], "on_record": True,
                "name": row["name"], "state": row["state"], "premises": {k: address.get(k, "") for k in ("street", "city", "state", "zip")},
                "phone": dealers.phone(row["phone"]) or (dealers.phone(other.phone) if other else None), "email": email}
    if not facts["transfers"]:
        raise HTTPException(409, "dealer_not_eligible")
    return {"licence_key": None, "licence_number": facts["licence_number"], "on_record": False,
            "expires_on": date.fromisoformat(facts["expires_on"]) if facts.get("expires_on") else None,
            "name": clean(other.name), "state": other.state,
            "premises": {"street": clean(other.street) or "", "city": clean(other.city) or "", "state": other.state, "zip": other.zip or ""},
            "phone": dealers.phone(other.phone), "email": other.email.lower() if other.email else None}


# --- routes ----------------------------------------------------------------------------------

async def workspace_actor(request: Request) -> Actor:
    return await dealers.caller(request, None, room_allowed=False)


ROOM_BODY_LIMIT = 16000


async def room_body(request: Request) -> tuple[bytes, uuid.UUID | None]:
    """The raw body and the tenant it names, read only when the Rig room's key is presented."""
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > ROOM_BODY_LIMIT:
            raise HTTPException(413, "Connection request is too large.")
    try:
        named = json.loads(bytes(data) or b"null")
        tenant = uuid.UUID(str(named["tenant_id"])) if isinstance(named, dict) and named.get("tenant_id") else None
    except (ValueError, TypeError):
        tenant = None
    return bytes(data), tenant


async def new_transfer(request: Request) -> tuple[Actor, NewTransfer, bool]:
    """(actor, body, room). Without a named tenant the room key is not a Workspace sign-in: 401."""
    if not dealers.room_key(request):
        actor = await workspace_actor(request)
        body = await parse(request, NewTransfer)
        if body.tenant_id not in {None, actor.tenant_id}:
            raise HTTPException(403, "This room is not enabled for this account.")
        return actor, body, False
    data, tenant = await room_body(request)
    if tenant is None:
        await workspace_actor(request)  # raises 401: the room key alone is not a Workspace caller
    actor = await dealers.caller(request, tenant, room_allowed=True)
    try:
        body = NewTransfer.model_validate_json(data)
    except (ValidationError, ValueError):
        raise HTTPException(422, "Check the connection fields and try again.") from None
    return actor, body, True


def room_tenant(request: Request) -> uuid.UUID | None:
    """tenant_id from the query, read only when the Rig room's key is presented."""
    if not dealers.room_key(request):
        return None
    try:
        return uuid.UUID(request.query_params.get("tenant_id") or "")
    except ValueError:
        return None


async def owned(conn, actor: Actor, transfer_id: uuid.UUID, *, lock: bool = False) -> Any:
    row = await conn.fetchrow("SELECT * FROM tank.ffl_transfer_requests WHERE tenant_id=$1 AND id=$2" + (" FOR UPDATE" if lock else ""),
                              actor.tenant_id, transfer_id)
    if row is None:
        raise HTTPException(404, "Not found")
    return row


async def save_shipper(request: Request) -> dict[str, Any]:
    actor = await workspace_actor(request)
    if not (actor.founder or actor.tenant_admin):
        raise HTTPException(403, "tenant_admin_only")
    body = await parse(request, Shipper)
    with tenant_scope(actor.tenant_id):
        async with dealers.db().acquire() as conn:
            file = await dealers.latest_file(conn)
        if file is None:
            raise HTTPException(503, "reference_unavailable")
        facts = (await dealers.engine_facts([body.licence_number], file["published_on"], dealers.today()))[0]
        async with dealers.db().acquire() as conn:
            listed = facts.get("licence_key") and await conn.fetchval(
                "SELECT 1 FROM tank.base_reference_entries WHERE file_id=$1 AND licence_key=$2", file["id"], facts["licence_key"])
            if not listed or not facts["transfers"]:
                raise HTTPException(409, "licence_not_eligible")
            await conn.execute("""INSERT INTO tank.ffl_transfer_shippers(tenant_id,client_name,licence_key,contact_email,contact_phone,updated_by)
                VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(tenant_id) DO UPDATE SET client_name=$2,licence_key=$3,contact_email=$4,
                contact_phone=$5,updated_by=$6,updated_at=now()""", actor.tenant_id, clean(body.client_name), facts["licence_key"],
                body.contact_email.lower(), clean(body.contact_phone), actor.user_id)
            return {"shipper": await shipper_out(conn, actor.tenant_id)}


async def shipper_out(conn, tenant: uuid.UUID) -> dict[str, Any] | None:
    record = await shipper_record(conn, tenant)
    return None if record is None else {key: record[key] for key in ("client_name", "contact_email", "contact_phone",
                                                                      "licence_number", "premises")}


async def shipper(request: Request) -> dict[str, Any]:
    actor = await workspace_actor(request)
    with tenant_scope(actor.tenant_id):
        async with dealers.db().acquire() as conn:
            return {"shipper": await shipper_out(conn, actor.tenant_id)}


async def create_transfer(request: Request) -> dict[str, Any]:
    actor, body, room = await new_transfer(request)
    if body.buyer.state not in dealers.STATES:
        raise HTTPException(422, "Check the fields. Nothing was changed.")
    classes = sorted({item.item_class for item in body.items})
    with tenant_scope(actor.tenant_id):
        async with dealers.db().acquire() as conn:
            if room:
                await dealers.limit(conn, actor.tenant_id, "transfers")
            from trigger_bank_transfer import transfer_gate
            await transfer_gate(conn, actor.tenant_id, body.order_reference)
            check = await dealers.state_check(conn, body.buyer.state, classes)
            if check["banned"]:
                raise HTTPException(409, "item_banned_in_state")
            dealer = await resolve_dealer(conn, body)
            if dealer["state"] != body.buyer.state:
                raise HTTPException(409, "dealer_out_of_state")
            settings = shipper_row = None
            if dealer["email"]:
                settings, shipper_row, refusal = await mail_ready(conn, actor.tenant_id)
                if refusal:
                    return refusal
            try:
                saved = await conn.fetchrow("""INSERT INTO tank.ffl_transfer_requests(tenant_id,order_reference,licence_key,
                    licence_number,licence_expires_on,licence_on_record,dealer_name,dealer_state,dealer_premises,dealer_phone,
                    dealer_email,channel,buyer,items,item_classes,state_check,check_state_law,status,reply_by,created_by)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11,$12,$13::jsonb,$14::jsonb,$15,$16::jsonb,$17,'requested',
                    now()+make_interval(hours=>$18),$19) RETURNING *""",
                    actor.tenant_id, body.order_reference, dealer["licence_key"], dealer["licence_number"], dealer["expires_on"],
                    dealer["on_record"], dealer["name"], dealer["state"], json.dumps(dealer["premises"]), dealer["phone"],
                    dealer["email"], "email" if dealer["email"] else "call",
                    json.dumps({**body.buyer.model_dump(exclude_none=True), "name": clean(body.buyer.name)}),
                    json.dumps([{**item.model_dump(), "name": clean(item.name)} for item in body.items]), classes,
                    json.dumps(check), check["client_check"], body.reply_hours, actor.user_id)
            except Exception as exc:
                if exc.__class__.__name__ == "UniqueViolationError":
                    raise HTTPException(409, "order_has_open_request") from None
                raise
            if dealer["email"]:
                await send_letter(conn, actor, saved, settings, shipper_row, "sent")
            saved = await owned(conn, actor, saved["id"])
    return {"status": saved["status"], "transfer": transfer_out(saved)}


async def resend(request: Request, transfer_id: uuid.UUID) -> dict[str, Any]:
    actor = await workspace_actor(request)
    with tenant_scope(actor.tenant_id):
        async with dealers.db().acquire() as conn:
            await expire_overdue(conn, actor.tenant_id)
            row = await owned(conn, actor, transfer_id, lock=True)
            if row["channel"] != "email" or row["status"] != "requested":
                raise HTTPException(409, "not_resendable")
            if row["send_count"] >= MAX_SENDS:
                raise HTTPException(429, "resend_limit")
            settings, shipper_row, refusal = await mail_ready(conn, actor.tenant_id)
            if refusal:
                return refusal
            await send_letter(conn, actor, row, settings, shipper_row, "resent")
            row = await owned(conn, actor, transfer_id)
    return {"status": row["status"], "transfer": transfer_out(row)}


class CallOutcome(Body):
    outcome: Literal["accepted", "declined"]


async def call_outcome(request: Request, transfer_id: uuid.UUID) -> dict[str, Any]:
    actor = await workspace_actor(request)
    body = await parse(request, CallOutcome)
    with tenant_scope(actor.tenant_id):
        async with dealers.db().acquire() as conn:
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
    """The console's "I checked it in FFL eZ Check" button."""
    actor = await workspace_actor(request)
    with tenant_scope(actor.tenant_id):
        async with dealers.db().acquire() as conn:
            row = await owned(conn, actor, transfer_id, lock=True)
            if row["status"] not in {"requested", "accepted"}:
                raise HTTPException(409, "not_open")
            if row["ezcheck_confirmed_at"] is None:
                await conn.execute("""UPDATE tank.ffl_transfer_requests SET ezcheck_confirmed_at=now(),ezcheck_confirmed_by=$3,
                    updated_at=now() WHERE tenant_id=$1 AND id=$2""", actor.tenant_id, transfer_id, actor.user_id)
                await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind,actor) VALUES($1,$2,'ezcheck_confirmed',$3)",
                                   actor.tenant_id, transfer_id, actor.user_id)
            row = await owned(conn, actor, transfer_id)
    return {"status": row["status"], "transfer": transfer_out(row)}


async def transfers(request: Request) -> dict[str, Any]:
    tenant = room_tenant(request)
    order = request.query_params.get("order_reference")
    flagged = request.query_params.get("check_state_law") == "true"
    if tenant is None:
        actor = await workspace_actor(request)
    else:
        actor = await dealers.caller(request, tenant, room_allowed=True)
        if not order or len(order) > 120 or not re.fullmatch(ORDER, order):
            raise HTTPException(422, "order_reference_required")  # the room reads one order at a time
    with tenant_scope(actor.tenant_id):
        async with dealers.db().acquire() as conn:
            if tenant is not None:
                await dealers.limit(conn, actor.tenant_id, "transfers_list")
            await expire_overdue(conn, actor.tenant_id)
            rows = await conn.fetch("""SELECT * FROM tank.ffl_transfer_requests WHERE tenant_id=$1
                AND ($2::text IS NULL OR order_reference=$2) AND (NOT $3 OR check_state_law)
                ORDER BY created_at DESC,id LIMIT 100""", actor.tenant_id, order, flagged)
    return {"transfers": [transfer_out(row) for row in rows]}


async def transfer(request: Request, transfer_id: uuid.UUID) -> dict[str, Any]:
    actor = await workspace_actor(request)
    with tenant_scope(actor.tenant_id):
        async with dealers.db().acquire() as conn:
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
    return str(ipaddress.ip_network(f"{address}/{24 if address.version == 4 else 48}", strict=False))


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
        async with dealers.db().acquire() as conn:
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


router = APIRouter(prefix="/v1/access/ffl")
router.add_api_route("/shipper", shipper, methods=["GET"])
router.add_api_route("/shipper", save_shipper, methods=["PUT"])
router.add_api_route("/transfers", create_transfer, methods=["POST"])
router.add_api_route("/transfers", transfers, methods=["GET"])
router.add_api_route("/transfers/decision", decision, methods=["POST"])
router.add_api_route("/transfers/{transfer_id}", transfer, methods=["GET"])
router.add_api_route("/transfers/{transfer_id}/resend", resend, methods=["POST"])
router.add_api_route("/transfers/{transfer_id}/call", call_outcome, methods=["POST"])
router.add_api_route("/transfers/{transfer_id}/ezcheck", ezcheck_confirm, methods=["POST"])
