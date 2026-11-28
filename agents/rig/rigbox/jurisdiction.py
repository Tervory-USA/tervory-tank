"""Durable decisions for paid orders. Zin.Zan owns the rules and condition receipts."""
from datetime import timedelta
from urllib.parse import urlsplit

from rigbox import tax_reports
from rigbox.commerce import CommerceError, tax_order
from rigbox.locate import stamp
from rigbox.reserve import SmtpMailer

HELD = 'held_jurisdiction_check'


def restricted(line):
    return bool(line.get('regulated_class') or line.get('min_age'))


def check_preview(lines, preview):
    expected = sorted(({'line_id': line['id'], 'sku': line['product_id'], 'quantity': line['quantity'],
                        'regulated_class': line.get('regulated_class')} for line in lines),
                      key=lambda item: item['line_id'])
    if (not isinstance(preview, dict) or expected != preview.get('lines')
            or any(line.get('requires_ffl') for line in lines)):
        raise CommerceError('recheck_changed')


def hold(row, now):
    row['state'] = HELD
    row['jurisdiction_checked'] = True
    row['jurisdiction'] = {'status': 'pending', 'held_at': now.isoformat()}


async def apply_result(cart, tenant, checkout, order_id, result, *, expected=None):
    async with cart.rows.lock(tenant, checkout) as rows:
        row = await rows.get(tenant, checkout)
        if not row or not row.get('paid_order_id') or str(row['paid_order_id']) != order_id:
            raise CommerceError('order_mismatch')
        review = row.get('jurisdiction')
        if not review:
            raise CommerceError('order_mismatch')
        if row['state'] != HELD or review['status'] == 'blocked' or (expected and expected != review):
            return row
        status = result.get('status')
        if status not in ('passed', 'blocked', 'pending', 'awaiting_store'):
            raise CommerceError('invalid')
        if status in ('passed', 'awaiting_store'):
            if not isinstance(result.get('review'), str) or not result['review']:
                raise CommerceError('invalid')
            if review['status'] == 'awaiting_store' and review['review'] != result['review']:
                raise CommerceError('condition_changed')
        elif not isinstance(result.get('reason'), str) or not result['reason']:
            raise CommerceError('invalid')
        if status == 'pending' and review['status'] == 'awaiting_store':
            return row
        decision = {k: result[k] for k in ('status', 'review', 'reason', 'conditions', 'items') if k in result}
        if all(review.get(k) == value for k, value in decision.items()):
            return row
        for key in ('reason', 'items', 'conditions'):
            review.pop(key, None)
        review.update(decision)
        if status != 'pending':
            review.pop('store_alert', None)
        if status == 'passed':
            row['state'] = 'paid_pending'
        if status == 'blocked':
            review['store_alert'] = 'cancel_or_refund'
        await rows.put(tenant, checkout, row)
    return await cart._fulfil(tenant, row)


async def send_alert(cart, tenant, row, action):
    retailer = await cart.store.retailer(tenant) or {}
    reference = row['id']
    message_id = f'rig-{reference}-{action}'
    if retailer.get('email'):
        mailer = SmtpMailer.from_env()
        if mailer:
            text = ('Cancel or refund this order in your store platform.' if action == 'cancel_or_refund'
                    else 'The jurisdiction check has not returned a result within the time set by your store.')
            await mailer.send({'to': retailer['email'], 'subject': f'Order {row["paid_order_id"]} held: jurisdiction check',
                               'text': f'{text}\n{row["jurisdiction"].get("reason", "")}',
                               'message_id': f'<{message_id}@rig.tervory.com>'})
            return
    if retailer.get('webhook') and cart.alert_http:
        from rigbox.quotes.senders import https_url
        response = await cart.alert_http.request('POST', https_url(retailer['webhook']),
            json={'event': 'jurisdiction_hold', 'order_id': row['paid_order_id'], 'checkout_id': reference,
                  'action': action, 'reason': row['jurisdiction'].get('reason')},
            headers={'Idempotency-Key': message_id}, timeout=20, follow_redirects=False)
        response.raise_for_status()
        return
    raise CommerceError('not_configured')


