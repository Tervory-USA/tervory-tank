import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest
from fastapi import HTTPException

import command
import trigger_bank_transfer as bank
from bank_room import (ROOT, TABLES, add_payee, add_sender, order, post_credit, ready_store, room_call, settings,
                      sign, sweep)
from tenant_db import tenant_scope


def payee_values(store):
    return [store.payee[key] for key in ("account_holder", "bank_name", "account_number", "bank_code")]


async def invoice_row(f, tenant, order_id):
    return await f.raw.fetchrow("SELECT * FROM tank.trigger_bank_invoices WHERE tenant_id=$1 AND order_id=$2",
                                tenant, order_id)


@pytest.mark.asyncio
async def test_option_off_by_default_and_turned_on_only_with_window_payee_mail_and_confirm(clients):
    f = clients
    tenant = f.actor.tenant_id
    store = "off.example"
    # Without Confirm nothing changes.
    plain = await f.client.post(ROOT + "/settings", json={"store_id": store, "enabled": True, "window_days": 5,
                                                          "reminder_days": 1})
    assert plain.status_code == 409
    saved = await settings(f, {"store_id": store, "enabled": False, "window_days": 5, "reminder_days": 1})
    assert saved.status_code == 200 and saved.json()["enabled"] is False
    row = await f.raw.fetchrow("SELECT * FROM tank.trigger_bank_settings WHERE tenant_id=$1", tenant)
    assert row["enabled"] is False and row["key_state"] == "pending" and not f.room.keys
    # A store that never turned it on has no active key: the room cannot even ask.
    key = b"\x00" * 32
    body = json.dumps({}).encode()
    refused = await f.client.post(ROOT + "/availability", content=body,
                                  headers=sign(key, body, tenant, row["key_id"]))
    assert refused.status_code == 401
    assert (await settings(f, {"store_id": "nowindow.example", "enabled": True})).json()["detail"] == "window_required"
    assert (await settings(f, {"store_id": store, "enabled": True, "reminder_days": 5})).status_code == 422
    assert (await settings(f, {"store_id": store, "enabled": True})).json()["detail"] == "mail_not_configured"
    add_sender(f, tenant)
    await add_payee(f, tenant, effective=False)  # still inside its cooling period
    assert (await settings(f, {"store_id": store, "enabled": True})).json()["detail"] == "payee_not_effective"
    await add_payee(f, tenant)
    turned_on = await settings(f, {"store_id": store, "enabled": True})
    assert turned_on.status_code == 200 and turned_on.json() == {
        "store_id": store, "enabled": True, "window_days": 5, "reminder_days": 1}
    key_id = str(row["key_id"])
    key = f.room.keys[(str(tenant), key_id)]
    body = b"{}"
    answer = await f.client.post(ROOT + "/availability", content=body, headers=sign(key, body, tenant, key_id))
    assert answer.json() == {"available": True}
    listed = await f.client.get(ROOT + "/settings")
    assert listed.json()["stores"][-1]["enabled"] is True and "key" not in listed.text
    # Turning it off is immediate; the room's next request is refused.
    assert (await settings(f, {"store_id": store, "enabled": False})).json()["enabled"] is False
    answer = await f.client.post(ROOT + "/availability", content=body, headers=sign(key, body, tenant, key_id))
    assert answer.json() == {"available": False}
    refused = await f.client.post(ROOT + "/invoices", content=json.dumps(order()).encode(),
                                  headers=sign(key, json.dumps(order()).encode(), tenant, key_id))
    assert refused.status_code == 401  # signed over a different body


