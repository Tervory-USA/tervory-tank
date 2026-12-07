"""Pay by bank transfer: buyer invoices, posting from statements and signed order events.

Any store, any legal industry. The buyer's bank pays the store's own bank account directly
(ACH, wire, RTP/FedNow, EFT): Tervory never takes, holds or moves the money. An invoice
carries only the store's effective payee from trigger_payee (past its cooling period) and a
per-order payment reference. A room (Rig or Zin.Zan) asks for the invoice with the store's
signed key; the tenant always comes from that key, never from the body. Paid and expired
orders go back to the store's room as signed events.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import smtplib
import socket
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

import command
import vault
from tenant_db import tenant_scope
from trigger_bank_contract import BankSettings, PostCredit
from trigger_commands import confirmation
from trigger_payee import Actor, bank_admin
from trigger_payee import scope as payee_scope
from trigger_statement_review import compare

router = APIRouter(prefix="/v1/trigger/crm/bank-transfer")
log = logging.getLogger(__name__)
SETTINGS_TOOL = "trigger.crm.bank.settings"
POST_TOOL = "trigger.crm.bank.post"
WINDOW = timedelta(minutes=5)
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base 32: no I, L, O or U.
BODY_LENGTH = 9
ROOM_EVENTS = "/internal/bank-transfer/events"
ROOM_KEY = "/internal/bank-transfer/key"
BACKOFF = (30, 3600)
ORDER = r"^[A-Za-z0-9._:/#-]{1,120}$"
MONEY = r"^[0-9]{1,12}(?:\.[0-9]{1,4})?$"
PLACEHOLDERS = ("payment_reference", "amount", "currency", "due_date", "order_id", "lines",
                "account_holder", "bank_name", "account_number", "bank_code")
REQUIRED = {"invoice": ("payment_reference", "amount", "currency", "account_number", "bank_code"),
            "reminder": ("payment_reference", "amount", "currency")}


# --- payment references -----------------------------------------------------------------

def check_character(body: str) -> str:
    """Luhn mod 32 over Crockford's alphabet: catches every single-character error and
    every swap of two neighbouring characters except "0" with "Z" (new_reference avoids it)."""
    total, factor = 0, 2
    for character in reversed(body):
        addend = factor * ALPHABET.index(character)
        total += addend // 32 + addend % 32
        factor = 1 if factor == 2 else 2
    return ALPHABET[(32 - total % 32) % 32]


def valid_reference(value: str) -> bool:
    return (len(value) == BODY_LENGTH + 1 and all(c in ALPHABET for c in value)
            and check_character(value[:-1]) == value[-1])


def new_reference() -> str:
    # Luhn mod 32 misses one swap: the first and last characters ("0" and "Z") side by
    # side. Issue no reference with that pair, so every neighbour swap is caught.
    while True:
        body = "".join(secrets.choice(ALPHABET) for _ in range(BODY_LENGTH))
        reference = body + check_character(body)
        if "0Z" not in reference and "Z0" not in reference:
            return reference


def normalise(text: str) -> str:
    return text.upper().translate(str.maketrans({"O": "0", "I": "1", "L": "1"}))


def find_reference(value: Any) -> str | None:
    """A buyer may type the reference with spaces or dashes, or inside other words. Only a
    token with a valid check character counts, and exactly one must be present."""
    if not isinstance(value, str) or not value.strip():
        return None
    whole = re.sub(r"[\s-]", "", normalise(value))
    if valid_reference(whole):
        return whole
    found = {token for token in re.split(r"[^0-9A-Z]+", normalise(value)) if valid_reference(token)}
    return found.pop() if len(found) == 1 else None


# --- money ------------------------------------------------------------------------------

def text_amount(value: Decimal) -> str:
    """The amount exactly as the store's order states it, as a decimal string."""
    return format(value, "f")


