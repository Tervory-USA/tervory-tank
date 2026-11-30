"""Tenant-owned run evidence. Estimates never stand in for missing prices."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import json
import os
from pathlib import Path
import uuid

import httpx


def decoded(value):
    return json.loads(value) if isinstance(value, str) else value


@lru_cache(maxsize=1)
def encoding():
    import tiktoken
    from tiktoken.load import load_tiktoken_bpe
    vocabulary = Path(__file__).with_name('cl100k_base.tiktoken')
    if not vocabulary.is_file():
        # Outside the image the vocabulary is Tank's own file: the Tank checkout supplied at run
        # time (TANK_SOURCE_DIR), or the enclosing checkout when this folder sits inside Tank.
        tank = os.environ.get('TANK_SOURCE_DIR')
        vocabulary = (Path(tank) if tank else Path(__file__).resolve().parent.parent.parent) / 'tank/cl100k_base.tiktoken'
    ranks = load_tiktoken_bpe(str(vocabulary), expected_hash='223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7')
    return tiktoken.Encoding(name='base-cl100k', mergeable_ranks=ranks, special_tokens={},
        pat_str=r"'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}+| ?[^\s\p{L}\p{N}]++[\r\n]*+|\s*[\r\n]|\s+(?!\S)|\s")


def tokens(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
    return len(encoding().encode_ordinary(text))


def money(value):
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and amount >= 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def receipt(tenant, run, work, quote=None):
    quote = quote or {}
    actual = money(quote.get('cost'))
    raw_price = quote.get('price')
    price = raw_price if isinstance(raw_price, dict) else {}
    rate_in, rate_out = money(price.get('input_usd')), money(price.get('output_usd'))
    before_in, before_out = work['tokens_in'], work['tokens_out']
    baseline = before_in * rate_in + before_out * rate_out if rate_in is not None and rate_out is not None else None
    snapshot = {'model': price.get('model'), 'input_usd': str(rate_in), 'output_usd': str(rate_out)} if rate_in is not None and rate_out is not None else None
    return {'version': 1, 'tenant_id': str(tenant), 'run_id': str(run),
        'cost': str(actual) if actual is not None else None,
        'would_have_cost': str(baseline) if baseline is not None else None,
        'saved': str(baseline - actual) if baseline is not None and actual is not None and work.get('status') == 'done' else None,
        'cost_status': 'recorded' if actual is not None else 'pending',
        'comparison_status': 'estimate' if baseline is not None else 'price_not_set',
        'baseline_model': price.get('model'), 'price': snapshot, 'ledger_ids': quote.get('ledger_ids', []),
        'comparison': 'All input records and observed output profiles at Tank default paid text model prices.',
        'tokenizer': 'cl100k_base', 'before_tokens_in': before_in, 'before_tokens_out': before_out,
        'tokens_in': quote.get('tokens_in'), 'tokens_out': quote.get('tokens_out'),
        'records': work.get('records', 0), 'status': work.get('status'),
        'recorded_at': datetime.now(timezone.utc).isoformat()}


async def pricing(http, tenant, run):
    if http is None or not os.environ.get('TANK_KEY'):
        return {}
    try:
        from network import BoundedHTTP
        response = await BoundedHTTP(http).get(
            os.environ.get('TANK_URL', 'http://tank:8000').rstrip('/') + '/v1/base-product/run-pricing/room',
            params={'tenant_id': str(tenant), 'run_id': str(run)},
            headers={'X-Tank-Key': os.environ['TANK_KEY']}, timeout=15)
        if response.status_code != 200:
            return {}
        value = response.json()
        # Never accept a response belonging to another tenant or run.
        if not isinstance(value, dict):
            return {}
        if value.get('tenant_id') != str(tenant) or value.get('run_id') != str(run):
            return {}
        return value
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return {}


async def record_run(pool, task_id, cfg, http=None):
    tenant, run = uuid.UUID(str(cfg['tenant_id'])), uuid.UUID(str(task_id))
    async with pool.acquire() as conn:
        rows = await conn.fetch('SELECT raw,profile FROM agent_base.records WHERE tenant_id=$1 AND task_id=$2 ORDER BY id', tenant, run)
        state = await conn.fetchval('SELECT status FROM agent_base.tasks WHERE tenant_id=$1 AND id=$2', tenant, run)
    work = {'tokens_in': sum(tokens(decoded(row['raw'])) for row in rows),
            'tokens_out': sum(tokens(decoded(row['profile'])) for row in rows), 'records': len(rows), 'status': state}
    quote = await pricing(http, tenant, run)
    if not quote and cfg.get('training_run') and cfg.get('model_spend') == 0:
        # The training driver explicitly runs only the free pass and rejects
        # any nonzero model spend. Missing comparison prices stay unknown.
        quote = {'cost': '0', 'tokens_in': 0, 'tokens_out': 0}
    old = cfg.get('savings_receipt') or {}
    # A resumed run keeps its original paid-default price snapshot.
    if old.get('price'):
        quote['price'] = old['price']
    result = receipt(tenant, run, work, quote)
    cfg['savings_receipt'] = result
    async with pool.acquire() as conn:
        await conn.execute("UPDATE agent_base.tasks SET input=jsonb_set(input,'{savings_receipt}',$3::jsonb) WHERE tenant_id=$1 AND id=$2",
                           tenant, run, json.dumps(result))
    return result


async def list_receipts(pool, tenant, *, run_id=None, limit=100, offset=0):
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT id,status,input->'savings_receipt' AS receipt FROM agent_base.tasks "
            "WHERE tenant_id=$1 AND task_type IN ('base.enrich','base.training') AND input ? 'savings_receipt' "
            "AND ($2::uuid IS NULL OR id=$2) ORDER BY created_at DESC,id LIMIT $3 OFFSET $4", tenant, run_id, limit, offset)
        total = await conn.fetchval("SELECT count(*) FROM agent_base.tasks WHERE tenant_id=$1 "
            "AND task_type IN ('base.enrich','base.training') AND input ? 'savings_receipt' AND ($2::uuid IS NULL OR id=$2)", tenant, run_id)
    return {'rows': [{**decoded(row['receipt']), 'status': row['status']} for row in rows], 'total': total}
