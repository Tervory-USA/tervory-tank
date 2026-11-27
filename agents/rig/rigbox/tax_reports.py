"""Paid-order tax reports to Tank's tax engine. Off unless RIG_TAX_REPORTS is set.

Rig never takes, holds or moves money: this only reports what the store's own
checkout charged. The report is queued in the paid-order transaction and sent by
a separate worker, so fulfilment never waits on it. Tank's auth names the tenant.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import UUID

from rigbox import tax_keys
from rigbox.commerce import CENT, CommerceError, tax_order

SETTING = 'RIG_TAX_REPORTS'
ROUTE = '/v1/access/tax/orders'
PREFIX = 'tx_'
# Per tenant. At the cap the oldest queued reports are dropped first (and
# counted in the log); sending is also oldest first.
CAP = 2000
BATCH = 25
BACKOFF = (30, 3600)
INTERVAL = 15
log = logging.getLogger(__name__)


class TaxReportError(Exception):
    """Machine code only; no order or buyer data."""


def enabled() -> bool:
    return os.environ.get(SETTING, '').strip().lower() in {'1', 'true', 'on'}


def idempotency_key(tenant, platform, order_id, kind='sale') -> str:
    """Stable per tenant and store order; a later refund or cancel gets its own key."""
    digest = hashlib.sha256('|'.join((str(UUID(str(tenant))), platform, str(order_id), kind)).encode()).hexdigest()
    return 'rig-' + kind + '-' + digest[:48]


def job_id(key: str) -> str:
    return PREFIX + hashlib.sha256(key.encode()).hexdigest()[:40]


async def enqueue(rows, tenant, row, platform, *, now):
    """Called under the paid-order lock with the paid write. Never raises."""
    try:
        key = idempotency_key(tenant, platform, row['paid_order_id'])
        legacy_id = job_id(key)
        store = tax_keys.store_id(row['config']) if row.get('config') else None
        identity = job_id(key + '\n' + store) if store else legacy_id
        job = {'id': identity, 'kind': 'sale', 'idempotency_key': key, 'platform': platform,
               'order_id': row['paid_order_id'], 'checkout_id': row['id'], 'queued_at': now.isoformat(),
               'next_at': now.isoformat(), 'attempts': 0, 'report': None}

        async def persist():
            if store:
                prior = await rows.get(tenant, legacy_id)
                if prior and prior['checkout_id'] == row['id']:
                    return
            if await rows.get(tenant, identity) is None:
                await rows.put(tenant, identity, job)

        connection = getattr(rows, 'conn', None)
        if connection is None:
            await persist()
        else:
            async with connection.transaction():  # A savepoint: a failure never undoes the payment.
                await persist()
    except Exception:
        log.warning('Tax report was not queued')


def matches_product(store, rig):
    mapping = rig.get('platform_product') or {}
    if not mapping or rig.get('kind') != 'stock':
        return False
    if 'product_id' in mapping and str(store.get('product_id')) != str(mapping['product_id']):
        return False
    return str(store.get('variant_id') or '') == str(mapping.get('variant_id') or '')


def build(tenant, job, order, checkout_lines, catalogue) -> dict:
    """Contract body. Only jurisdiction fields; money as decimal strings."""
    products = {p['sku']: p for p in catalogue}
    unused = list(checkout_lines)
    lines = []
    for line in order['lines']:
        rig = next((r for r in unused if line.get('rig_line') and r['id'] == line['rig_line']), None)
        rig = rig or next((r for r in unused if matches_product(line['store_product'], r)), None)
        rig = rig or next((r for r in unused if r.get('kind') != 'stock' and r.get('title') == line.get('title')
                           and r.get('quantity') == line['quantity']), None)
        if rig is not None:
            unused.remove(rig)
        product = products.get(rig['product_id']) if rig else None
        store = line['store_product']
        lines.append({'line_id': line['line_id'], 'sku': line['sku'],
                      'catalogue_id': rig['product_id'] if rig else 'store:' + str(store.get('variant_id') or store.get('product_id') or line['line_id']),
                      'regulated_class': (product or {}).get('regulated_class') or None,
                      'quantity': line['quantity'], 'net_amount': line['net_amount'],
                      'tax_charged': line['tax_charged'], 'tax_lines': line['tax_lines']})
    parts = [(Decimal(x['net_amount']), Decimal(x['tax_charged'])) for x in [*lines, order['shipping'], *order['fees']]]
    taxed = sum(1 for _, tax in parts if tax)
    tolerance = CENT * max(1, taxed)
    total = sum(net + tax for net, tax in parts)
    tax = sum(tax for _, tax in parts)
    matched = (abs(total - Decimal(order['order_total'])) <= tolerance
               and abs(tax - Decimal(order['tax_total'])) <= tolerance)
    return {'kind': job['kind'], 'order_id': str(job['order_id']), 'store_platform': job['platform'],
            'paid_at': order['paid_at'], 'currency': order['currency'], 'ship_to': order['ship_to'],
            'lines': lines, 'shipping': order['shipping'], 'fees': order['fees'],
            'tax_total': order['tax_total'], 'order_total': order['order_total'],
            'reconciliation': 'matched' if matched else 'mismatch',
            'idempotency_key': job['idempotency_key']}


async def send(tank, body, tenant, key_id, key):
    if not tank or not tank._api_key:
        raise TaxReportError('not_configured')
    raw = json.dumps(body, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    headers = tax_keys.signed_headers(key, tenant, key_id, raw)
    headers.update({'x-tank-key': tank._api_key, 'content-type': 'application/json'})
    try:
        async with asyncio.timeout(10):
            response = await tank._http.post(tank._base + ROUTE, headers=headers, content=raw, follow_redirects=False)
            response.raise_for_status()
            answer = response.json()
    except Exception:
        raise TaxReportError('tank_unavailable') from None
    if not isinstance(answer, dict) or answer.get('status') == 'not_configured' or answer.get('configured') is False:
        raise TaxReportError('not_configured')
    if answer.get('accepted') is not True and not isinstance(answer.get('lines'), dict):
        raise TaxReportError('unconfirmed')


async def deliver(cart, tank, tenant, job):
    checkout = await cart.rows.get(tenant, job['checkout_id'])
    if not checkout:
        raise TaxReportError('checkout')
    config = checkout['config']
    store = tax_keys.store_id(config)
    identity = tax_keys.key_row(store)
    if not (await cart.rows.get(tenant, identity) or {}).get('sealed'):
        raise TaxReportError('not_configured')
    if job.get('report') is None:
        platform = await cart.platforms(tenant, config)
        order = await tax_order(platform, job['order_id'])
        job['report'] = build(tenant, job, order, checkout['lines'], await cart.store.products(tenant))
    # Rotation and revocation serialize with the bounded HTTP send. Once a
    # revocation is acknowledged, a retry cannot start using the retired key.
    async with cart.rows.lock(tenant, identity) as locked:
        row = await locked.get(tenant, identity)
        if not row or not row.get('sealed'):
            raise TaxReportError('not_configured')
        key = tax_keys.signing_key(row, tenant, store)
        await send(tank, job['report'], tenant, row['key_id'], key)
        reported = {line['catalogue_id'] for line in job['report']['lines']}
        for line in checkout['lines']:
            if line.get('platform_product') and line['product_id'] in reported:
                row['proof'] = {'product': line['platform_product'], 'site': config.get('site'),
                                'store_hash': config.get('store_hash'), 'platform': config['platform']}
                await locked.put(tenant, identity, row)
                break


async def live_proof(cart, tenant, hostname):
    config = await cart.config(tenant)
    if not hostname or urlsplit(config.get('site') or '').hostname != hostname:
        raise TaxReportError('store_mismatch')
    store = tax_keys.store_id(config)
    row = await cart.rows.get(tenant, tax_keys.key_row(store)) or {}
    receipt = row.get('proof')
    if not row.get('sealed') or not receipt or any(
            receipt.get(field) != config.get(field) for field in ('site', 'store_hash', 'platform')):
        raise TaxReportError('awaiting_paid_order')
    platform = await cart.platforms(tenant, config)
    await platform.stock(receipt['product'])
    active = await cart.rows.get(tenant, tax_keys.key_row(store)) or {}
    if not active.get('sealed') or active['key_id'] != row['key_id']:
        raise TaxReportError('key_changed')
    return {'tenant_id': str(tenant), 'site': platform.site, 'verified': True}


def _delay(attempts):
    return min(BACKOFF[0] * 2 ** min(attempts - 1, 16), BACKOFF[1])


async def drain(cart, tank, tenant, *, now=None):
    """One pass for one tenant: cap, then oldest first, with backoff per report."""
    now = now or datetime.now(timezone.utc)
    jobs = sorted(await cart.rows.prefixed(tenant, PREFIX), key=lambda j: (j['queued_at'], j['id']))
    if len(jobs) > CAP:
        dropped, jobs = jobs[:len(jobs) - CAP], jobs[len(jobs) - CAP:]
        for job in dropped:
            await cart.rows.delete(tenant, job['id'])
        log.warning('Tax report queue at its cap; %d oldest reports dropped', len(dropped))
    result = {'sent': 0, 'waiting': 0}
    attempted = 0
    for job in jobs:
        if datetime.fromisoformat(job['next_at']) > now:
            result['waiting'] += 1
            continue
        if attempted >= BATCH:
            break
        attempted += 1
        original = job.copy()
        try:
            await deliver(cart, tank, tenant, job)
        except Exception as exc:
            code = str(exc) if isinstance(exc, (TaxReportError, CommerceError)) else 'error'
            job.update(attempts=job['attempts'] + 1, last_error=code)
            job['next_at'] = (now + timedelta(seconds=_delay(job['attempts']))).isoformat()
            await cart.rows.swap(tenant, job['id'], original, job)
            result['waiting'] += 1
            continue
        await cart.rows.delete(tenant, job['id'])
        result['sent'] += 1
    return result


async def worker(service, tank):
    from chassis.tenant_db import tenant_scope
    while True:
        try:
            with tenant_scope(None, administrative=True):
                tenants = await service.store.tenant_ids()
            for tenant in tenants:
                with tenant_scope(tenant):
                    try:
                        await drain(service.cart, tank, tenant)
                    except Exception:
                        log.warning('Tax report pass will retry')
        except Exception:
            log.warning('Tax report tenant discovery will retry')
        await asyncio.sleep(INTERVAL)