def moment(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# --- the room's invoice request ---------------------------------------------------------

class Line(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=1)
    unit_price: str = Field(pattern=MONEY)
    total: str = Field(pattern=MONEY)

    @field_validator("name")
    @classmethod
    def printable(cls, value):
        if not value.strip() or not value.isprintable():
            raise ValueError("name")
        return " ".join(value.split())


class Totals(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    subtotal: str = Field(pattern=MONEY)
    shipping: str = Field(default="0", pattern=MONEY)
    tax: str = Field(default="0", pattern=MONEY)
    discount: str = Field(default="0", pattern=MONEY)
    total: str = Field(pattern=MONEY)


class InvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    order_id: str = Field(pattern=ORDER)
    order_number: str | None = Field(default=None, pattern=ORDER)
    platform: Literal["shopify", "woocommerce", "bigcommerce"]
    lines: list[Line] = Field(min_length=1)
    totals: Totals
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    buyer_email: str = Field(max_length=254, pattern=r"^[^@\s]{1,64}@[^@\s]{1,253}\.[A-Za-z]{2,63}$")

    @model_validator(mode="after")
    def adds_up(self):
        t = {key: Decimal(value) for key, value in self.totals.model_dump().items()}
        if any(Decimal(line.unit_price) * line.quantity != Decimal(line.total) for line in self.lines):
            raise ValueError("line_total")
        if sum(Decimal(line.total) for line in self.lines) != t["subtotal"]:
            raise ValueError("subtotal")
        if t["subtotal"] + t["shipping"] + t["tax"] - t["discount"] != t["total"] or t["total"] <= 0:
            raise ValueError("total")
        return self


# --- signed room requests ---------------------------------------------------------------

def signed_fields(request: Request):
    from tax_routes import signed_headers
    return signed_headers(request)


async def authenticate(conn, headers, raw: bytes, purpose: str):
    """The tenant and store come only from the signing key Tank issued to that store's room."""
    tenant, key_id, signed_at, nonce, signature, fields = headers
    row = await conn.fetchrow("""SELECT tenant_id,store_id,key_sealed,enabled,window_days,reminder_days
        FROM tank.trigger_bank_settings WHERE tenant_id=$1 AND key_id=$2 AND key_state='active' FOR SHARE""",
                              tenant, key_id)
    now = await conn.fetchval("SELECT clock_timestamp()")
    if row is None or abs(now - signed_at) > WINDOW:
        raise HTTPException(401, "invalid request authentication")
    key = store_key(row)
    message = "\n".join([*fields, hashlib.sha256(raw).hexdigest()]).encode()
    expected = base64.urlsafe_b64encode(hmac.digest(key, message, "sha256")).decode()
    if not (hmac.compare_digest(expected.rstrip("="), signature) or hmac.compare_digest(expected, signature)):
        raise HTTPException(401, "invalid request authentication")
    digest = hashlib.sha256((purpose + "\n" + nonce).encode()).hexdigest()
    await conn.execute("DELETE FROM tank.trigger_bank_nonces WHERE tenant_id=$1 AND expires_at<$2", tenant, now)
    claimed = await conn.fetchval("""INSERT INTO tank.trigger_bank_nonces VALUES($1,$2,$3)
        ON CONFLICT DO NOTHING RETURNING true""", tenant, digest, max(now, signed_at) + WINDOW)
    if not claimed:
        raise HTTPException(409, "request nonce already used")
    return row


def key_scope(tenant, store_id) -> str:
    return vault.context(tenant, "rig", store_id, "bank-transfer")


def store_key(row) -> bytes:
    return base64.urlsafe_b64decode(vault.open_seal(row["key_sealed"], key_scope(row["tenant_id"], row["store_id"]))["key"])


async def room_request(request: Request, purpose: str):
    if not command.key_matches(request.headers.get("x-tank-key", ""), os.environ.get("TANK_KEY_RIG", "")):
        raise HTTPException(401, "invalid request authentication")
    headers = signed_fields(request)
    raw = await request.body()
    return headers, raw


async def effective_payee(conn, tenant):
    """The store's own newest payee whose cooling period has ended. Never a Tervory account,
    never a pending change and never a default: no store payee means no invoice."""
    return await conn.fetchrow("""SELECT id,details_sealed FROM tank.trigger_payee_changes
        WHERE tenant_id=$1 AND confirmed_at IS NOT NULL AND effective_at <= clock_timestamp()
        ORDER BY confirmed_at DESC LIMIT 1""", tenant)


def wording() -> dict | None:
    try:
        templates = json.loads(os.environ.get("TRIGGER_BANK_TRANSFER_WORDING") or "{}")
        result = {}
        for purpose, needed in REQUIRED.items():
            subject, body = templates[purpose]["subject"], templates[purpose]["body"]
            if (not isinstance(subject, str) or not subject.strip() or "\n" in subject or "\r" in subject
                    or not isinstance(body, str) or any("{" + name + "}" not in body for name in needed)):
                return None
            result[purpose] = {"subject": subject, "body": body}
        line = templates["line"]
        if not isinstance(line, str) or "\n" in line or "{name}" not in line or "{quantity}" not in line:
            return None
        result["line"] = line
        return result
    except (ValueError, TypeError, KeyError):
        return None


def sender(tenant) -> str | None:
    """The store's own sender address, configured per tenant."""
    try:
        found = json.loads(os.environ.get("TRIGGER_BANK_TRANSFER_SENDERS") or "{}").get(str(tenant))
    except (ValueError, AttributeError):
        return None
    if not isinstance(found, str) or "@" not in found or any(c in found for c in "\r\n"):
        return None
    return found.strip()


def mail_ready(tenant) -> bool:
    return bool(os.environ.get("SMTP_HOST", "").strip() and sender(tenant) and wording())


async def available(conn, row) -> bool:
    return bool(row["enabled"] and row["window_days"] and row["reminder_days"]
                and mail_ready(row["tenant_id"]) and await effective_payee(conn, row["tenant_id"]))


@router.post("/availability")
async def availability(request: Request):
    """Whether the store's room may show the option: turned on, window set, payee effective."""
    headers, raw = await room_request(request, "availability")
    with tenant_scope(headers[0]):
        async with command.db().acquire() as conn, conn.transaction():
            row = await authenticate(conn, headers, raw, "availability")
            return {"available": await available(conn, row)}


def fill(template: str, values: dict[str, str]) -> str:
    for name, value in values.items():
        template = template.replace("{" + name + "}", value)
    return template


def letter(purpose: str, invoice, payee: dict, templates: dict) -> dict[str, str]:
    items = json.loads(invoice["lines"]) if isinstance(invoice["lines"], str) else invoice["lines"]
    lines = "\n".join(fill(templates["line"], {"name": line["name"], "quantity": str(line["quantity"]),
                                               "unit_price": line["unit_price"], "total": line["total"]})
                      for line in items)
    values = {"payment_reference": invoice["reference"], "amount": text_amount(invoice["amount"]),
              "currency": invoice["currency"], "due_date": invoice["due_at"].date().isoformat(),
              "order_id": invoice["order_number"] or invoice["order_id"], "lines": lines,
              **{key: payee[key] for key in ("account_holder", "bank_name", "account_number", "bank_code")}}
    template = templates[purpose]
    return {"subject": fill(template["subject"], {k: v for k, v in values.items() if k in
                                                   ("payment_reference", "order_id", "due_date")}),
            "text": fill(template["body"], values)}


class Mailer(Protocol):
    async def send(self, letter: dict[str, str]) -> None: ...


def mailer(tenant) -> Mailer:
    from trigger_bot_shared import SmtpMailer
    return SmtpMailer(os.environ.get("SMTP_HOST", "").strip(), int(os.environ.get("SMTP_PORT") or "587"),
                      os.environ.get("SMTP_USER", "").strip(), os.environ.get("SMTP_PASSWORD", ""), sender(tenant) or "")


async def send_invoice(conn, invoice, purpose: str) -> bool:
    """The store's own invoice to its buyer. The only place payee details are opened."""
    templates = wording()
    if not templates or not sender(invoice["tenant_id"]):
        return False
    payee = await conn.fetchrow("SELECT details_sealed FROM tank.trigger_payee_changes WHERE tenant_id=$1 AND id=$2",
                                invoice["tenant_id"], invoice["payee_change_id"])
    details = vault.open_seal(payee["details_sealed"], payee_scope(invoice["tenant_id"], invoice["payee_change_id"]))
    buyer = vault.open_seal(invoice["buyer_sealed"], buyer_scope(invoice["tenant_id"], invoice["id"]))
    mail = {**letter(purpose, invoice, details, templates), "to": buyer["email"],
            "message_id": f"<bank.{invoice['tenant_id']}.{invoice['id']}.{purpose}@tervory.com>"}
    try:
        async with asyncio.timeout(30):
            await mailer(invoice["tenant_id"]).send(mail)
        return True
    except (TimeoutError, RuntimeError, OSError, smtplib.SMTPException, socket.gaierror):
        log.warning("Bank-transfer %s email will retry", purpose)
        return False


def buyer_scope(tenant, invoice_id) -> str:
    return vault.context(tenant, "trigger", str(invoice_id), "bank-transfer-buyer")


def public_invoice(row) -> dict:
    return {"invoice_id": str(row["id"]), "order_id": row["order_id"], "payment_reference": row["reference"],
            "amount": text_amount(row["amount"]), "currency": row["currency"], "status": row["status"],
            "due_at": moment(row["due_at"]), "sent": row["sent_at"] is not None}


@router.post("/invoices")
async def create_invoice(request: Request):
    headers, raw = await room_request(request, "invoice")
    try:
        body = InvoiceRequest.model_validate_json(raw)
    except (ValidationError, ValueError):
        body = None
    tenant = headers[0]
    with tenant_scope(tenant):
        async with command.db().acquire() as conn:
            async with conn.transaction():
                store = await authenticate(conn, headers, raw, "invoice")
            if body is None:
                raise HTTPException(422, "invalid invoice request")
            canonical = body.model_dump(mode="json")
            digest = hashlib.sha256(json.dumps({k: v for k, v in canonical.items() if k != "buyer_email"},
                                               sort_keys=True).encode()).hexdigest()
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('trigger-bank:' || $1 || ':' || $2, 0))",
                                   str(tenant), body.order_id)
                invoice = await conn.fetchrow("SELECT * FROM tank.trigger_bank_invoices WHERE tenant_id=$1 AND order_id=$2",
                                              tenant, body.order_id)
                if invoice is not None:
                    if invoice["request_digest"] != digest or invoice["store_id"] != store["store_id"]:
                        raise HTTPException(409, "order_has_another_invoice")
                else:
                    if not await available(conn, store):
                        raise HTTPException(409, "bank_transfer_unavailable")
                    payee = await effective_payee(conn, tenant)
                    invoice_id = uuid4()
                    lines = [line.model_dump() for line in body.lines]
                    for _ in range(8):
                        reference = new_reference()
                        async with conn.transaction():
                            invoice = await conn.fetchrow("""INSERT INTO tank.trigger_bank_invoices
                                (tenant_id,id,store_id,order_id,order_number,platform,request_digest,reference,amount,currency,
                                 lines,buyer_sealed,payee_change_id,due_at,reminder_at)
                                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::jsonb,$12,$13,
                                       now()+make_interval(days=>$14),
                                       now()+make_interval(days=>$14)-make_interval(days=>$15))
                                ON CONFLICT (tenant_id,reference) DO NOTHING RETURNING *""",
                                tenant, invoice_id, store["store_id"], body.order_id, body.order_number, body.platform,
                                digest, reference, Decimal(body.totals.total), body.currency, json.dumps(lines),
                                vault.seal({"email": body.buyer_email}, buyer_scope(tenant, invoice_id)), payee["id"],
                                store["window_days"], store["reminder_days"])
                        if invoice is not None:
                            break
                    else:
                        raise HTTPException(503, "reference_unavailable")
            if invoice["status"] == "open" and invoice["sent_at"] is None:
                invoice = await deliver_invoice(conn, invoice) or invoice
    return public_invoice(invoice)


