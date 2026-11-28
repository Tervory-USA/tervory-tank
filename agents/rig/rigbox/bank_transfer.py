"""Pay by bank transfer beside the store's own checkout. Any store, any legal industry.

The buyer's bank pays the store's own bank account (ACH, wire, RTP/FedNow, EFT). Rig never
takes, holds or moves money and never sees the store's bank details: Tank's Trigger CRM
sends the store's invoice. Rig creates the order unpaid in the store's own platform, holds
it with reason "awaiting_payment", and acts only on Tank's signed "paid" or "expired" event.
The paid event clears only that reason; every other hold keeps its own owner and step.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from chassis.tenant_db import tenant_scope
from rigbox import tax_keys
from rigbox.commerce import CommerceError, money

HOLD = 'awaiting_payment'
STATE = 'held_awaiting_payment'
KEY_CONTEXT = b'access:browser:rig:bank-transfer'
INVOICE_ROUTE = '/v1/trigger/crm/bank-transfer/invoices'
AVAILABILITY_ROUTE = '/v1/trigger/crm/bank-transfer/availability'
WINDOW = timedelta(minutes=5)
RETRY = 30
EVENT_FIELDS = {'kind', 'order_id', 'invoice_id', 'payment_reference', 'amount', 'currency', 'at', 'idempotency_key'}
router = APIRouter()


class BankTransferError(CommerceError):
    """Machine code only; no order, buyer or bank data."""


def key_row(store: str) -> str:
    return 'bank_key_' + hashlib.sha256(store.encode()).hexdigest()


def store_key(config) -> tuple[str, str]:
    store = tax_keys.store_id(config)
    return store, key_row(store)


def held(row) -> bool:
    return HOLD in (row.get('holds') or {})


# --- calls to Tank, signed with the store's bank-transfer key ---------------------------

async def tank_call(cart, tenant, config, route, body) -> dict:
    tank = getattr(cart, 'tank', None)
    if not tank or not getattr(tank, '_api_key', None):
        raise BankTransferError('bank_transfer_unavailable')
    store, identity = store_key(config)
    row = await cart.rows.get(tenant, identity)
    if not row or not row.get('sealed'):
        raise BankTransferError('bank_transfer_unavailable')
    key = tax_keys.signing_key(row, tenant, store, KEY_CONTEXT)
    raw = json.dumps(body, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    headers = {**tax_keys.signed_headers(key, tenant, row['key_id'], raw), 'x-tank-key': tank._api_key,
               'content-type': 'application/json'}
    try:
        async with asyncio.timeout(20):
            response = await tank._http.post(tank._base + route, headers=headers, content=raw, follow_redirects=False)
    except Exception:
        raise BankTransferError('tank_unavailable') from None
    if response.status_code == 409:
        raise BankTransferError('bank_transfer_unavailable')
    if response.status_code != 200:
        raise BankTransferError('tank_unavailable')
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise BankTransferError('tank_unavailable')
    return answer


async def available(cart, tenant, config) -> bool:
    try:
        return (await tank_call(cart, tenant, config, AVAILABILITY_ROUTE, {})).get('available') is True
    except BankTransferError:
        return False


def saving(config, total: Decimal, currency: str) -> dict | None:
    """Only from the store's own surcharge setting: the card surcharge its checkout adds."""
    surcharge = config.get('card_surcharge')
    if not isinstance(surcharge, dict):
        return None
    if 'percent' in surcharge:
        value = (total * Decimal(surcharge['percent']) / 100).quantize(Decimal('.01'))
    else:
        if surcharge.get('currency') != currency:
            return None
        value = Decimal(surcharge['amount'])
    return {'amount': money(value), 'currency': currency} if value > 0 else None


def surcharge_setting(data: dict) -> dict | None:
    if data == {}:
        return None
    try:
        if set(data) == {'percent'} and isinstance(data['percent'], str):
            percent = Decimal(data['percent'])
            if percent.is_finite() and 0 < percent < 100:
                return {'percent': format(percent, 'f')}
        if set(data) == {'amount', 'currency'} and isinstance(data['amount'], str) and isinstance(data['currency'], str):
            if len(data['currency']) == 3 and data['currency'].isupper() and Decimal(money(data['amount'])) > 0:
                return {'amount': money(data['amount']), 'currency': data['currency']}
    except (ArithmeticError, ValueError, CommerceError):
        pass
    raise CommerceError('config')