async def advance(cart, tenant, candidate):
    """Claim work before external I/O. Concurrent sweeps and callbacks share the checkout lock."""
    now = cart.clock()
    checkout = candidate['id']
    config = await cart.store.commerce_config(tenant)
    async with cart.rows.lock(tenant, checkout) as rows:
        row = await rows.get(tenant, checkout)
        if row['state'] != HELD:
            return
        review = row['jurisdiction']
        if review['status'] == 'pending':
            timeout = config.get('jurisdiction_timeout_seconds')
            if timeout is not None and (now - stamp(review['held_at'])).total_seconds() >= timeout:
                if review.get('store_alert') != 'jurisdiction_timeout':
                    review['store_alert'] = 'jurisdiction_timeout'
                    await rows.put(tenant, checkout, row)
        alert = review.get('store_alert')
        work_alert = alert and review.get('alert_sent') != alert
        check = cart.paid_review and review['status'] != 'blocked'
        if not (work_alert or check) or (review.get('next_at') and now < stamp(review['next_at'])):
            return
        review['next_at'] = (now + timedelta(seconds=tax_reports.INTERVAL)).isoformat()
        await rows.put(tenant, checkout, row)
    if work_alert:
        try:
            await send_alert(cart, tenant, row, alert)
        except Exception:
            pass  # The durable alert is visible in the store console and retried on the next pass.
        else:
            async with cart.rows.lock(tenant, checkout) as rows:
                current = await rows.get(tenant, checkout)
                if current['state'] == HELD and current['jurisdiction'].get('store_alert') == alert:
                    current['jurisdiction']['alert_sent'] = alert
                    await rows.put(tenant, checkout, current)
            review['alert_sent'] = alert
    if check:
        platform = await cart.platform(tenant, row['config'])
        order_id = str(row['paid_order_id'])
        platform_name = row['config']['platform']
        order = await tax_order(platform, order_id)
        job = {'kind': 'sale', 'platform': platform_name, 'order_id': order_id,
               'idempotency_key': tax_reports.idempotency_key(tenant, platform_name, order_id)}
        report = tax_reports.build(tenant, job, order, row['lines'], await cart.store.products(tenant))
        if not order['complete_lines'] or not platform.same_lines(order['lines'], row['lines']):
            report['reconciliation'] = 'mismatch'
        result = await cart.paid_review(tenant, checkout, report, verified_ship_to=order['verified_ship_to'])
        await apply_result(cart, tenant, checkout, order_id, result, expected=review)


async def live_proof(cart, tenant, site):
    config = await cart.config(tenant)
    if not site or urlsplit(config.get('site') or '').hostname != site:
        raise CommerceError('store_mismatch')
    platform = await cart.platform(tenant, config)
    checked = 0
    for row in await cart.rows.checkouts(tenant):
        if not row.get('paid_order_id') or any(row['config'].get(k) != config.get(k)
                                               for k in ('site', 'store_id', 'store_hash', 'platform')):
            continue
        review = row.get('jurisdiction') or {}
        if not review and not any(map(restricted, row['lines'])):
            continue
        status = review.get('status')
        if not review.get('held_at') or status not in ('passed', 'pending', 'blocked', 'awaiting_store'):
            raise CommerceError('missing_review')
        if status == 'passed':
            if not review.get('review') or row['state'] not in ('paid_pending', 'placing', 'placed', 'needs_person'):
                raise CommerceError('invalid_release')
        elif row['state'] != HELD or any(line.get('fulfilment_state') for line in row['lines']):
            raise CommerceError('invalid_hold')
        if status == 'blocked' and not (review.get('reason') and review.get('store_alert') == 'cancel_or_refund'):
            raise CommerceError('missing_alert')
        paid = await tax_order(platform, str(row['paid_order_id']))
        if not paid.get('paid_at') or not paid.get('lines'):
            raise CommerceError('missing_paid_order')
        checked += 1
    if not checked:
        raise CommerceError('awaiting_paid_order')
    return {'tenant_id': str(tenant), 'site': site, 'checked': checked}