async def deliver_invoice(conn, invoice):
    sent = await send_invoice(conn, invoice, "invoice")
    return await conn.fetchrow("""UPDATE tank.trigger_bank_invoices SET send_attempts=send_attempts+1,
        sent_at=CASE WHEN $3 THEN clock_timestamp() ELSE sent_at END,
        next_send_at=clock_timestamp()+make_interval(secs=>$4)
        WHERE tenant_id=$1 AND id=$2 AND sent_at IS NULL RETURNING *""",
        invoice["tenant_id"], invoice["id"], sent, delay(invoice["send_attempts"] + 1))


def delay(attempts: int) -> int:
    return min(BACKOFF[0] * 2 ** min(attempts - 1, 16), BACKOFF[1])


# --- store settings and the room key ----------------------------------------------------

async def deliver_key(tenant, store_id, key_id, encoded):
    envelope = vault.envelope("rig", "bank-transfer", {"tenant_id": str(tenant), "store_id": store_id,
                                                       "key_id": str(key_id), "key": encoded, "generation": 1})
    response = await room_post(tenant, ROOM_KEY, json.dumps(envelope).encode(), {"content-type": "application/json"})
    if response.status_code != 204:
        raise HTTPException(503, "key delivery unconfirmed")


@router.post("/settings")
async def save_settings(request: Request, actor: Actor):
    actor = await bank_admin(actor)
    tenant = actor.tenant_id
    try:
        raw = json.loads(await request.body())
        if raw.pop("tenant_id", str(tenant)) != str(tenant):
            raise HTTPException(403)
        change = BankSettings.model_validate(raw)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422) from None
    confirmation(actor, SETTINGS_TOOL, change.model_dump(mode="json"))
    with tenant_scope(tenant):
        async with command.db().acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('trigger-bank-store:' || $1 || ':' || $2, 0))",
                                   str(tenant), change.store_id)
                row = await conn.fetchrow("SELECT * FROM tank.trigger_bank_settings WHERE tenant_id=$1 AND store_id=$2 FOR UPDATE",
                                          tenant, change.store_id)
                window = change.window_days if change.window_days is not None else (row["window_days"] if row else None)
                reminder = change.reminder_days if change.reminder_days is not None else (row["reminder_days"] if row else None)
                if window is not None and reminder is not None and reminder >= window:
                    raise HTTPException(422, "reminder_after_window")
                if change.enabled:
                    if window is None or reminder is None:
                        raise HTTPException(409, "window_required")
                    if not mail_ready(tenant):
                        raise HTTPException(503, "mail_not_configured")
                    if not await effective_payee(conn, tenant):
                        raise HTTPException(409, "payee_not_effective")
                if row is None:
                    key_id = uuid4()
                    encoded = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
                    row = await conn.fetchrow("""INSERT INTO tank.trigger_bank_settings
                        (tenant_id,store_id,window_days,reminder_days,key_id,key_sealed,updated_by)
                        VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING *""", tenant, change.store_id, window, reminder, key_id,
                        vault.seal({"key": encoded}, key_scope(tenant, change.store_id)), actor.user_id)
                else:
                    row = await conn.fetchrow("""UPDATE tank.trigger_bank_settings SET window_days=$3,reminder_days=$4,
                        enabled=enabled AND $5,updated_by=$6,updated_at=now() WHERE tenant_id=$1 AND store_id=$2 RETURNING *""",
                        tenant, change.store_id, window, reminder, change.enabled, actor.user_id)
            if change.enabled:
                if row["key_state"] != "active":
                    # A retry after an ambiguous delivery sends the same key; the room acknowledges once installed.
                    encoded = vault.open_seal(row["key_sealed"], key_scope(tenant, change.store_id))["key"]
                    await deliver_key(tenant, change.store_id, row["key_id"], encoded)
                async with conn.transaction():
                    row = await conn.fetchrow("""UPDATE tank.trigger_bank_settings SET key_state='active',enabled=true,
                        updated_by=$3,updated_at=now() WHERE tenant_id=$1 AND store_id=$2 AND window_days IS NOT NULL
                        AND reminder_days IS NOT NULL RETURNING *""", tenant, change.store_id, actor.user_id)
                    if row is None:
                        raise HTTPException(409, "settings_changed")
    return public_settings(row)