def invoice_request(row, buyer) -> dict:
    remote = row['remote']
    lines = [{'name': ' '.join(str(line.get('title') or line['product_id']).split())[:255], 'quantity': line['quantity'],
              'unit_price': money(line['price']), 'total': money(Decimal(line['price']) * line['quantity'])}
             for line in row['lines']]
    totals = {key: remote['totals'][key] for key in ('subtotal', 'shipping', 'tax', 'discount', 'total')}
    return {'order_id': remote['order_id'], 'order_number': remote['order_number'], 'platform': row['config']['platform'],
            'lines': lines, 'totals': totals, 'currency': remote['currency'], 'buyer_email': buyer['email']}


async def request_invoice(cart, tenant, checkout_id) -> dict:
    """Idempotent per order at Tank. The buyer's email is kept only until Tank has it."""
    async with cart.rows.lock(tenant, checkout_id) as rows:
        row = await rows.get(tenant, checkout_id)
        if not row or row['state'] != STATE or row['bank_transfer'].get('invoice_id'):
            return row
        buyer = row['bank_transfer'].get('buyer')
        if not buyer:
            return row
        now = cart.clock()
        if row['bank_transfer'].get('next_at') and now < datetime.fromisoformat(row['bank_transfer']['next_at']):
            return row
        try:
            answer = await tank_call(cart, tenant, row['config'], INVOICE_ROUTE, invoice_request(row, buyer))
            if (answer.get('order_id') != row['remote']['order_id'] or money(answer.get('amount')) != row['remote']['total']
                    or answer.get('currency') != row['remote']['currency']):
                raise BankTransferError('invoice_mismatch')
            UUID(str(answer.get('invoice_id')))
        except (CommerceError, ValueError):
            row['bank_transfer']['next_at'] = (now + timedelta(seconds=RETRY)).isoformat()
            await rows.put(tenant, checkout_id, row)
            return row
        row['bank_transfer'].pop('buyer', None)
        row['bank_transfer'].pop('next_at', None)
        row['bank_transfer'].update(invoice_id=answer['invoice_id'], payment_reference=answer['payment_reference'],
                                    due_at=answer['due_at'])
        await rows.put(tenant, checkout_id, row)
        return row


def buyer_fields(buyer, platform) -> dict:
    if not isinstance(buyer, dict) or set(buyer) - {'email', 'billing_address'}:
        raise CommerceError('invalid')
    email = buyer.get('email')
    if (not isinstance(email, str) or len(email) > 254 or email.count('@') != 1 or any(c.isspace() for c in email)
            or '.' not in email.split('@')[1]):
        raise CommerceError('invalid')
    result = {'email': email}
    if platform == 'bigcommerce':
        # BigCommerce's v2 order create requires a billing address (Orders API: billing_address).
        address = buyer.get('billing_address')
        fields = ('first_name', 'last_name', 'street_1', 'city', 'state', 'zip', 'country_iso2')
        if not isinstance(address, dict) or set(address) - set(fields) or not all(
                isinstance(address.get(k), str) and address[k].strip() and len(address[k]) <= 255 for k in fields):
            raise CommerceError('billing_address_required')
        result['billing_address'] = {**address, 'email': email}
    return result


# --- the signed events from Tank --------------------------------------------------------

async def key_for(cart, tenant, key_id):
    for row in await cart.rows.prefixed(tenant, 'bank_key_'):
        if row.get('key_id') == key_id and row.get('sealed'):
            return row
    return None


def timestamp(value: str) -> datetime:
    moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if moment.tzinfo is None or moment.utcoffset() != timedelta(0):
        raise ValueError()
    return moment


