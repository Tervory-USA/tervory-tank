"""Store-owned checkout APIs. Only explicitly projected order lines leave Rig.

No card endpoint, payment provider or model is involved. Credentials are supplied
by the existing sealed vault corridor, never by a shopper request.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlsplit
from rigbox.deadline import bounded


class CommerceError(Exception):
    """Machine code only; platform responses and credentials never escape."""


def money(value) -> str:
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0 or number != number.quantize(Decimal('.01')):
            raise ValueError()
        return format(number, '.2f')
    except (ValueError, InvalidOperation, TypeError):
        raise CommerceError('invalid_amount') from None


def origin(value: str) -> str:
    p = urlsplit(value)
    if (p.scheme != 'https' or not p.hostname or p.username or p.password or p.query or p.fragment
            or p.path not in ('', '/') or p.port not in (None, 443)):
        raise CommerceError('invalid_origin')
    return 'https://' + p.hostname.lower()


def signature(platform, raw: bytes, headers, secret: str, *, now=None) -> None:
    """Raw-body verification; BC uses its documented Standard Webhooks scheme."""
    if not secret or len(raw) > 256_000:
        raise CommerceError('signature')
    if platform == 'bigcommerce':
        identity, stamp = headers.get('webhook-id', ''), headers.get('webhook-timestamp', '')
        try:
            if not identity or abs((now if now is not None else time.time()) - int(stamp)) > 300:
                raise ValueError()
        except (ValueError, TypeError):
            raise CommerceError('signature') from None
        message = identity.encode() + b'.' + stamp.encode() + b'.' + raw
        expected = base64.b64encode(hmac.digest(secret.encode(), message, 'sha256')).decode()
        valid = any(hmac.compare_digest('v1,' + expected, part)
                    for part in headers.get('webhook-signature', '').split())
    else:
        header = {'shopify': 'x-shopify-hmac-sha256', 'woocommerce': 'x-wc-webhook-signature'}.get(platform)
        if not header:
            raise CommerceError('platform')
        expected = base64.b64encode(hmac.digest(secret.encode(), raw, 'sha256')).decode()
        valid = hmac.compare_digest(expected, headers.get(header, ''))
    if not valid:
        raise CommerceError('signature')


class Platform:
    def __init__(self, http, config: dict, credential: dict):
        self.http, self.config, self.credential = http, config, credential
        self.kind = config['platform']
        self.site = origin(config['site'])
        if self.kind == 'shopify' and not re.fullmatch(r'https://[a-z0-9-]+\.myshopify\.com', self.site):
            raise CommerceError('invalid_origin')
        if self.kind == 'bigcommerce':
            store_hash = config.get('store_hash', '')
            if not re.fullmatch('[a-z0-9]+', store_hash):
                raise CommerceError('invalid_store')
            self.base = 'https://api.bigcommerce.com/stores/' + store_hash
        else:
            self.base = self.site + ('/wp-json/wc/v3' if self.kind == 'woocommerce' else '/admin/api/2026-10')
        if self.kind not in ('shopify', 'woocommerce', 'bigcommerce'):
            raise CommerceError('platform')

    def __repr__(self):
        return f'Platform({self.kind})'

    @bounded(25, lambda: CommerceError('platform_request'))
    async def request(self, method, path, **kwargs):
        headers = {'Accept': 'application/json'}
        if self.kind == 'woocommerce':
            auth = (self.credential['consumer_key'], self.credential['consumer_secret'])
            kwargs['auth'] = auth
        else:
            headers['X-Shopify-Access-Token' if self.kind == 'shopify' else 'X-Auth-Token'] = self.credential['access_token']
        try:
            response = await self.http.request(method, self.base + path, headers=headers,
                                               follow_redirects=False, timeout=25, **kwargs)
            if response.status_code not in (200, 201, 202, 204):
                raise CommerceError('platform_request')
            return response.json() if response.content else {}
        except Exception:
            raise CommerceError('platform_request') from None

    async def graphql(self, query, variables):
        data = await self.request('POST', '/graphql.json', json={'query': query, 'variables': variables})
        if data.get('errors') or not isinstance(data.get('data'), dict):
            raise CommerceError('platform_request')
        return data['data']

    async def connect(self):
        """Woo's hidden carrier is found by SKU; a reconnect never recreates it."""
        if self.kind == 'shopify':
            await self.graphql('query{shop{id}}', {})
            return
        if self.kind == 'bigcommerce':
            await self.request('GET', '/v2/store')
            return
        found = await self.request('GET', '/products', params={'sku': 'tervory-rig-line'})
        if not found:
            await self.request('POST', '/products', json={
                'name': 'tervory-rig-line', 'sku': 'tervory-rig-line', 'type': 'simple',
                'catalog_visibility': 'hidden', 'status': 'private', 'virtual': False,
                'manage_stock': False, 'tax_status': 'taxable', 'regular_price': '0'})

    async def product_mapping(self, sku):
        """Match the store's exact SKU; never substitute a similarly named item."""
        if self.kind == 'shopify':
            data = await self.graphql('query($q:String!){productVariants(first:20,query:$q){nodes{id sku}}}',
                                      {'q': 'sku:' + json.dumps(sku)})
            found = [p for p in data['productVariants']['nodes'] if p.get('sku') == sku]
            return {'variant_id': found[0]['id']} if len(found) == 1 else None
        if self.kind == 'woocommerce':
            found = [p for p in await self.request('GET', '/products', params={'sku': sku}) if p.get('sku') == sku]
        else:
            # BigCommerce product lookup excludes option SKUs. The global
            # variant endpoint returns both base and option variants.
            data = await self.request('GET', '/v3/catalog/variants', params={'sku': sku})
            found = [p for p in data['data'] if p.get('sku') == sku]
            pages = data.get('meta', {}).get('pagination', {})
            if len(found) != 1 or pages.get('total_pages', 1) > 1:
                return None
            return {'product_id': found[0]['product_id'], 'variant_id': found[0]['id']}
        return {'product_id': found[0]['id']} if len(found) == 1 else None

    async def stock(self, product: dict) -> dict:
        """Read the store's own product, including price and available quantity."""
        if self.kind == 'woocommerce':
            path = '/products/' + str(int(product['product_id']))
            if product.get('variant_id'):
                path += '/variations/' + str(int(product['variant_id']))
            p = await self.request('GET', path)
            return {'price': money(p['price']), 'available': p['stock_status'] == 'instock',
                    'quantity': None if p.get('manage_stock') is False else p.get('stock_quantity')}
        if self.kind == 'shopify':
            data = await self.graphql('query($id:ID!){productVariant(id:$id){price inventoryQuantity availableForSale inventoryItem{tracked}}}',
                                      {'id': product['variant_id']})
            p = data['productVariant']
            if not p:
                raise CommerceError('product')
            return {'price': money(p['price']), 'available': p['availableForSale'] is True,
                    'quantity': None if p.get('inventoryItem', {}).get('tracked') is False else p.get('inventoryQuantity')}
        p = (await self.request('GET', '/v3/catalog/products/' + str(int(product['product_id']))))['data']
        available = p.get('availability') == 'available' and p.get('is_visible') is not False
        tracking = p.get('inventory_tracking')
        # A variant mapping is mandatory for a product with variants.
        if product.get('variant_id'):
            variant = (await self.request('GET', '/v3/catalog/products/' + str(int(product['product_id']))
                                    + '/variants/' + str(int(product['variant_id']))))['data']
            if variant.get('product_id') != int(product['product_id']) or variant.get('id') != int(product['variant_id']):
                raise CommerceError('product_mapping')
            quantity = variant.get('inventory_level') if tracking == 'variant' else p.get('inventory_level') if tracking == 'product' else None
            return {'price': money(variant['calculated_price']),
                    'available': available and variant.get('purchasing_disabled') is False,
                    'quantity': quantity}
        if tracking == 'variant':
            raise CommerceError('product_mapping')
        return {'price': money(p['calculated_price']), 'available': available,
                'quantity': p.get('inventory_level') if tracking == 'product' else None}

    def checkout_url(self, url):
        p = urlsplit(url)
        allowed = {urlsplit(self.site).hostname, *self.config.get('checkout_hosts', [])}
        if p.scheme != 'https' or p.username or p.password or p.hostname not in allowed:
            raise CommerceError('checkout_url')
        return url

    async def create(self, reference: str, lines: list[dict], currency: str) -> dict:
        if self.kind == 'woocommerce':
            items = []
            for line in lines:
                item = {'quantity': line['quantity']}
                if line['kind'] == 'stock':
                    item['product_id'] = int(line['platform_product']['product_id'])
                    if line['platform_product'].get('variant_id'):
                        item['variation_id'] = int(line['platform_product']['variant_id'])
                else:
                    item.update(sku='tervory-rig-line', name=line['title'])
                amount = money(Decimal(line['price']) * line['quantity'])
                item.update(subtotal=amount, total=amount, meta_data=[
                    {'key': '_tervory_line_id', 'value': line['id']},
                    {'key': '_tervory_delivery', 'value': json.dumps(line['delivery'], sort_keys=True)}])
                items.append(item)
            data = await self.request('POST', '/orders', json={'status': 'pending', 'currency': currency,
                'line_items': items, 'meta_data': [{'key': '_tervory_checkout', 'value': reference}]})
            result = {'id': str(data['id']), 'url': self.checkout_url(data['payment_url']),
                      'total': money(data['total']), 'currency': data['currency']}
        elif self.kind == 'shopify':
            items = []
            for line in lines:
                item = {'quantity': line['quantity']}
                if line['kind'] == 'stock':
                    item['variantId'] = line['platform_product']['variant_id']
                else:
                    item.update(title=line['title'], originalUnitPrice=line['price'], requiresShipping=True,
                                customAttributes=[{'key': '_tervory_line_id', 'value': line['id']},
                                                  {'key': '_tervory_delivery', 'value': json.dumps(line['delivery'])}])
                items.append(item)
            data = await self.graphql('mutation($input:DraftOrderInput!){draftOrderCreate(input:$input){draftOrder{id invoiceUrl totalPriceSet{shopMoney{amount currencyCode}}} userErrors{field message}}}',
                {'input': {'lineItems': items, 'presentmentCurrencyCode': currency,
                           'tags': ['tervory:' + reference]}})
            if data['draftOrderCreate']['userErrors']:
                raise CommerceError('platform_request')
            p = data['draftOrderCreate']['draftOrder']
            amount = p['totalPriceSet']['shopMoney']
            result = {'id': p['id'], 'url': self.checkout_url(p['invoiceUrl']),
                      'total': money(amount['amount']), 'currency': amount['currencyCode']}
        else:
            items, custom = [], []
            for line in lines:
                if line['kind'] == 'stock':
                    items.append({**line['platform_product'], 'quantity': line['quantity']})
                else:
                    custom.append({'sku': line['id'], 'name': line['title'], 'quantity': line['quantity'],
                                   'list_price': float(line['price'])})
            p = (await self.request('POST', '/v3/carts', json={'line_items': items, 'custom_items': custom,
                                        'currency': {'code': currency}}))['data']
            redirect = (await self.request('POST', '/v3/carts/' + p['id'] + '/redirect_urls', json={}))['data']
            result = {'id': p['id'], 'url': self.checkout_url(redirect['checkout_url']),
                      'total': money(p['cart_amount']), 'currency': p['currency']['code']}
        if result['currency'] != currency:
            raise CommerceError('currency')
        result['merchandise'] = money(sum(Decimal(line['price']) * line['quantity'] for line in lines))
        return result

    async def ordinary_lines(self, row, payment, restricted):
        """Every paid line must still identify an ordinary line from this checkout."""
        if self.kind == 'woocommerce':
            items = (payment or {}).get('items')
            if items is None:
                doc = await self.request('GET', '/orders/' + quote(str(row['paid_order_id']), safe=''))
                items = self.woo_identities(doc['line_items'])
        else:
            detail = await tax_order(self, row['paid_order_id'])
            if not detail['complete_lines']:
                return False
            items = detail['lines']
        return self.same_lines(items, row['lines'], restricted)

    def same_lines(self, items, checkout_lines, restricted=()):
        from rigbox.tax_reports import matches_product
        remaining = list(checkout_lines)
        for item in items:
            if item.get('sku') in restricted:
                return False
            custom = (item.get('sku') == 'tervory-rig-line' if self.kind == 'woocommerce'
                      else not any(item['store_product'].values()))
            match = next((line for line in remaining if matches_product(item['store_product'], line)
                          or (custom and line['kind'] != 'stock' and item.get('rig_line') == line['id'])), None)
            if match is None or item['quantity'] != match['quantity']:
                return False
            remaining.remove(match)
        return not remaining

    @staticmethod
    def woo_identities(items):
        return [{'sku': item.get('sku'), 'quantity': item.get('quantity'),
                 'store_product': {'product_id': item.get('product_id'), 'variant_id': item.get('variation_id') or None},
                 'rig_line': next((m.get('value') for m in item.get('meta_data', [])
                                   if m.get('key') == '_tervory_line_id'), None)} for item in items]

    async def read(self, remote: dict, event: dict | None = None) -> dict:
        """Return a minimal verified order projection, never the raw customer data."""
        if self.kind == 'woocommerce':
            p = await self.request('GET', '/orders/' + quote(remote['id'], safe=''))
            merchandise = sum(Decimal(item['total']) for item in p['line_items'])
            fees = sum(Decimal(item['total']) for item in p.get('fee_lines', []))
            calculated = merchandise + fees + Decimal(p.get('shipping_total', '0')) + Decimal(p.get('total_tax', '0'))
            return {'paid': bool(p.get('date_paid')) and str(p['status']).upper() in {'PROCESSING', 'COMPLETED'},
                    'items': self.woo_identities(p['line_items']) if p.get('date_paid') else [],
                    'merchandise': money(merchandise), 'totals_valid': money(calculated) == money(p['total']),
                    'total': money(p['total']), 'currency': p['currency'], 'order_id': str(p['id'])}
        if self.kind == 'shopify':
            fields = 'id tags displayFinancialStatus subtotalPriceSet{shopMoney{amount currencyCode}} totalPriceSet{shopMoney{amount currencyCode}} totalTaxSet{shopMoney{amount}} totalShippingPriceSet{shopMoney{amount}}'
            if event and event.get('admin_graphql_api_id'):
                order = (await self.graphql('query($id:ID!){order(id:$id){' + fields + '}}',
                                             {'id': event['admin_graphql_api_id']}))['order']
                if order and 'tervory:' + remote['reference'] not in order.get('tags', []):
                    return {'paid': False}
            else:
                p = (await self.graphql('query($id:ID!){draftOrder(id:$id){order{' + fields + '}}}',
                                        {'id': remote['id']}))['draftOrder']
                order = p.get('order') if p else None
            if not order:
                return {'paid': False}
            amount = order['totalPriceSet']['shopMoney']
            subtotal = Decimal(order['subtotalPriceSet']['shopMoney']['amount'])
            calculated = subtotal + Decimal(order['totalTaxSet']['shopMoney']['amount']) + Decimal(order['totalShippingPriceSet']['shopMoney']['amount'])
            return {'paid': order['displayFinancialStatus'] == 'PAID', 'total': money(amount['amount']),
                    'merchandise': money(subtotal), 'totals_valid': money(calculated) == money(amount['amount']),
                    'currency': amount['currencyCode'], 'order_id': order['id']}
        # The signed callback supplies an order id, but cart_id from read-back is
        # the authority that binds that order to this checkout and tenant.
        if event is None:
            orders = await self.request('GET', '/v2/orders', params={'cart_id': remote['id']})
            if not orders:
                return {'paid': False}
            p = orders[0]
        else:
            p = await self.request('GET', '/v2/orders/' + str(int(event['data']['id'])))
        if p.get('cart_id') != remote['id']:
            return {'paid': False}
        subtotal = Decimal(p['subtotal_ex_tax'])
        calculated = subtotal + Decimal(p['subtotal_tax']) + sum(Decimal(p.get(k, '0')) for k in
            ('shipping_cost_inc_tax', 'handling_cost_inc_tax', 'wrapping_cost_inc_tax'))
        return {'paid': str(p.get('payment_status', '')).upper() == 'CAPTURED', 'total': money(p['total_inc_tax']),
                'merchandise': money(subtotal), 'totals_valid': money(calculated) == money(p['total_inc_tax']),
                'currency': p['currency_code'], 'order_id': str(p['id'])}

    async def cancel(self, remote: dict):
        if self.kind == 'woocommerce':
            await self.request('PUT', '/orders/' + quote(remote['id'], safe=''), json={'status': 'cancelled'})
        elif self.kind == 'shopify':
            result = await self.graphql('mutation($input:DraftOrderDeleteInput!){draftOrderDelete(input:$input){deletedId userErrors{field message}}}',
                                        {'input': {'id': remote['id']}})
            if result['draftOrderDelete']['userErrors']:
                raise CommerceError('cancel_unknown')
        else:
            await self.request('DELETE', '/v3/carts/' + quote(remote['id'], safe=''))

    # Pay by bank transfer: the order is created unpaid in the store's own platform and
    # marked paid there only after Tank's signed paid event. Official API fields:
    # WooCommerce REST v3 orders (status "on-hold", set_paid), Shopify Admin GraphQL
    # draftOrderCreate paymentTerms + draftOrderComplete, orderMarkAsPaid and orderCancel
    # (restock), BigCommerce v2 orders status_id 7 "Awaiting Payment", 11 "Awaiting
    # Fulfillment" and 5 "Cancelled".
    async def create_unpaid(self, reference: str, lines: list[dict], currency: str, buyer: dict) -> dict:
        if self.kind == 'woocommerce':
            items = []
            for line in lines:
                item = {'quantity': line['quantity']}
                if line['kind'] == 'stock':
                    item['product_id'] = int(line['platform_product']['product_id'])
                    if line['platform_product'].get('variant_id'):
                        item['variation_id'] = int(line['platform_product']['variant_id'])
                else:
                    item.update(sku='tervory-rig-line', name=line['title'])
                amount = money(Decimal(line['price']) * line['quantity'])
                item.update(subtotal=amount, total=amount, meta_data=[
                    {'key': '_tervory_line_id', 'value': line['id']},
                    {'key': '_tervory_delivery', 'value': json.dumps(line['delivery'], sort_keys=True)}])
                items.append(item)
            p = await self.request('POST', '/orders', json={
                'status': 'on-hold', 'set_paid': False, 'currency': currency, 'line_items': items,
                'billing': {'email': buyer['email']}, 'meta_data': [{'key': '_tervory_checkout', 'value': reference}]})
            fees = sum(Decimal(item['total']) for item in p.get('fee_lines', []))
            totals = {'subtotal': money(sum(Decimal(item['total']) for item in p['line_items'])),
                      'shipping': money(p.get('shipping_total') or '0'), 'tax': money(p.get('total_tax') or '0'),
                      'discount': money(p.get('discount_total') or '0'), 'total': money(p['total'])}
            if fees:
                raise CommerceError('order_mismatch')
            result = {'id': str(p['id']), 'order_id': str(p['id']), 'order_number': str(p.get('number') or p['id']),
                      'currency': p['currency'], 'totals': totals}
        elif self.kind == 'shopify':
            items = []
            for line in lines:
                item = {'quantity': line['quantity']}
                if line['kind'] == 'stock':
                    item['variantId'] = line['platform_product']['variant_id']
                else:
                    item.update(title=line['title'], originalUnitPrice=line['price'], requiresShipping=True,
                                customAttributes=[{'key': '_tervory_line_id', 'value': line['id']},
                                                  {'key': '_tervory_delivery', 'value': json.dumps(line['delivery'])}])
                items.append(item)
            # Payment terms "due on receipt" leave the completed order payment pending
            # (draftOrderComplete's paymentPending argument is deprecated).
            templates = (await self.graphql('query{paymentTermsTemplates{id paymentTermsType}}', {}))['paymentTermsTemplates']
            receipt = [t['id'] for t in templates if t.get('paymentTermsType') == 'RECEIPT']
            if len(receipt) != 1:
                raise CommerceError('platform_request')
            created = await self.graphql('mutation($input:DraftOrderInput!){draftOrderCreate(input:$input){draftOrder{id} userErrors{field message}}}',
                {'input': {'lineItems': items, 'presentmentCurrencyCode': currency, 'email': buyer['email'],
                           'tags': ['tervory:' + reference], 'paymentTerms': {'paymentTermsTemplateId': receipt[0]}}})
            if created['draftOrderCreate']['userErrors']:
                raise CommerceError('platform_request')
            draft = created['draftOrderCreate']['draftOrder']['id']
            done = await self.graphql('mutation($id:ID!){draftOrderComplete(id:$id){draftOrder{order{id name displayFinancialStatus '
                'subtotalPriceSet{shopMoney{amount currencyCode}} totalShippingPriceSet{shopMoney{amount}} '
                'totalTaxSet{shopMoney{amount}} totalDiscountsSet{shopMoney{amount}} totalPriceSet{shopMoney{amount currencyCode}}}} '
                'userErrors{field message}}}', {'id': draft})
            order = (done['draftOrderComplete'].get('draftOrder') or {}).get('order')
            if done['draftOrderComplete']['userErrors'] or not order or order['displayFinancialStatus'] == 'PAID':
                raise CommerceError('platform_request')
            totals = {'subtotal': money(order['subtotalPriceSet']['shopMoney']['amount']),
                      'shipping': money(order['totalShippingPriceSet']['shopMoney']['amount']),
                      'tax': money(order['totalTaxSet']['shopMoney']['amount']),
                      'discount': money(order['totalDiscountsSet']['shopMoney']['amount']),
                      'total': money(order['totalPriceSet']['shopMoney']['amount'])}
            result = {'id': draft, 'order_id': order['id'], 'order_number': order['name'],
                      'currency': order['totalPriceSet']['shopMoney']['currencyCode'], 'totals': totals}
        else:
            products = []
            for line in lines:
                if line['kind'] == 'stock':
                    products.append({'product_id': int(line['platform_product']['product_id']), 'quantity': line['quantity']})
                else:
                    products.append({'name': line['title'], 'quantity': line['quantity'], 'sku': line['id'],
                                     'price_inc_tax': float(line['price']), 'price_ex_tax': float(line['price'])})
            p = await self.request('POST', '/v2/orders', json={
                'status_id': 7, 'customer_id': 0, 'billing_address': buyer['billing_address'], 'products': products,
                'default_currency_code': currency, 'staff_notes': 'tervory:' + reference})
            totals = {'subtotal': money(p['subtotal_ex_tax']), 'shipping': money(p.get('shipping_cost_ex_tax') or '0'),
                      'tax': money(p.get('total_tax') or '0'), 'discount': money(p.get('discount_amount') or '0'),
                      'total': money(p['total_inc_tax'])}
            result = {'id': str(p['id']), 'order_id': str(p['id']), 'order_number': str(p['id']),
                      'currency': p.get('currency_code') or currency, 'totals': totals}
        if result['currency'] != currency:
            raise CommerceError('currency')
        t = {key: Decimal(value) for key, value in result['totals'].items()}
        if t['subtotal'] + t['shipping'] + t['tax'] - t['discount'] != t['total'] or t['total'] <= 0:
            raise CommerceError('order_mismatch')
        merchandise = money(sum(Decimal(line['price']) * line['quantity'] for line in lines))
        if result['totals']['subtotal'] != merchandise:
            raise CommerceError('order_mismatch')
        result.update(merchandise=merchandise, total=result['totals']['total'], url=None)
        return result

    async def is_paid(self, remote: dict) -> bool:
        if self.kind == 'woocommerce':
            p = await self.request('GET', '/orders/' + quote(remote['order_id'], safe=''))
            return bool(p.get('date_paid'))
        if self.kind == 'shopify':
            order = (await self.graphql('query($id:ID!){order(id:$id){displayFinancialStatus}}',
                                        {'id': remote['order_id']}))['order']
            return bool(order) and order['displayFinancialStatus'] == 'PAID'
        p = await self.request('GET', '/v2/orders/' + str(int(remote['order_id'])))
        return p.get('status_id') not in (None, 0, 5, 6, 7)

    async def mark_paid(self, remote: dict) -> None:
        """Only after Tank's signed paid event. Safe to repeat: an order already paid is left alone."""
        if await self.is_paid(remote):
            return
        if self.kind == 'woocommerce':
            await self.request('PUT', '/orders/' + quote(remote['order_id'], safe=''),
                               json={'status': 'processing', 'set_paid': True})
        elif self.kind == 'shopify':
            result = await self.graphql('mutation($input:OrderMarkAsPaidInput!){orderMarkAsPaid(input:$input){order{id} userErrors{field message}}}',
                                        {'input': {'id': remote['order_id']}})
            if result['orderMarkAsPaid']['userErrors']:
                raise CommerceError('platform_request')
        else:
            await self.request('PUT', '/v2/orders/' + str(int(remote['order_id'])), json={'status_id': 11})

    async def cancel_order(self, remote: dict) -> None:
        """Expired unpaid: cancel in the store's platform and return its stock."""
        if self.kind == 'woocommerce':
            # WooCommerce restores reduced stock when an order moves to cancelled.
            await self.request('PUT', '/orders/' + quote(remote['order_id'], safe=''), json={'status': 'cancelled'})
        elif self.kind == 'shopify':
            result = await self.graphql('mutation($id:ID!){orderCancel(orderId:$id,reason:DECLINED,restock:true,notifyCustomer:false,'
                                        'refundMethod:{originalPaymentMethodsRefund:false}){job{id} orderCancelUserErrors{field message code}}}',
                                        {'id': remote['order_id']})
            if result['orderCancel']['orderCancelUserErrors']:
                raise CommerceError('cancel_unknown')
        else:
            await self.request('PUT', '/v2/orders/' + str(int(remote['order_id'])), json={'status_id': 5})

    def verify(self, raw, headers, *, now=None):
        signature(self.kind, raw, headers, self.credential.get('webhook_secret', ''), now=now)
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (ValueError, UnicodeError):
            raise CommerceError('signature') from None