@pytest.mark.asyncio
async def test_invoice_once_per_order_effective_payee_only_and_never_in_responses_or_logs(clients, caplog):
    f = clients
    caplog.set_level(logging.DEBUG)
    store = await ready_store(f)
    pending = await add_payee(f, store.tenant, effective=False)  # a newer change still cooling
    request = order()
    first = await room_call(f, store, "/invoices", request)
    assert first.status_code == 200, first.text
    invoice = first.json()
    assert bank.valid_reference(invoice["payment_reference"])
    assert invoice["amount"] == "25.00" and invoice["currency"] == "USD" and invoice["sent"] is True
    [letter] = f.letters
    assert letter["to"] == request["buyer_email"] and letter["from"] == f.senders[str(store.tenant)]
    assert all(value in letter["text"] for value in payee_values(store))
    assert all(value not in letter["text"] for value in pending.values())
    assert invoice["payment_reference"] in letter["text"] and "2 Item" in letter["text"]
    again = await room_call(f, store, "/invoices", request)
    assert again.json() == invoice and len(f.letters) == 1
    other = await room_call(f, store, "/invoices", {**request, "totals": {**request["totals"], "shipping": "6.00",
                                                                          "total": "26.00"}})
    assert other.status_code == 409
    with_tenant = await room_call(f, store, "/invoices", {**request, "tenant_id": str(uuid4())})
    assert with_tenant.status_code == 422
    row = await invoice_row(f, store.tenant, request["order_id"])
    stored = json.dumps({k: str(v) for k, v in dict(row).items()})
    assert request["buyer_email"] not in stored
    assert all(value not in stored for value in payee_values(store))
    for text in (first.text, again.text, other.text, caplog.text, json.dumps(f.room.events)):
        assert all(value not in text for value in payee_values(store))
        assert request["buyer_email"] not in text
    # The window and reminder follow the store's settings.
    assert row["due_at"] - row["created_at"] == timedelta(days=5)
    assert row["due_at"] - row["reminder_at"] == timedelta(days=1)


@pytest.mark.asyncio
async def test_invoice_refused_without_a_store_payee_never_a_fallback(clients):
    f = clients
    store = await ready_store(f)
    await f.raw.execute("DELETE FROM tank.trigger_payee_changes WHERE tenant_id=$1", store.tenant)
    answer = await room_call(f, store, "/invoices", order())
    assert answer.status_code == 409 and answer.json()["detail"] == "bank_transfer_unavailable"
    assert not f.letters
    # Another tenant's effective payee is never used for this store.
    other = uuid4()
    await add_payee(f, other)
    assert (await room_call(f, store, "/invoices", order())).status_code == 409


@pytest.mark.asyncio
async def test_reference_check_character_and_uniqueness_per_tenant(clients):
    f = clients
    references = {bank.new_reference() for _ in range(2000)}
    assert len(references) == 2000 and all(bank.valid_reference(r) for r in references)
    sample = next(iter(references))
    for position in range(len(sample)):
        for character in bank.ALPHABET:
            if character != sample[position]:
                assert not bank.valid_reference(sample[:position] + character + sample[position + 1:])
    for position in range(len(sample) - 1):
        if sample[position] != sample[position + 1]:
            swapped = sample[:position] + sample[position + 1] + sample[position] + sample[position + 2:]
            assert not bank.valid_reference(swapped)
    assert not any(c in "ILOU" for r in references for c in r)
    assert not any("0Z" in r or "Z0" in r for r in references), "the one swap Luhn mod 32 cannot see"
    spaced = " ".join([sample[:3], sample[3:6].lower(), sample[6:]])
    assert bank.find_reference(spaced) == sample
    assert bank.find_reference("PAYMENT " + sample.lower() + " THANKS") == sample
    assert bank.find_reference("no reference here") is None
    store = await ready_store(f)
    first = (await room_call(f, store, "/invoices", order())).json()
    row = await f.raw.fetchrow("SELECT * FROM tank.trigger_bank_invoices WHERE tenant_id=$1 AND id=$2",
                               store.tenant, UUID(first["invoice_id"]))
    duplicate = {**dict(row), "id": uuid4(), "order_id": uuid4().hex}
    columns = ",".join(duplicate)
    values = ",".join(f"${i}" for i in range(1, len(duplicate) + 1))
    with pytest.raises(asyncpg.UniqueViolationError):
        await f.raw.execute(f"INSERT INTO tank.trigger_bank_invoices({columns}) VALUES({values})", *duplicate.values())