def public_settings(row) -> dict:
    return {"store_id": row["store_id"], "enabled": row["enabled"], "window_days": row["window_days"],
            "reminder_days": row["reminder_days"]}


@router.get("/settings")
async def list_settings(actor: Actor):
    actor = await bank_admin(actor)
    with tenant_scope(actor.tenant_id):
        rows = await command.db().fetch("SELECT * FROM tank.trigger_bank_settings WHERE tenant_id=$1 ORDER BY store_id",
                                        actor.tenant_id)
    return {"stores": [public_settings(row) for row in rows]}


# --- posting payments -------------------------------------------------------------------

def row_digest(source: str, row: dict) -> str:
    fields = {key: row.get(key) for key in ("reference", "amount", "currency", "booked_on", "transaction_id")}
    return hashlib.sha256(json.dumps({"source": source, **fields}, sort_keys=True, default=str).encode()).hexdigest()


async def post_credits(conn, tenant, rows: list, source: Literal["statement", "feed"]) -> list[dict]:
    """Exact (reference + amount + currency on an open invoice) is posted; everything else is
    kept for review. Nothing here moves money: it records what the store's bank received."""
    found = [find_reference(row.get("reference")) if isinstance(row, dict) else None for row in rows]
    canonical = [{**row, "reference": ref or row.get("reference")} if isinstance(row, dict) else row
                 for row, ref in zip(rows, found, strict=True)]
    counts = Counter(ref for ref in found if ref)
    invoices = {row["reference"]: {"id": str(row["id"]), "invoice_number": row["reference"], "currency": row["currency"],
                                   "amount_due": format(row["amount"], "f"), "status": "Sent" if row["status"] == "open" else "Paid"}
                for row in await conn.fetch("SELECT id,reference,currency,amount,status FROM tank.trigger_bank_invoices "
                                            "WHERE tenant_id=$1 AND reference=ANY($2::text[])", tenant, list(counts))}
    results = []
    for number, (row, ref) in enumerate(zip(canonical, found, strict=True), 1):
        reason, invoice_id = compare({**row, "reference": ref} if isinstance(row, dict) else row, counts, invoices)
        posted = False
        if reason == "exact":
            evidence = {"source": source, "row_digest": row_digest(source, row), "reference": ref,
                        "amount": row["amount"], "currency": row["currency"],
                        **({"booked_on": str(row["booked_on"])} if row.get("booked_on") else {})}
            posted = await mark_paid(conn, tenant, UUID(invoice_id), evidence)
            if not posted:
                reason = "invoice_not_open"
        if not posted and isinstance(row, dict):
            await conn.execute("""INSERT INTO tank.trigger_bank_review
                (tenant_id,id,row_digest,source,result,reference,amount,currency,booked_on)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (tenant_id,row_digest) DO NOTHING""",
                tenant, uuid4(), row_digest(source, row), source, reason, clip(ref or row.get("reference")),
                clip(row.get("amount")), clip(row.get("currency")), clip(row.get("booked_on")))
        results.append({"row": number, "result": reason, "invoice_id": invoice_id if posted else None, "posted": posted})
    return results