async def verify(cart, tenant, headers, raw: bytes) -> dict:
    """Same scheme as the store's tax reports, from Tank to the room. Replays are refused."""
    try:
        names = ('tenant', 'key-id', 'timestamp', 'nonce', 'signature')
        values = []
        for name in names:
            found = headers.getlist('x-tervory-' + name)
            if len(found) != 1 or not found[0] or not found[0].isascii() or not found[0].isprintable():
                raise ValueError()
            values.append(found[0])
        named, key_id, stamp, nonce, signature = values
        if str(UUID(named)) != tenant or str(UUID(key_id)) != key_id:
            raise ValueError()
        UUID(nonce)
        signed_at = timestamp(stamp)
    except (ValueError, TypeError):
        raise BankTransferError('unauthorized') from None
    now = cart.clock()
    row = await key_for(cart, tenant, key_id)
    if row is None or abs(now - signed_at) > WINDOW:
        raise BankTransferError('unauthorized')
    data = tax_keys.opened(row['sealed'], KEY_CONTEXT)
    key = tax_keys.decode(data['key'])
    expected = tax_keys.signature(key, tenant, key_id, stamp, nonce, raw)
    if data['tenant_id'] != tenant or not hmac.compare_digest(expected, signature):
        raise BankTransferError('unauthorized')
    identity = 'bank_nonce_' + hashlib.sha256(nonce.encode()).hexdigest()
    async with cart.rows.lock(tenant, identity) as rows:
        if await rows.get(tenant, identity):
            raise BankTransferError('replayed')
        await rows.put(tenant, identity, {'expires_at': (max(now, signed_at) + WINDOW).isoformat()})
    try:
        event = json.loads(raw)
        if not isinstance(event, dict) or set(event) != EVENT_FIELDS or event['kind'] not in ('paid', 'expired'):
            raise ValueError()
        if not all(isinstance(event[k], str) and event[k] for k in EVENT_FIELDS):
            raise ValueError()
        UUID(event['invoice_id'])
        timestamp(event['at'])
    except (ValueError, TypeError, KeyError):
        raise BankTransferError('invalid') from None
    return event


async def checkout_for(cart, tenant, event):
    for row in await cart.rows.checkouts(tenant):
        bank = row.get('bank_transfer') or {}
        if row.get('payment') == 'bank_transfer' and (row.get('remote') or {}).get('order_id') == event['order_id']:
            if bank.get('invoice_id') and bank['invoice_id'] != event['invoice_id']:
                raise BankTransferError('order_mismatch')
            return row['id']
    raise BankTransferError('order_mismatch')


async def apply(cart, tenant, event) -> dict:
    """Idempotent at the room: each idempotency key acts once."""
    checkout_id = await checkout_for(cart, tenant, event)
    notify = None
    async with cart.rows.lock(tenant, checkout_id) as rows:
        row = await rows.get(tenant, checkout_id)
        bank = row['bank_transfer']
        if event['idempotency_key'] in bank.get('events', []):
            return row
        if money(event['amount']) != row['remote']['total'] or event['currency'] != row['remote']['currency']:
            raise BankTransferError('order_mismatch')
        if not held(row):
            raise BankTransferError('order_not_held')
        platform = await cart.platform(tenant, row['config'])
        if event['kind'] == 'paid':
            await platform.mark_paid(row['remote'])
            holds = dict(row['holds'])
            holds.pop(HOLD)
            row['holds'] = holds
            row.update(state='paid_pending', paid_order_id=row['remote']['order_id'],
                       paid_order_number=row['remote']['order_number'], paid_total=row['remote']['total'],
                       late_payment=False)
            bank['paid'] = {'invoice_id': event['invoice_id'], 'payment_reference': event['payment_reference'],
                            'at': event['at']}
            # The same paid-order path as a card payment: the jurisdiction review starts as it always does.
            row['jurisdiction_checked'] = True
            if await cart._needs_review(tenant, row, await cart.restricted_skus(tenant)):
                from rigbox import jurisdiction
                jurisdiction.hold(row, cart.clock())
            from rigbox import tax_reports
            if tax_reports.enabled():
                await tax_reports.enqueue(rows, tenant, row, row['config']['platform'], now=cart.clock())
            notify = getattr(cart, 'bank_paid', None)
        else:
            await platform.cancel_order(row['remote'])
            await cart.rows.release(tenant, row['lines'], cart.clock())
            holds = dict(row['holds'])
            holds.pop(HOLD)
            row['holds'] = holds
            row['state'] = 'expired'
            bank['expired'] = {'invoice_id': event['invoice_id'], 'at': event['at']}
            notify = getattr(cart, 'bank_expired', None)
        bank['events'] = (bank.get('events', []) + [event['idempotency_key']])[-20:]
        await rows.put(tenant, checkout_id, row)
    if event['kind'] == 'paid':
        row = await cart._fulfil(tenant, row)
    if notify is not None:
        await notify(tenant, checkout_id, row)
    return row