@pytest.mark.asyncio
async def test_signed_requests_replay_wrong_tenant_or_key_and_tampering_refused(clients):
    f = clients
    store = await ready_store(f)
    raw = json.dumps(order()).encode()
    headers = sign(store.key, raw, store.tenant, store.key_id)
    assert (await f.client.post(ROOT + "/invoices", content=raw, headers=headers)).status_code == 200
    assert (await f.client.post(ROOT + "/invoices", content=raw, headers=headers)).status_code == 409  # replay
    tampered = raw.replace(b"25.00", b"15.00")
    assert (await f.client.post(ROOT + "/invoices", content=tampered,
                                headers=sign(store.key, raw, store.tenant, store.key_id))).status_code == 401
    assert (await f.client.post(ROOT + "/invoices", content=raw,
                                headers=sign(b"\x01" * 32, raw, store.tenant, store.key_id))).status_code == 401
    assert (await f.client.post(ROOT + "/invoices", content=raw,
                                headers=sign(store.key, raw, uuid4(), store.key_id))).status_code == 401
    stale = (datetime.now(UTC) - timedelta(minutes=6)).isoformat().replace("+00:00", "Z")
    assert (await f.client.post(ROOT + "/invoices", content=raw,
                                headers=sign(store.key, raw, store.tenant, store.key_id, timestamp=stale))).status_code == 401
    no_room_key = {k: v for k, v in sign(store.key, raw, store.tenant, store.key_id).items() if k != "x-tank-key"}
    assert (await f.client.post(ROOT + "/invoices", content=raw, headers=no_room_key)).status_code == 401


@pytest.mark.asyncio
async def test_exact_posted_partial_over_ambiguous_missing_stay_in_review_and_admin_confirm(clients):
    f = clients
    store = await ready_store(f)
    invoices = [(await room_call(f, store, "/invoices", order())).json() for _ in range(6)]
    refs = [item["payment_reference"] for item in invoices]
    rows = [{"reference": "Payment " + refs[0].lower(), "amount": "25.00", "currency": "USD", "booked_on": "2026-11-26"},
            {"reference": refs[1], "amount": "20.00", "currency": "USD"},
            {"reference": refs[2], "amount": "30.00", "currency": "USD"},
            {"reference": refs[3], "amount": "25.00", "currency": "USD", "transaction_id": "a"},
            {"reference": refs[3], "amount": "25.00", "currency": "USD", "transaction_id": "b"},
            {"reference": "", "amount": "25.00", "currency": "USD"},
            {"reference": refs[4], "amount": "25.00", "currency": "ZAR"}]
    answer = await f.client.post(ROOT + "/statements/post", json=rows)
    assert [r["result"] for r in answer.json()["rows"]] == [
        "exact", "partial", "overpaid", "ambiguous_reference", "ambiguous_reference", "missing_reference",
        "currency_mismatch"]
    assert [r["posted"] for r in answer.json()["rows"]] == [True] + [False] * 6
    paid = await invoice_row(f, store.tenant, invoices[0]["order_id"])
    assert paid["status"] == "paid" and json.loads(paid["evidence"])["source"] == "statement"
    for item in invoices[1:]:
        assert (await invoice_row(f, store.tenant, item["order_id"]))["status"] == "open"
    # The same statement again: the posted credit is not posted twice and nothing is duplicated.
    again = await f.client.post(ROOT + "/statements/post", json=rows[:1])
    assert again.json()["rows"][0] == {"row": 1, "result": "invoice_not_open", "invoice_id": None, "posted": False}
    review = (await f.client.get(ROOT + "/review")).json()
    assert len(review["credits"]) == 7 and len(review["open_invoices"]) == 5
    events = await f.raw.fetch("SELECT * FROM tank.trigger_bank_events WHERE tenant_id=$1", store.tenant)
    assert [e["kind"] for e in events] == ["paid"]
    partial = next(c for c in review["credits"] if c["result"] == "partial")
    target = next(i for i in invoices if i["payment_reference"] == partial["reference"])
    # Admin posting needs Confirm.
    plain = await f.client.post(ROOT + "/review/confirm", json={"entry_id": partial["id"], "invoice_id": target["invoice_id"]})
    assert plain.status_code == 409
    card = uuid4()
    posted = await post_credit(f, partial["id"], target["invoice_id"], card)
    assert posted.status_code == 200 and posted.json()["posted"] is True
    assert (await post_credit(f, partial["id"], target["invoice_id"], card)).status_code == 200
    assert (await post_credit(f, partial["id"], invoices[2]["invoice_id"])).status_code == 409
    row = await invoice_row(f, store.tenant, target["order_id"])
    evidence = json.loads(row["evidence"])
    assert row["status"] == "paid" and evidence["source"] == "review" and evidence["posted_by"] == f.actor.user_id
    wrong_currency = next(c for c in review["credits"] if c["result"] == "currency_mismatch")
    assert (await post_credit(f, wrong_currency["id"], invoices[4]["invoice_id"])).status_code == 409
    assert len(await f.raw.fetch("SELECT 1 FROM tank.trigger_bank_events WHERE tenant_id=$1", store.tenant)) == 2