def clip(value) -> str | None:
    return value[:255] if isinstance(value, str) and value.isprintable() else None


async def mark_paid(conn, tenant, invoice_id: UUID, evidence: dict) -> bool:
    invoice = await conn.fetchrow("""UPDATE tank.trigger_bank_invoices SET status='paid',paid_at=clock_timestamp(),
        evidence=$3::jsonb WHERE tenant_id=$1 AND id=$2 AND status='open' RETURNING *""",
        tenant, invoice_id, json.dumps(evidence))
    if invoice is None:
        return False
    await enqueue_event(conn, invoice, "paid", invoice["paid_at"])
    return True


async def enqueue_event(conn, invoice, kind: str, at: datetime) -> None:
    body = {"kind": kind, "order_id": invoice["order_id"], "invoice_id": str(invoice["id"]),
            "payment_reference": invoice["reference"], "amount": text_amount(invoice["amount"]),
            "currency": invoice["currency"], "at": moment(at),
            "idempotency_key": f"bank-{kind}-{invoice['id']}"}
    await conn.execute("""INSERT INTO tank.trigger_bank_events(tenant_id,invoice_id,kind,body)
        VALUES($1,$2,$3,$4::jsonb) ON CONFLICT DO NOTHING""", invoice["tenant_id"], invoice["id"], kind, json.dumps(body))


async def statement_rows(request: Request) -> list:
    from trigger_statement_review import COLUMNS, read_csv
    from starlette.datastructures import UploadFile
    media_type = request.headers.get("content-type", "").partition(";")[0].lower()
    if media_type == "application/json":
        try:
            rows = await request.json()
        except ValueError:
            raise HTTPException(422) from None
        if not isinstance(rows, list):
            raise HTTPException(422)
        return rows
    if media_type == "multipart/form-data":
        async with request.form(max_files=1, max_fields=len(COLUMNS)) as form:
            upload = form.get("file")
            columns = {field: form.get(field, field) for field in COLUMNS}
            if (not isinstance(upload, UploadFile) or not all(isinstance(c, str) and c for c in columns.values())
                    or len(set(columns.values())) != len(columns)):
                raise HTTPException(422)
            return await asyncio.to_thread(read_csv, upload.file, columns)
    raise HTTPException(415)