def event_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# Paid-order tax projection. Only jurisdiction fields leave the store data: no
# buyer name, email, phone or street line is read into the result. Platforms
# round tax per line, so a reconciliation allows one cent per taxed component.
CENT = Decimal('0.01')


def amount(value) -> str:
    """Signed decimal string; refunds and discounts may be negative later."""
    try:
        number = Decimal(str(value if value not in (None, '') else '0'))
        if not number.is_finite():
            raise ValueError()
        return format(number.quantize(CENT), '.2f')
    except (ValueError, InvalidOperation, TypeError):
        raise CommerceError('invalid_amount') from None


def rate(value, *, percent):
    if value in (None, ''):
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0:
            raise ValueError()
    except (ValueError, InvalidOperation, TypeError):
        raise CommerceError('invalid_rate') from None
    number = number / 100 if percent else number
    return format(number.normalize(), 'f') if number else '0'


def utc(value) -> str | None:
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime
    if not value:
        return None
    text = str(value)
    try:
        moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)  # BigCommerce v2 uses RFC 2822 dates.
        except (TypeError, ValueError):
            raise CommerceError('invalid_time') from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)  # Woo *_gmt fields carry no offset.
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def place(country, state, city, postal):
    """Jurisdiction only. Street lines, names and contact fields are never read."""
    def text(value):
        value = str(value or '').strip()
        return value[:100] or None
    code = text(country)
    code = code.upper() if code and re.fullmatch('[A-Za-z]{2}', code) else None
    return {'country': code, 'state': text(state), 'county': None, 'city': text(city), 'postal_code': text(postal)}