@pytest.mark.asyncio
async def test_reminder_before_window_end_expiry_and_signed_events_sent_once(clients):
    f = clients
    store = await ready_store(f)
    paid, unpaid = order(), order()
    paid_invoice = (await room_call(f, store, "/invoices", paid)).json()
    unpaid_invoice = (await room_call(f, store, "/invoices", unpaid)).json()
    assert len(f.letters) == 2
    assert (await sweep(f, store.tenant)).reminded == 0
    await f.raw.execute("UPDATE tank.trigger_bank_invoices SET reminder_at=now()-interval '1 second' WHERE tenant_id=$1",
                        store.tenant)
    await f.client.post(ROOT + "/statements/post", json=[
        {"reference": paid_invoice["payment_reference"], "amount": "25.00", "currency": "USD"}])
    f.room.failures = 1  # the first delivery fails and is retried with backoff
    first = await sweep(f, store.tenant)
    assert first.reminded == 1 and first.delivered == 0
    [reminder] = f.letters[2:]
    assert reminder["subject"] == unpaid_invoice["payment_reference"] and reminder["to"] == unpaid["buyer_email"]
    event = await f.raw.fetchrow("SELECT * FROM tank.trigger_bank_events WHERE tenant_id=$1", store.tenant)
    assert event["attempts"] == 1 and event["next_at"] > datetime.now(UTC) + timedelta(seconds=20)
    await f.raw.execute("UPDATE tank.trigger_bank_events SET next_at=now() WHERE tenant_id=$1", store.tenant)
    assert (await sweep(f, store.tenant)).delivered == 1
    await f.raw.execute("UPDATE tank.trigger_bank_invoices SET due_at=now()-interval '1 second' WHERE tenant_id=$1 "
                        "AND status='open'", store.tenant)
    expired = await sweep(f, store.tenant)
    assert expired.expired == 1 and expired.delivered == 1 and expired.reminded == 0
    for _ in range(2):
        nothing = await sweep(f, store.tenant)
        assert (nothing.expired, nothing.delivered, nothing.reminded, nothing.sent) == (0, 0, 0, 0)
    assert len(f.letters) == 3
    assert [e["kind"] for e in f.room.events] == ["paid", "expired"]
    for body, invoice in zip(f.room.events, (paid_invoice, unpaid_invoice), strict=True):
        assert set(body) == {"kind", "order_id", "invoice_id", "payment_reference", "amount", "currency", "at",
                             "idempotency_key"}
        assert body["order_id"] == invoice["order_id"] and body["invoice_id"] == invoice["invoice_id"]
        assert body["amount"] == "25.00" and body["currency"] == "USD" and body["at"].endswith("Z")
        assert body["idempotency_key"] == f"bank-{body['kind']}-{invoice['invoice_id']}"
        text = json.dumps(body)
        assert all(v not in text for v in payee_values(store)) and "@" not in text
    # A posted credit after expiry is not posted: it waits in review.
    late = await f.client.post(ROOT + "/statements/post", json=[
        {"reference": unpaid_invoice["payment_reference"], "amount": "25.00", "currency": "USD"}])
    assert late.json()["rows"][0]["result"] == "invoice_not_open"