@router.post("/statements/post")
async def post_statement(request: Request, actor: Actor):
    """The store's imported statement: canonical rows after the data-exchange field mapping."""
    actor = await bank_admin(actor)
    rows = await statement_rows(request)
    with tenant_scope(actor.tenant_id):
        async with command.db().acquire() as conn, conn.transaction():
            results = await post_credits(conn, actor.tenant_id, rows, "statement")
    return {"rows": results}


@router.get("/review")
async def review_list(actor: Actor):
    actor = await bank_admin(actor)
    with tenant_scope(actor.tenant_id):
        rows = await command.db().fetch("""SELECT id,source,result,reference,amount,currency,booked_on,created_at
            FROM tank.trigger_bank_review WHERE tenant_id=$1 AND status='open' ORDER BY created_at""", actor.tenant_id)
        invoices = await command.db().fetch("""SELECT id,order_id,reference,amount,currency,due_at,status
            FROM tank.trigger_bank_invoices WHERE tenant_id=$1 AND status='open' ORDER BY due_at""", actor.tenant_id)
    return {"credits": [{**dict(row), "id": str(row["id"])} for row in rows],
            "open_invoices": [{"invoice_id": str(row["id"]), "order_id": row["order_id"], "payment_reference": row["reference"],
                               "amount": text_amount(row["amount"]), "currency": row["currency"],
                               "due_at": moment(row["due_at"])} for row in invoices]}


@router.post("/review/confirm")
async def post_reviewed(request: Request, actor: Actor):
    actor = await bank_admin(actor)
    tenant = actor.tenant_id
    try:
        raw = json.loads(await request.body())
        if raw.pop("tenant_id", str(tenant)) != str(tenant):
            raise HTTPException(403)
        action = PostCredit.model_validate(raw)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422) from None
    card_id = confirmation(actor, POST_TOOL, action.model_dump(mode="json"))
    with tenant_scope(tenant):
        async with command.db().acquire() as conn, conn.transaction():
            entry = await conn.fetchrow("SELECT * FROM tank.trigger_bank_review WHERE tenant_id=$1 AND id=$2 FOR UPDATE",
                                        tenant, action.entry_id)
            if entry is None:
                raise HTTPException(404)
            if entry["status"] == "posted":
                if entry["card_id"] == card_id and entry["invoice_id"] == action.invoice_id:
                    return {"entry_id": str(entry["id"]), "invoice_id": str(action.invoice_id), "posted": True}
                raise HTTPException(409, "already_posted")
            invoice = await conn.fetchrow("SELECT currency FROM tank.trigger_bank_invoices WHERE tenant_id=$1 AND id=$2",
                                          tenant, action.invoice_id)
            if invoice is None:
                raise HTTPException(404)
            if entry["currency"] and entry["currency"] != invoice["currency"]:
                raise HTTPException(409, "currency_mismatch")
            evidence = {"source": "review", "entry_id": str(entry["id"]), "row_digest": entry["row_digest"],
                        "posted_by": actor.user_id, "card_id": str(card_id), "amount": entry["amount"],
                        "currency": entry["currency"]}
            if not await mark_paid(conn, tenant, action.invoice_id, evidence):
                raise HTTPException(409, "invoice_not_open")
            await conn.execute("""UPDATE tank.trigger_bank_review SET status='posted',invoice_id=$3,card_id=$4,posted_by=$5,
                posted_at=clock_timestamp() WHERE tenant_id=$1 AND id=$2""", tenant, entry["id"], action.invoice_id,
                card_id, actor.user_id)
    return {"entry_id": str(action.entry_id), "invoice_id": str(action.invoice_id), "posted": True}


# --- optional read-only bank feed -------------------------------------------------------

class BankFeed(Protocol):
    """A read-only connection to the store's own bank account through an existing provider's
    official API. credits() returns canonical rows (reference, amount, currency, booked_on,
    transaction_id) and the next cursor. It never initiates a payment."""
    async def credits(self, credentials: dict, cursor: str | None) -> tuple[list[dict], str | None]: ...


# No provider is configured yet. A provider module registers here and must also be named in
# TRIGGER_BANK_FEED_PROVIDERS before any store can connect it.
PROVIDERS: dict[str, BankFeed] = {}


def provider(name: str) -> BankFeed:
    enabled = {item.strip() for item in os.environ.get("TRIGGER_BANK_FEED_PROVIDERS", "").split(",") if item.strip()}
    if name not in PROVIDERS or name not in enabled:
        raise HTTPException(503, "bank_feed_not_configured")
    return PROVIDERS[name]


class FeedCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credentials: dict[str, str] = Field(min_length=1)