def woocommerce_tax(p: dict) -> dict:
    """WooCommerce REST v3 GET /orders/{id} (woocommerce.github.io/woocommerce-rest-api-docs/#order-properties).

    line_items[].total is after discounts and before tax; line_items[].total_tax and
    taxes[] ({id: rate id, total}) are per line; tax_lines[] carries label and
    rate_percent per rate id; shipping_lines[] and fee_lines[] carry total and
    total_tax; date_paid_gmt is the payment time in UTC; shipping (else billing)
    gives country, state, city and postcode.
    """
    rates = {t.get('rate_id'): t for t in p.get('tax_lines') or []}

    def taxes(values):
        return [{'name': str(rates.get(t.get('id'), {}).get('label') or rates.get(t.get('id'), {}).get('rate_code') or 'tax'),
                 'rate': rate(rates.get(t.get('id'), {}).get('rate_percent'), percent=True), 'amount': amount(t['total'])}
                for t in values or [] if t.get('total') not in (None, '')]

    lines = []
    for item in p.get('line_items') or []:
        meta = {m.get('key'): m.get('value') for m in item.get('meta_data') or [] if isinstance(m, dict)}
        lines.append({'line_id': str(item['id']), 'sku': item.get('sku') or None, 'title': item.get('name'),
                      'rig_line': meta.get('_tervory_line_id'),
                      'store_product': {'product_id': item.get('product_id'), 'variant_id': item.get('variation_id') or None},
                      'quantity': item['quantity'], 'net_amount': amount(item.get('total')),
                      'tax_charged': amount(item.get('total_tax')), 'tax_lines': taxes(item.get('taxes'))})
    shipping = p.get('shipping_lines') or []
    address = p.get('shipping') if (p.get('shipping') or {}).get('country') else p.get('billing') or {}
    return {'verified_ship_to': bool((p.get('shipping') or {}).get('country')), 'complete_lines': True,
            'paid_at': utc(p.get('date_paid_gmt') or p.get('date_paid')), 'currency': p.get('currency'),
            'ship_to': place(address.get('country'), address.get('state'), address.get('city'), address.get('postcode')),
            'lines': lines,
            'shipping': {'net_amount': amount(sum(Decimal(amount(s.get('total'))) for s in shipping) if shipping else p.get('shipping_total')),
                         'tax_charged': amount(sum(Decimal(amount(s.get('total_tax'))) for s in shipping) if shipping else p.get('shipping_tax'))},
            'fees': [{'name': str(f.get('name') or 'fee')[:100], 'net_amount': amount(f.get('total')),
                      'tax_charged': amount(f.get('total_tax'))} for f in p.get('fee_lines') or []],
            'tax_total': amount(p.get('total_tax')), 'order_total': amount(p.get('total'))}