@pytest.mark.asyncio
async def test_unsent_invoice_retried_by_sweep(clients):
    f = clients
    store = await ready_store(f)
    f.mail_down = True
    invoice = (await room_call(f, store, "/invoices", order())).json()
    assert invoice["sent"] is False and not f.letters
    f.mail_down = False
    assert (await sweep(f, store.tenant)).sent == 0  # backoff
    await f.raw.execute("UPDATE tank.trigger_bank_invoices SET next_send_at=now() WHERE tenant_id=$1", store.tenant)
    assert (await sweep(f, store.tenant)).sent == 1 and len(f.letters) == 1
    assert (await sweep(f, store.tenant)).sent == 0


@pytest.mark.asyncio
async def test_tenant_isolation_and_rls_on_every_new_table(clients):
    f = clients
    store = await ready_store(f)
    invoice = (await room_call(f, store, "/invoices", order())).json()
    for table in TABLES:
        assert await f.raw.fetchval("SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
                                    "WHERE oid=$1::regclass", "tank." + table)
        assert await f.raw.fetchval("SELECT count(*) FROM pg_policy WHERE polrelid=$1::regclass", "tank." + table) == 2
    stranger = uuid4()
    with tenant_scope(stranger):
        rows = await f.pool.fetch("SELECT * FROM tank.trigger_bank_invoices")
    assert rows == []
    with tenant_scope(store.tenant):
        assert len(await f.pool.fetch("SELECT * FROM tank.trigger_bank_invoices")) == 1
    f.current[0] = command.Actor(stranger, uuid4().hex, False, tenant_admin=True)
    review = await f.client.get(ROOT + "/review")
    assert review.json() == {"credits": [], "open_invoices": []}
    posted = await f.client.post(ROOT + "/statements/post", json=[
        {"reference": invoice["payment_reference"], "amount": "25.00", "currency": "USD"}])
    assert posted.json()["rows"][0]["result"] == "unknown_reference"
    member = command.Actor(store.tenant, uuid4().hex, False, tenant_admin=False)
    f.current[0] = member
    assert (await f.client.get(ROOT + "/review")).status_code == 403
    assert (await f.client.post(ROOT + "/statements/post", json=[])).status_code == 403


@pytest.mark.asyncio
async def test_dealer_step_waits_for_posted_payment_and_never_for_expired(clients):
    f = clients
    store = await ready_store(f)
    open_order, paid_order, expired_order = order(), order(), order()
    for item in (open_order, paid_order, expired_order):
        await room_call(f, store, "/invoices", item)
    paid = await invoice_row(f, store.tenant, paid_order["order_id"])
    await f.client.post(ROOT + "/statements/post", json=[
        {"reference": paid["reference"], "amount": "25.00", "currency": "USD"}])
    await f.raw.execute("UPDATE tank.trigger_bank_invoices SET due_at=now()-interval '1 second' WHERE tenant_id=$1 "
                        "AND order_id=$2", store.tenant, expired_order["order_id"])
    await sweep(f, store.tenant)
    with tenant_scope(store.tenant):
        async with f.pool.acquire() as conn:
            for reference, detail in ((open_order["order_id"], "awaiting_payment"),
                                      (open_order["order_number"], "awaiting_payment"),
                                      (expired_order["order_id"], "order_expired")):
                with pytest.raises(HTTPException) as refused:
                    await bank.transfer_gate(conn, store.tenant, reference)
                assert refused.value.status_code == 409 and refused.value.detail == detail
            await bank.transfer_gate(conn, store.tenant, paid_order["order_id"])
            await bank.transfer_gate(conn, store.tenant, "card-paid-order")  # not a bank-transfer order
    with tenant_scope(uuid4()):
        async with f.pool.acquire() as conn:
            await bank.transfer_gate(conn, store.tenant, open_order["order_id"])  # RLS: another tenant sees nothing