@router.put("/feeds/{name}")
async def connect_feed(name: str, request: Request, actor: Actor):
    """The store's own provider credentials are sealed at once and never returned."""
    actor = await bank_admin(actor)
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", name):
        raise HTTPException(404)
    provider(name)
    try:
        body = FeedCredentials.model_validate_json(await request.body())
    except (ValidationError, ValueError):
        raise HTTPException(422) from None
    with tenant_scope(actor.tenant_id):
        await command.db().execute("""INSERT INTO tank.trigger_bank_feeds(tenant_id,provider,credentials_sealed,updated_by)
            VALUES($1,$2,$3,$4) ON CONFLICT(tenant_id,provider) DO UPDATE SET credentials_sealed=$3,cursor=NULL,
            next_at=now(),updated_by=$4,updated_at=now()""", actor.tenant_id, name,
            vault.seal(body.credentials, vault.context(actor.tenant_id, "trigger", name, "bank-feed")), actor.user_id)
    return {"provider": name, "connected": True}


async def poll_feed(conn, row) -> None:
    feed = provider(row["provider"])
    credentials = vault.open_seal(row["credentials_sealed"], vault.context(row["tenant_id"], "trigger", row["provider"], "bank-feed"))
    rows, cursor = await feed.credits(credentials, row["cursor"])
    if not isinstance(rows, list):
        raise ValueError("feed")
    await post_credits(conn, row["tenant_id"], rows, "feed")
    await conn.execute("""UPDATE tank.trigger_bank_feeds SET cursor=$3,next_at=now()+interval '15 minutes'
        WHERE tenant_id=$1 AND provider=$2""", row["tenant_id"], row["provider"], cursor)


# --- order events to the store's room ---------------------------------------------------

def signed_headers(key: bytes, tenant, key_id, raw: bytes) -> dict[str, str]:
    timestamp = moment(datetime.now(timezone.utc))
    nonce = str(uuid4())
    fields = (str(tenant), str(key_id), timestamp, nonce, hashlib.sha256(raw).hexdigest())
    digest = hmac.digest(key, "\n".join(fields).encode(), "sha256")
    return {"x-tervory-tenant": str(tenant), "x-tervory-key-id": str(key_id), "x-tervory-timestamp": timestamp,
            "x-tervory-nonce": nonce, "x-tervory-signature": base64.urlsafe_b64encode(digest).decode().rstrip("=")}


async def room_post(tenant, path: str, raw: bytes, headers: dict[str, str]):
    """The store's own room, by the same address resolution Tank uses for every Rig call."""
    import httpx
    import main
    key = os.environ.get("TANK_KEY_RIG", "").strip()
    if main._http is None or not key:
        raise HTTPException(502, "room unavailable")
    base = main.RIG_AGENT_URL
    if os.environ.get("RIG_LIFECYCLE_KEY"):
        from rig_rooms import public_endpoint
        base = await public_endpoint(main.pool(), UUID(str(tenant)))
    try:
        return await main._http.request("POST", base + path, params=[("tenant_id", str(tenant))], content=raw,
                                        headers={"X-Tank-Key": key, "Accept": "application/json", **headers},
                                        extensions=__import__("product_identity").product_extensions("rig", base),
                                        timeout=20, follow_redirects=False)
    except httpx.HTTPError:
        raise HTTPException(502, "room unavailable") from None


async def deliver_event(conn, event) -> bool:
    store = await conn.fetchrow("""SELECT s.tenant_id,s.store_id,s.key_id,s.key_sealed FROM tank.trigger_bank_invoices i
        JOIN tank.trigger_bank_settings s ON s.tenant_id=i.tenant_id AND s.store_id=i.store_id
        WHERE i.tenant_id=$1 AND i.id=$2 AND s.key_state='active'""", event["tenant_id"], event["invoice_id"])
    if store is None:
        return False
    body = event["body"] if isinstance(event["body"], dict) else json.loads(event["body"])
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
    headers = {**signed_headers(store_key(store), store["tenant_id"], store["key_id"], raw),
               "content-type": "application/json"}
    try:
        response = await room_post(store["tenant_id"], ROOM_EVENTS, raw, headers)
    except HTTPException:
        return False
    return 200 <= response.status_code < 300


@dataclass
class Pass:
    sent: int = 0
    reminded: int = 0
    expired: int = 0
    delivered: int = 0


