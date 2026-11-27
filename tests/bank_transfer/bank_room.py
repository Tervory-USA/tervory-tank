"""Offline helpers for the bank-transfer tests: a protocol fake of the store's room and signed calls."""
import base64
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx

import trigger_bank_transfer as bank
import trigger_payee as payee
import vault
from fixtures.payee_inputs import address, details
from tenant_db import tenant_scope
from trigger_commands import CONFIRMED

ROOT = "/v1/trigger/crm/bank-transfer"
TABLES = ("trigger_payee_changes", "trigger_bank_settings", "trigger_bank_nonces", "trigger_bank_invoices",
          "trigger_bank_review", "trigger_bank_events", "trigger_bank_feeds")
WORDING = {
    "invoice": {"subject": "{payment_reference}",
                "body": "{order_id}\n{lines}\n{amount} {currency} {due_date}\n{payment_reference}\n"
                        "{account_holder}\n{bank_name}\n{account_number}\n{bank_code}"},
    "reminder": {"subject": "{payment_reference}",
                 "body": "{payment_reference} {amount} {currency} {due_date}\n{account_number}\n{bank_code}"},
    "line": "{quantity} {name} {total}",
}


def sign(key, raw, tenant, key_id, **changes):
    fields = {"tenant": str(tenant), "key-id": str(key_id),
              "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"), "nonce": str(uuid4())}
    fields.update(changes)
    message = "\n".join([*fields.values(), hashlib.sha256(raw).hexdigest()]).encode()
    signature = base64.urlsafe_b64encode(hmac.digest(key, message, "sha256")).decode().rstrip("=")
    return {"x-tank-key": os.environ["TANK_KEY_RIG"], "x-tervory-signature": signature,
            "content-type": "application/json", **{"x-tervory-" + k: v for k, v in fields.items()}}


class Room:
    """The store's room as a protocol fake: it installs the key and verifies signed events."""

    def __init__(self):
        self.keys, self.events, self.nonces, self.failures = {}, [], set(), 0

    async def __call__(self, tenant, path, raw, headers):
        if path == bank.ROOM_KEY:
            data = vault.open_envelope("rig", "bank-transfer", json.loads(raw))
            assert data["tenant_id"] == str(tenant)
            self.keys[(data["tenant_id"], data["key_id"])] = base64.urlsafe_b64decode(data["key"])
            return httpx.Response(204)
        assert path == bank.ROOM_EVENTS
        if self.failures:
            self.failures -= 1
            return httpx.Response(503)
        key = self.keys[(headers["x-tervory-tenant"], headers["x-tervory-key-id"])]
        fields = [headers["x-tervory-" + n] for n in ("tenant", "key-id", "timestamp", "nonce")]
        expected = base64.urlsafe_b64encode(hmac.digest(
            key, "\n".join([*fields, hashlib.sha256(raw).hexdigest()]).encode(), "sha256")).decode().rstrip("=")
        assert hmac.compare_digest(expected, headers["x-tervory-signature"])
        assert headers["x-tervory-nonce"] not in self.nonces and headers["x-tervory-tenant"] == str(tenant)
        self.nonces.add(headers["x-tervory-nonce"])
        self.events.append(json.loads(raw))
        return httpx.Response(204)


def add_sender(f, tenant):
    f.senders[str(tenant)] = address()
    f.monkeypatch.setenv("TRIGGER_BANK_TRANSFER_SENDERS", json.dumps(f.senders))


async def add_payee(f, tenant, *, effective=True, confirmed_hours=48):
    """A confirmed payee change as trigger_payee stores it. Cooling ends 24 hours after confirm."""
    change, bank_details = uuid4(), details()
    await f.raw.execute("""INSERT INTO tank.trigger_payee_changes(tenant_id,id,actor_id,details_sealed,last_four,
        cooling_hours,address_digest,expires_at,verified_at,card_id,confirmed_at,effective_at)
        VALUES($1,$2,'admin',$3,$4,24,'\\x00',now(),now()-make_interval(hours=>$5),$6,
               now()-make_interval(hours=>$5)+interval '1 minute',
               now()-make_interval(hours=>$5)+interval '1 minute'+interval '24 hours')""",
        tenant, change, vault.seal(bank_details, payee.scope(tenant, change)), bank_details["account_number"][-4:],
        confirmed_hours if effective else 1, uuid4())
    return bank_details


async def settings(f, body, card=None):
    actor = f.current[0]
    binding = CONFIRMED.set((actor.tenant_id, actor.user_id, card or uuid4(), bank.SETTINGS_TOOL,
                             {"window_days": None, "reminder_days": None, **body}))
    try:
        return await f.client.post(ROOT + "/settings", json=body)
    finally:
        CONFIRMED.reset(binding)


async def post_credit(f, entry_id, invoice_id, card=None):
    actor = f.current[0]
    body = {"entry_id": str(entry_id), "invoice_id": str(invoice_id)}
    binding = CONFIRMED.set((actor.tenant_id, actor.user_id, card or uuid4(), bank.POST_TOOL, body))
    try:
        return await f.client.post(ROOT + "/review/confirm", json=body)
    finally:
        CONFIRMED.reset(binding)


async def ready_store(f, store="store.example", *, window=5, reminder=1):
    tenant = f.current[0].tenant_id
    add_sender(f, tenant)
    payee_details = await add_payee(f, tenant)
    response = await settings(f, {"store_id": store, "enabled": True, "window_days": window, "reminder_days": reminder})
    assert response.status_code == 200, response.text
    key_id = str(await f.raw.fetchval("SELECT key_id FROM tank.trigger_bank_settings WHERE tenant_id=$1 AND store_id=$2",
                                      tenant, store))
    return SimpleNamespace(tenant=tenant, store=store, key_id=key_id, key=f.room.keys[(str(tenant), key_id)],
                           payee=payee_details)


def order(order_id=None, total="25.00", currency="USD", email=None):
    order_id = order_id or uuid4().hex[:12]
    return {"order_id": order_id, "order_number": "#" + order_id[:6], "platform": "woocommerce",
            "lines": [{"name": "Item " + order_id[:4], "quantity": 2, "unit_price": "10.00", "total": "20.00"}],
            "totals": {"subtotal": "20.00", "shipping": "5.00", "tax": "0", "discount": "0", "total": total},
            "currency": currency, "buyer_email": email or address()}


async def room_call(f, store, path, body, **changes):
    raw = json.dumps(body).encode()
    return await f.client.post(ROOT + path, content=raw, headers=sign(store.key, raw, store.tenant, store.key_id, **changes))


async def sweep(f, tenant):
    with tenant_scope(tenant):
        return await bank.sweep_tenant(tenant)