@pytest.mark.asyncio
async def test_bank_feed_built_to_the_interface_same_matching_rules(clients, monkeypatch):
    f = clients
    store = await ready_store(f)
    assert bank.PROVIDERS == {}
    assert (await f.client.put(ROOT + "/feeds/any-bank", json={"credentials": {"token": "x"}})).status_code == 503
    first, second = (await room_call(f, store, "/invoices", order())).json(), (await room_call(f, store, "/invoices", order())).json()
    seen = []

    class Feed:
        async def credits(self, credentials, cursor):
            seen.append((credentials, cursor))
            return [{"reference": first["payment_reference"], "amount": "25.00", "currency": "USD", "transaction_id": "1"},
                    {"reference": second["payment_reference"], "amount": "24.99", "currency": "USD", "transaction_id": "2"}], "c1"

    monkeypatch.setitem(bank.PROVIDERS, "fixture-bank", Feed())
    assert (await f.client.put(ROOT + "/feeds/fixture-bank", json={"credentials": {"token": "x"}})).status_code == 503
    monkeypatch.setenv("TRIGGER_BANK_FEED_PROVIDERS", "fixture-bank")
    secret = uuid4().hex
    connected = await f.client.put(ROOT + "/feeds/fixture-bank", json={"credentials": {"token": secret}})
    assert connected.json() == {"provider": "fixture-bank", "connected": True}
    row = await f.raw.fetchrow("SELECT * FROM tank.trigger_bank_feeds WHERE tenant_id=$1", store.tenant)
    assert secret not in str(dict(row))
    await sweep(f, store.tenant)
    assert seen == [({"token": secret}, None)]
    assert (await invoice_row(f, store.tenant, first["order_id"]))["status"] == "paid"
    assert (await invoice_row(f, store.tenant, second["order_id"]))["status"] == "open"
    review = (await f.client.get(ROOT + "/review")).json()["credits"]
    assert [(c["source"], c["result"]) for c in review] == [("feed", "partial")]


@pytest.mark.asyncio
async def test_live_proof_only_for_the_configured_store_with_a_matched_delivered_credit(clients, monkeypatch):
    f = clients
    store = await ready_store(f)
    token = uuid4().hex
    monkeypatch.setenv("TRIGGER_BANK_TRANSFER_PROOF_TOKEN", token)
    monkeypatch.setenv("TRIGGER_BANK_TRANSFER_PROOF_TENANT", str(store.tenant))
    path = ROOT + "/audit/proof"
    assert (await f.client.get(path)).status_code == 404
    assert (await f.client.get(path, headers={"x-bank-transfer-audit": token})).status_code == 409
    invoice = (await room_call(f, store, "/invoices", order())).json()
    await f.client.post(ROOT + "/statements/post", json=[
        {"reference": invoice["payment_reference"], "amount": "25.00", "currency": "USD"}])
    assert (await f.client.get(path, headers={"x-bank-transfer-audit": token})).status_code == 409  # not delivered
    await sweep(f, store.tenant)
    proof = await f.client.get(path, headers={"x-bank-transfer-audit": token})
    assert proof.json() == {"tenant_id": str(store.tenant), "verified": True}