SHOPIFY_TAX = ('query($id:ID!){order(id:$id){id processedAt currencyCode taxesIncluded '
               'shippingAddress{countryCodeV2 provinceCode city zip} billingAddress{countryCodeV2 provinceCode city zip} '
               'totalPriceSet{shopMoney{amount currencyCode}} totalTaxSet{shopMoney{amount}} '
               'originalTotalDutiesSet{shopMoney{amount}} transactions(first:50){kind status processedAt} '
               'lineItems(first:250){pageInfo{hasNextPage} nodes{id sku title quantity customAttributes{key value} variant{id product{id}} originalTotalSet{shopMoney{amount}} '
               'discountAllocations{allocatedAmountSet{shopMoney{amount}}} taxLines{title rate priceSet{shopMoney{amount}}}}} '
               'shippingLines(first:50){nodes{discountedPriceSet{shopMoney{amount}} taxLines{title rate priceSet{shopMoney{amount}}}}} '
               'additionalFees{name price{shopMoney{amount}} taxLines{title rate priceSet{shopMoney{amount}}}}}}')


def shopify_tax(order: dict) -> dict:
    """Shopify Admin GraphQL Order (shopify.dev/docs/api/admin-graphql/latest/objects/Order).

    LineItem.originalTotalSet less discountAllocations[].allocatedAmountSet is the
    line's net; taxLines[] ({title, rate as a fraction, priceSet}) are per line;
    shippingLines and additionalFees carry their own taxLines; taxesIncluded means
    those amounts include tax; a SUCCESS SALE or CAPTURE transaction gives the
    payment time; shippingAddress (else billingAddress) gives countryCodeV2,
    provinceCode, city and zip only.
    """
    def shop(value):
        return Decimal(amount(((value or {}).get('shopMoney') or {}).get('amount')))

    included = order.get('taxesIncluded') is True

    def taxes(values):
        return [{'name': str(t.get('title') or 'tax'), 'rate': rate(t.get('rate'), percent=False),
                 'amount': amount(shop(t.get('priceSet')))} for t in values or []]

    def part(gross, tax_lines):
        tax = sum((Decimal(t['amount']) for t in tax_lines), Decimal(0))
        return amount(gross - tax if included else gross), amount(tax)

    lines = []
    for item in ((order.get('lineItems') or {}).get('nodes') or []):
        tax_lines = taxes(item.get('taxLines'))
        gross = shop(item.get('originalTotalSet')) - sum((shop(d.get('allocatedAmountSet'))
                                                         for d in item.get('discountAllocations') or []), Decimal(0))
        net, tax = part(gross, tax_lines)
        lines.append({'line_id': str(item['id']), 'sku': item.get('sku') or None, 'title': item.get('title'),
                      'rig_line': next((m.get('value') for m in item.get('customAttributes', [])
                                        if m.get('key') == '_tervory_line_id'), None),
                      'store_product': {'variant_id': (item.get('variant') or {}).get('id'),
                                        'product_id': ((item.get('variant') or {}).get('product') or {}).get('id')},
                      'quantity': item['quantity'], 'net_amount': net, 'tax_charged': tax, 'tax_lines': tax_lines})
    shipping_net, shipping_tax = Decimal(0), Decimal(0)
    for line in ((order.get('shippingLines') or {}).get('nodes') or []):
        net, tax = part(shop(line.get('discountedPriceSet')), taxes(line.get('taxLines')))
        shipping_net, shipping_tax = shipping_net + Decimal(net), shipping_tax + Decimal(tax)
    fees = []
    for fee in order.get('additionalFees') or []:
        net, tax = part(shop(fee.get('price')), taxes(fee.get('taxLines')))
        fees.append({'name': str(fee.get('name') or 'fee')[:100], 'net_amount': net, 'tax_charged': tax})
    if order.get('originalTotalDutiesSet'):
        fees.append({'name': 'duties', 'net_amount': amount(shop(order['originalTotalDutiesSet'])), 'tax_charged': '0.00'})
    paid = [t.get('processedAt') for t in order.get('transactions') or []
            if t.get('status') == 'SUCCESS' and t.get('kind') in ('SALE', 'CAPTURE') and t.get('processedAt')]
    address = order.get('shippingAddress') or order.get('billingAddress') or {}
    total = order['totalPriceSet']['shopMoney']
    return {'verified_ship_to': bool(order.get('shippingAddress')),
            'complete_lines': not order['lineItems'].get('pageInfo', {}).get('hasNextPage', False),
            'paid_at': utc(max(paid, key=utc) if paid else order.get('processedAt')),
            'currency': total.get('currencyCode') or order.get('currencyCode'),
            'ship_to': place(address.get('countryCodeV2'), address.get('provinceCode'), address.get('city'), address.get('zip')),
            'lines': lines, 'shipping': {'net_amount': amount(shipping_net), 'tax_charged': amount(shipping_tax)},
            'fees': fees, 'tax_total': amount(shop(order.get('totalTaxSet'))), 'order_total': amount(total.get('amount'))}


