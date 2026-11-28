"""Tank's store-key corridor and the paid-order signing contract."""
import base64
import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from chassis.tenant_db import tenant_scope
from rigbox.cart_store import CartStore
from rigbox.commerce import origin
from rigbox.rooms import owner, quiesced, require_owner

router = APIRouter()
ENVELOPE_CONTEXT = b'access:browser:rig:tax-order-report'


def room_key_ok(request):
    expected = os.environ.get('TANK_KEY', '').encode()
    given = request.headers.getlist('x-tank-key')
    return bool(expected) and len(given) == 1 and hmac.compare_digest(expected, given[0].encode())


def store_id(config):
    """Checkout snapshots retain the original store even after reconnection."""
    if config.get('store_id'):
        return config['store_id']
    if config.get('platform') == 'bigcommerce':
        return config['store_hash']
    return urlsplit(origin(config['site'])).hostname


def key_row(store):
    return 'tax_key_' + hashlib.sha256(store.encode()).hexdigest()


def decode(value):
    return base64.b64decode(value, altchars=b'-_', validate=True)


def opened(sealed, context=ENVELOPE_CONTEXT):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    raw = decode(sealed)
    wrapping = decode(os.environ['ACCESS_BROWSER_KEY_RIG'])
    if len(wrapping) != 32:
        raise ValueError()
    return json.loads(AESGCM(wrapping).decrypt(raw[:12], raw[12:], context))


def signing_key(row, tenant, store, context=ENVELOPE_CONTEXT):
    if not row or 'sealed' not in row:
        raise ValueError()
    data = opened(row['sealed'], context)
    if (data['tenant_id'], data['store_id'], data['key_id']) != (str(tenant), store, row['key_id']):
        raise ValueError()
    value = decode(data['key'])
    if len(value) != 32:
        raise ValueError()
    return value


async def receive(rows, tenant, sealed, *, context=ENVELOPE_CONTEXT, row_name=None):
    from cryptography.exceptions import InvalidTag
    try:
        data = opened(sealed, context)
        UUID(data['nonce'])
        if type(data['at']) is not int or abs(time.time() - data['at']) > 60 or data['tenant_id'] != tenant:
            return 403
        store = data['store_id']
        key_id = str(UUID(data['key_id']))
        if not isinstance(store, str) or not store or key_id != data['key_id']:
            return 400
        revoke = data.get('action') == 'revoke'
        if data.get('action') not in (None, 'install', 'revoke'):
            return 400
        if not revoke and (len(decode(data['key'])) != 32 or type(data.get('generation', 0)) is not int):
            return 400
    except (InvalidTag, ValueError, TypeError, KeyError, AttributeError):
        return 403
    identity = (row_name or key_row)(store)
    tombstone = identity + '_' + key_id
    async with rows.lock(tenant, identity) as locked:
        current = await locked.get(tenant, identity) or {}
        if revoke:
            await locked.put(tenant, tombstone, {'revoked': True})
            if current.get('key_id') == key_id:
                await locked.put(tenant, identity, {k: v for k, v in current.items() if k in ('at', 'generation', 'key_id')})
        else:
            if await locked.get(tenant, tombstone):
                return 409
            generation = data.get('generation')
            if current:
                if current['key_id'] == key_id:
                    if (not current.get('sealed') or current['generation'] != generation
                            or not hmac.compare_digest(signing_key(current, tenant, store, context), decode(data['key']))):
                        return 409
                    return 204
                # Tank sends a monotonic generation. For an unversioned envelope
                # use its authenticated issue time, refusing ambiguous ordering.
                if generation is None:
                    if current['generation'] is not None or data['at'] <= current['at']:
                        return 409
                elif current['generation'] is not None and generation <= current['generation']:
                    return 409
                await locked.put(tenant, identity + '_' + current['key_id'], {'revoked': True})
            await locked.put(tenant, identity, {'key_id': key_id, 'generation': generation,
                                                'at': data['at'], 'sealed': sealed})
    return 204


@router.post('/internal/tax/order-report-key', include_in_schema=False)
async def order_report_key(request: Request):
    if not room_key_ok(request):
        return Response(status_code=401)
    if quiesced():
        return Response(status_code=503)
    if not os.environ.get('ACCESS_BROWSER_KEY_RIG'):
        return Response(status_code=503)
    try:
        (named,) = request.query_params.getlist('tenant_id')
        tenant = str(UUID(named))
        require_owner(tenant)
        packet = await request.json()
        if not isinstance(packet, dict) or set(packet) != {'sealed'} or not isinstance(packet['sealed'], str):
            return Response(status_code=400)
        with tenant_scope(tenant):
            status = await receive(CartStore(request.app.state.rig.store), tenant, packet['sealed'])
    except (ValueError, UnicodeError):
        status = 400
    return Response(status_code=status)


def signature(key, tenant, key_id, timestamp, nonce, raw):
    fields = (str(tenant), key_id, timestamp, nonce, hashlib.sha256(raw).hexdigest())
    digest = hmac.digest(key, '\n'.join(fields).encode(), 'sha256')
    return base64.urlsafe_b64encode(digest).decode().rstrip('=')


def signed_headers(key, tenant, key_id, raw):
    timestamp = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    nonce = str(uuid4())
    return {'x-tervory-tenant': str(tenant), 'x-tervory-key-id': key_id, 'x-tervory-timestamp': timestamp,
            'x-tervory-nonce': nonce, 'x-tervory-signature': signature(key, tenant, key_id, timestamp, nonce, raw)}


def mount_store_room(app):
    """Only a tenant-bound room gets Tank's direct port-8000 delivery path."""
    tenant = owner()
    if not tenant:
        return

    @app.post('/internal/tax/order-report-key', include_in_schema=False)
    async def direct(request: Request):
        if (request.headers.get('host') != f'rig-room-{tenant}:8000'
                or any(h == 'forwarded' or h.startswith('x-forwarded-') for h in request.headers)):
            return Response(status_code=404)
        return await order_report_key(request)
