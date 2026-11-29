"""Tenant-owned cost snapshots using existing paid-default prices and reference BPE."""
from __future__ import annotations

import json
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException


async def record(conn, tenant, ledger_id, *, messages=None, content=None):
    # Ownership is checked before reading a transcript or a price. Never accept a
    # caller's claimed cost, comparison price, model or tenant from result JSON.
    ledger_id = UUID(str(ledger_id))
    row = await conn.fetchrow('''SELECT l.*,t.messages,t.content FROM tank.ledger l
        LEFT JOIN tank.transcripts t ON t.tenant_id=l.tenant_id AND t.ledger_id=l.id
        WHERE l.tenant_id=$1 AND l.id=$2 FOR UPDATE OF l''', tenant, ledger_id)
    if row is None:
        raise HTTPException(404, 'Receipt unavailable')
    if row['agent'] != 'trigger':
        # Legal handoffs keep the owned Zenas receipt; never rewrite another room.
        cost = None if row['cost_status'] == 'not_set' or row.get('research_cost_status') == 'unknown' else row['cost_usd']
        return {'ledger_id': str(ledger_id), 'cost': float(cost) if cost is not None else None,
                'would_have_cost': float(row['baseline_cost_usd']) if row['baseline_cost_usd'] is not None else None,
                'basis': 'recorded token comparison'}
    source = messages if messages is not None else row['messages']
    source = json.loads(source) if isinstance(source, str) else source
    answer = content if content is not None else row['content']
    from agent_skills import input_encoding
    encoding = input_encoding()
    # Actual tokens remain untouched; these are explicitly reference-token quotes.
    incoming = len(encoding.encode_ordinary(json.dumps(source, ensure_ascii=False))) if source else None
    outgoing = len(encoding.encode_ordinary(answer)) if isinstance(answer, str) else None
    price = await conn.fetchrow('''SELECT q.model,q.input_usd,q.output_usd
        FROM tank.policy p JOIN tank.proof_prices a ON a.model=p.model
        JOIN tank.proof_prices q ON q.model=coalesce(
            (SELECT override_model FROM tank.baseline_settings WHERE task_type=$2),tank.standard_model_for(a.family))
        WHERE p.task_type IN ($2,'trigger.write') AND (p.tenant_id=$1 OR p.tenant_id IS NULL)
          AND q.active AND q.family=a.family
        ORDER BY (p.task_type=$2) DESC,p.tenant_id NULLS LAST LIMIT 1''', tenant, row['task_type'])
    would = None
    if price is not None and incoming is not None and outgoing is not None and all(Decimal(price[k]).is_finite() and price[k]>=0 for k in ('input_usd','output_usd')):
        would = incoming * price['input_usd'] + outgoing * price['output_usd']
    cost = None if row['cost_status'] == 'not_set' or row.get('research_cost_status') == 'unknown' else row['cost_usd']
    if cost is not None and (not Decimal(cost).is_finite() or cost < 0):
        raise ValueError('Invalid recorded cost')
    # One snapshot per real ledger row. A repeated read/Confirm never invents a run.
    await conn.execute('''INSERT INTO tank.trigger_savings
        (tenant_id,ledger_id,cost,would_have_cost,comparison_model,reference_tokens_in,reference_tokens_out,basis)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT(tenant_id,ledger_id) DO UPDATE SET
            cost=coalesce(EXCLUDED.cost,tank.trigger_savings.cost),
            would_have_cost=coalesce(tank.trigger_savings.would_have_cost,EXCLUDED.would_have_cost),
            comparison_model=CASE WHEN tank.trigger_savings.would_have_cost IS NULL THEN EXCLUDED.comparison_model ELSE tank.trigger_savings.comparison_model END,
            reference_tokens_in=CASE WHEN tank.trigger_savings.would_have_cost IS NULL THEN EXCLUDED.reference_tokens_in ELSE tank.trigger_savings.reference_tokens_in END,
            reference_tokens_out=CASE WHEN tank.trigger_savings.would_have_cost IS NULL THEN EXCLUDED.reference_tokens_out ELSE tank.trigger_savings.reference_tokens_out END,
            basis=CASE WHEN tank.trigger_savings.would_have_cost IS NULL THEN EXCLUDED.basis ELSE tank.trigger_savings.basis END
        WHERE (EXCLUDED.cost IS NOT NULL AND tank.trigger_savings.cost IS DISTINCT FROM EXCLUDED.cost)
           OR (tank.trigger_savings.would_have_cost IS NULL AND EXCLUDED.would_have_cost IS NOT NULL)''',
        tenant, ledger_id, cost, would, price['model'] if price else None, incoming, outgoing,
        'cl100k reference-token quote' if would is not None else 'comparison unavailable')
    saved = await conn.fetchrow('SELECT * FROM tank.trigger_savings WHERE tenant_id=$1 AND ledger_id=$2', tenant, ledger_id)
    # The existing window/mobile/MCP receipt projection reads these same fields.
    await conn.execute('''UPDATE tank.ledger SET baseline_model=$3,baseline_cost_usd=$4,
        baseline_status=$5 WHERE tenant_id=$1 AND id=$2''', tenant, ledger_id,
        saved['comparison_model'], saved['would_have_cost'], 'estimated' if saved['would_have_cost'] is not None else 'unpriced')
    return {'ledger_id': str(ledger_id), 'cost': float(saved['cost']) if saved['cost'] is not None else None,
            'would_have_cost': float(saved['would_have_cost']) if saved['would_have_cost'] is not None else None,
            'basis': saved['basis']}


async def routed(tenant, result, *, messages=None, content=None):
    from main import pool
    async with pool().acquire() as conn:
        async with conn.transaction():
            return await record(conn, tenant, result['ledger_id'], messages=messages, content=content)


async def rows(actor):
    from main import pool
    async with pool().acquire() as conn:
        data = await conn.fetch('''SELECT l.id AS ledger_id,l.ts,l.task_type,
            CASE WHEN l.cost_status='not_set' OR l.research_cost_status='unknown' THEN NULL ELSE l.cost_usd END AS cost,
            CASE WHEN s.ledger_id IS NOT NULL THEN s.would_have_cost ELSE l.baseline_cost_usd END AS would_have_cost,
            coalesce(s.basis,'recorded token comparison') AS basis
            FROM tank.ledger l LEFT JOIN tank.trigger_savings s ON s.tenant_id=l.tenant_id AND s.ledger_id=l.id
            WHERE l.tenant_id=$1 AND l.agent='trigger' ORDER BY l.ts DESC,l.id DESC LIMIT 50''', actor.tenant_id)
    return {'receipts': [{'ledger_id': str(r['ledger_id']), 'at': r['ts'].isoformat(), 'action': r['task_type'],
            'cost': float(r['cost']) if r['cost'] is not None else None,
            'would_have_cost': float(r['would_have_cost']) if r['would_have_cost'] is not None else None,
            'basis': r['basis']} for r in data]}


async def action_receipts(actor, arguments, result):
    from command import explicit_ledger_ids
    receipts = []
    for ledger in explicit_ledger_ids(result):
        receipts.append(await routed(actor.tenant_id, {'ledger_id': ledger},
            messages=[{'role': 'user', 'content': json.dumps(arguments, ensure_ascii=False, default=str)}],
            content=json.dumps(result, ensure_ascii=False, default=str)))
    return receipts