def bigcommerce_tax(p: dict, products: list, addresses: list, taxes: list, transactions: list) -> dict:
    """BigCommerce Orders v2 and v3 (developer.bigcommerce.com/docs/rest-management/orders).

    GET /v2/orders/{id}: shipping_cost_ex_tax/_tax, handling_cost_*, wrapping_cost_*,
    fees[] (cost_ex_tax, cost_inc_tax), total_tax, total_inc_tax, currency_code and
    billing_address; GET /v2/orders/{id}/products: total_ex_tax, total_tax and
    applied_discounts[].amount per line; GET /v2/orders/{id}/taxes?details=true:
    name, rate (percent), line_amount, order_product_id and line_item_type;
    GET /v2/orders/{id}/shipping_addresses: country_iso2, state, city and zip;
    GET /v3/orders/{id}/transactions: a purchase or capture with status ok gives
    the payment time, else date_created.
    """
    by_line = {}
    for t in taxes or []:
        if t.get('line_item_type', 'item') == 'item':
            by_line.setdefault(t.get('order_product_id'), []).append(
                {'name': str(t.get('name') or 'tax'), 'rate': rate(t.get('rate'), percent=True),
                 'amount': amount(t.get('line_amount'))})
    lines = []
    for item in products or []:
        discount = sum((Decimal(amount(d.get('amount'))) for d in item.get('applied_discounts') or []), Decimal(0))
        lines.append({'line_id': str(item['id']), 'sku': item.get('sku') or None, 'title': item.get('name'),
                      'rig_line': item.get('sku') if not item.get('product_id') else None,
                      'store_product': {'product_id': item.get('product_id'), 'variant_id': item.get('variant_id') or None},
                      'quantity': item['quantity'], 'net_amount': amount(Decimal(amount(item.get('total_ex_tax'))) - discount),
                      'tax_charged': amount(item.get('total_tax')), 'tax_lines': by_line.get(item['id'], [])})
    fees = [{'name': name, 'net_amount': amount(p.get(key + '_ex_tax')), 'tax_charged': amount(p.get(key + '_tax'))}
            for key, name in (('handling_cost', 'handling'), ('wrapping_cost', 'gift wrapping'))
            if Decimal(amount(p.get(key + '_ex_tax'))) or Decimal(amount(p.get(key + '_tax')))]
    for fee in p.get('fees') or []:
        net = Decimal(amount(fee.get('cost_ex_tax')))
        fees.append({'name': str(fee.get('display_name_customer') or fee.get('display_name_merchant') or 'fee')[:100],
                     'net_amount': amount(net), 'tax_charged': amount(Decimal(amount(fee.get('cost_inc_tax'))) - net)})
    paid = [t.get('date_created') for t in transactions or []
            if t.get('event') in ('purchase', 'capture') and t.get('status') == 'ok' and t.get('date_created')]
    address = (addresses or [None])[0] or p.get('billing_address') or {}
    return {'verified_ship_to': bool(addresses and len(addresses) == 1 and addresses[0]),
            'complete_lines': True,
            'paid_at': utc(max(paid, key=utc) if paid else p.get('date_created')), 'currency': p.get('currency_code'),
            'ship_to': place(address.get('country_iso2'), address.get('state'), address.get('city'), address.get('zip')),
            'lines': lines, 'shipping': {'net_amount': amount(p.get('shipping_cost_ex_tax')),
                                         'tax_charged': amount(p.get('shipping_cost_tax'))},
            'fees': fees, 'tax_total': amount(p.get('total_tax')), 'order_total': amount(p.get('total_inc_tax'))}


async def tax_order(platform: Platform, order_id: str) -> dict:
    """Read the paid order back from the store's own API, read-only."""
    if platform.kind == 'woocommerce':
        return woocommerce_tax(await platform.request('GET', '/orders/' + quote(str(order_id), safe='')))
    if platform.kind == 'shopify':
        order = (await platform.graphql(SHOPIFY_TAX, {'id': order_id})).get('order')
        if not order:
            raise CommerceError('order')
        return shopify_tax(order)
    path = '/v2/orders/' + str(int(order_id))

    async def listing(suffix, **params):
        data = await platform.request('GET', path + suffix, params=params or None)
        return data if isinstance(data, list) else []  # v2 answers 204 for an empty list.
    p = await platform.request('GET', path)
    transactions = (await platform.request('GET', '/v3/orders/' + str(int(order_id)) + '/transactions')).get('data') or []
    products = await listing('/products', limit=250)
    page = 1
    while len(products) == page * 250:
        page += 1
        products.extend(await listing('/products', limit=250, page=page))
    return bigcommerce_tax(p, products, await listing('/shipping_addresses'),
                           await listing('/taxes', details='true'), transactions)