async def sweep_tenant(tenant) -> Pass:
    """One maintenance pass for one store owner: send, remind, expire, then deliver events."""
    result = Pass()
    with tenant_scope(tenant):
        async with command.db().acquire() as conn:
            for invoice in await conn.fetch("""SELECT * FROM tank.trigger_bank_invoices WHERE tenant_id=$1 AND status='open'
                    AND sent_at IS NULL AND next_send_at<=clock_timestamp() AND due_at>clock_timestamp()""", tenant):
                if (await deliver_invoice(conn, invoice) or {}).get("sent_at"):
                    result.sent += 1
            for invoice in await conn.fetch("""SELECT * FROM tank.trigger_bank_invoices WHERE tenant_id=$1 AND status='open'
                    AND sent_at IS NOT NULL AND reminded_at IS NULL AND reminder_at<=clock_timestamp()
                    AND due_at>clock_timestamp()""", tenant):
                async with conn.transaction():
                    claimed = await conn.fetchval("""UPDATE tank.trigger_bank_invoices SET reminded_at=clock_timestamp()
                        WHERE tenant_id=$1 AND id=$2 AND reminded_at IS NULL AND status='open' RETURNING true""",
                        tenant, invoice["id"])
                if claimed and not await send_invoice(conn, invoice, "reminder"):
                    await conn.execute("UPDATE tank.trigger_bank_invoices SET reminded_at=NULL WHERE tenant_id=$1 AND id=$2",
                                       tenant, invoice["id"])
                elif claimed:
                    result.reminded += 1
            async with conn.transaction():
                for invoice in await conn.fetch("""UPDATE tank.trigger_bank_invoices SET status='expired',
                        expired_at=clock_timestamp() WHERE tenant_id=$1 AND status='open' AND due_at<=clock_timestamp()
                        RETURNING *""", tenant):
                    await enqueue_event(conn, invoice, "expired", invoice["expired_at"])
                    result.expired += 1
            for feed in await conn.fetch("SELECT * FROM tank.trigger_bank_feeds WHERE tenant_id=$1 AND next_at<=now()", tenant):
                try:
                    async with conn.transaction():
                        await poll_feed(conn, feed)
                except (HTTPException, ValueError, KeyError, TypeError, OSError):
                    log.warning("Bank feed pass will retry")
            for event in await conn.fetch("""SELECT * FROM tank.trigger_bank_events WHERE tenant_id=$1
                    AND delivered_at IS NULL AND next_at<=clock_timestamp() ORDER BY created_at""", tenant):
                if await deliver_event(conn, event):
                    await conn.execute("""UPDATE tank.trigger_bank_events SET delivered_at=clock_timestamp(),
                        attempts=attempts+1 WHERE tenant_id=$1 AND invoice_id=$2""", tenant, event["invoice_id"])
                    result.delivered += 1
                else:
                    await conn.execute("""UPDATE tank.trigger_bank_events SET attempts=attempts+1,
                        next_at=clock_timestamp()+make_interval(secs=>$3) WHERE tenant_id=$1 AND invoice_id=$2""",
                        tenant, event["invoice_id"], delay(event["attempts"] + 1))
    return result


async def due_tenants(runtime) -> list:
    admin = getattr(runtime, "_admin_pool", None) or runtime.pool()
    with tenant_scope(None, administrative=True):
        rows = await admin.fetch("""SELECT tenant_id FROM tank.trigger_bank_invoices WHERE status='open'
            UNION SELECT tenant_id FROM tank.trigger_bank_events WHERE delivered_at IS NULL
            UNION SELECT tenant_id FROM tank.trigger_bank_feeds""")
    return [row["tenant_id"] for row in rows]


async def bank_loop(runtime):
    while True:
        try:
            for tenant in await due_tenants(runtime):
                try:
                    await sweep_tenant(tenant)
                except (HTTPException, OSError, ValueError, KeyError, TypeError, RuntimeError):
                    log.warning("Bank-transfer pass will retry")
        except asyncio.CancelledError:
            raise
        except (OSError, RuntimeError, ValueError):
            log.warning("Bank-transfer maintenance unavailable")
        await asyncio.sleep(60)


# --- the dealer step --------------------------------------------------------------------

async def transfer_gate(conn, tenant, order_reference: str) -> None:
    """A dealer-transfer request for a bank-transfer order waits for the posted payment.
    An expired order never gets one. Orders that were not paid by bank transfer are untouched."""
    statuses = {row["status"] for row in await conn.fetch("""SELECT status FROM tank.trigger_bank_invoices
        WHERE tenant_id=$1 AND (order_id=$2 OR order_number=$2)""", tenant, order_reference)}
    if "expired" in statuses:
        raise HTTPException(409, "order_expired")
    if "open" in statuses:
        raise HTTPException(409, "awaiting_payment")


# --- live check -------------------------------------------------------------------------

@router.get("/audit/proof")
async def proof(request: Request):
    """The proof credential attests only the store selected in deployment settings: a real
    credit, matched from the store's statement or feed, delivered to the store's room."""
    if not command.key_matches(request.headers.get("x-bank-transfer-audit", ""),
                               os.environ.get("TRIGGER_BANK_TRANSFER_PROOF_TOKEN", "")):
        raise HTTPException(404)
    try:
        tenant = UUID(os.environ.get("TRIGGER_BANK_TRANSFER_PROOF_TENANT", ""))
    except ValueError:
        raise HTTPException(503) from None
    with tenant_scope(tenant):
        async with command.db().acquire(readonly=True) as conn:
            found = await conn.fetchval("""SELECT count(*) FROM tank.trigger_bank_invoices i
                JOIN tank.trigger_bank_events e ON e.tenant_id=i.tenant_id AND e.invoice_id=i.id
                WHERE i.tenant_id=$1 AND i.status='paid' AND i.evidence->>'source' IN ('statement','feed')
                AND e.kind='paid' AND e.delivered_at IS NOT NULL""", tenant)
    if not found:
        raise HTTPException(409)
    return {"tenant_id": tenant, "verified": True}