async def receive_event(request: Request, tenant: str):
    from rigbox.cart_api import cart as current_cart
    raw = await request.body()
    if len(raw) > 16000:
        return Response(status_code=413)
    cart = current_cart(request)
    try:
        event = await verify(cart, tenant, request.headers, raw)
        row = await apply(cart, tenant, event)
    except BankTransferError as exc:
        logging.getLogger(__name__).exception('Bank transfer event rejected')
        status = {'unauthorized': 401, 'invalid': 422}.get(str(exc), 409)
        return JSONResponse({'error': {'code': 'invalid'}}, status_code=status)
    except CommerceError:
        # The store platform did not confirm: Tank retries the event with backoff.
        return JSONResponse({'error': {'code': 'platform_unavailable'}}, status_code=503)
    return JSONResponse({'state': row['state']}, headers={'Cache-Control': 'no-store'})


def tenant_of(request):
    from rigbox.rooms import require_owner
    (named,) = request.query_params.getlist('tenant_id')
    tenant = str(UUID(named))
    require_owner(tenant)
    return tenant


@router.post('/internal/bank-transfer/key', include_in_schema=False)
async def install_key(request: Request):
    from rigbox.cart_store import CartStore
    from rigbox.rooms import quiesced
    if not tax_keys.room_key_ok(request):
        return Response(status_code=401)
    if quiesced() or not os.environ.get('ACCESS_BROWSER_KEY_RIG'):
        return Response(status_code=503)
    try:
        tenant = tenant_of(request)
        packet = await request.json()
        if not isinstance(packet, dict) or set(packet) != {'sealed'} or not isinstance(packet['sealed'], str):
            return Response(status_code=400)
        with tenant_scope(tenant):
            status = await tax_keys.receive(CartStore(request.app.state.rig.store), tenant, packet['sealed'],
                                            context=KEY_CONTEXT, row_name=key_row)
    except (ValueError, UnicodeError):
        status = 400
    return Response(status_code=status)


@router.post('/internal/bank-transfer/events', include_in_schema=False)
async def events(request: Request):
    from rigbox.rooms import quiesced
    if not tax_keys.room_key_ok(request):
        return Response(status_code=401)
    if quiesced():
        return Response(status_code=503)
    try:
        tenant = tenant_of(request)
    except (ValueError, UnicodeError):
        return Response(status_code=400)
    with tenant_scope(tenant):
        return await receive_event(request, tenant)


async def advance(cart, tenant, candidate) -> None:
    """Sweep: retry the invoice request. Expiry comes only from Tank's signed event."""
    await request_invoice(cart, tenant, candidate['id'])


async def live_proof(cart, tenant, site) -> dict:
    """A real bank-transfer order released from its hold by a signed paid event."""
    from urllib.parse import urlsplit
    config = await cart.config(tenant)
    if not site or urlsplit(config.get('site') or '').hostname != site:
        raise CommerceError('store_mismatch')
    released = [row for row in await cart.rows.checkouts(tenant)
                if row.get('payment') == 'bank_transfer' and (row.get('bank_transfer') or {}).get('paid')
                and not held(row) and row['config'].get('site') == config.get('site')]
    if not released:
        raise CommerceError('awaiting_paid_order')
    platform = await cart.platform(tenant, config)
    for row in released:
        if not await platform.is_paid(row['remote']):
            raise CommerceError('platform_not_paid')
    return {'tenant_id': str(tenant), 'site': site, 'released': len(released)}



def mount_store_room(app):
    """Only a tenant-bound room gets Tank's direct port-8000 delivery path, as for tax keys."""
    from rigbox.rooms import owner
    tenant = owner()
    if not tenant:
        return

    def direct(handler):
        async def route(request: Request):
            if (request.headers.get('host') != f'rig-room-{tenant}:8000'
                    or any(h == 'forwarded' or h.startswith('x-forwarded-') for h in request.headers)):
                return Response(status_code=404)
            return await handler(request)
        return route

    app.add_api_route('/internal/bank-transfer/key', direct(install_key), methods=['POST'], include_in_schema=False)
    app.add_api_route('/internal/bank-transfer/events', direct(events), methods=['POST'], include_in_schema=False)
