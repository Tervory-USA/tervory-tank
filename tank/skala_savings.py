"""Skala run summaries over Tank's immutable ledger and configured prices."""
from __future__ import annotations

import json
import uuid
from decimal import Decimal

from agent_skills import input_encoding


def tokens(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return len(input_encoding().encode_ordinary(text))


def ledger_ids(responses):
    values = []
    for response in responses:
        for row in [response, *(response.get('escalation') or [])]:
            if row.get('ledger_id'):
                values.append(str(row['ledger_id']))
    return list(dict.fromkeys(values))


async def record(rt, *, tenant, skill, payload, output, ledger_ids=(), outcome='delivered'):
    """Snapshot a comparison, without inventing rates or charging a summary twice.

    The counterfactual is the entire input and output at the configured paid
    default's prices, using the bundled reference tokenizer. It is an estimate,
    never represented as measured provider usage. No customer text is stored here.
    """
    ids = list(dict.fromkeys(uuid.UUID(str(value)) for value in ledger_ids))
    task = skill.split('@')[0]
    if not ids:
        req = rt.RouteRequest(tenant_id=tenant, agent='skala', task_type=task, skill=skill,
                              messages=[rt.Message(role='user', content=json.dumps(payload))])
        local = await rt._record_local(req, {'priority': 'standard'}, model='skill:' + skill, rung=3,
                                       content=json.dumps(output), outcome=outcome)
        ids = [local.ledger_id]
    async with rt.pool().acquire() as conn, conn.transaction():
        rows = await conn.fetch('SELECT id,cost_usd,cost_status,tokens_in,tokens_out FROM tank.ledger '
                                'WHERE tenant_id=$1 AND region=$2 AND id=ANY($3::uuid[])', tenant, rt.box_region(), ids)
        if len(rows) != len(ids):
            raise ValueError('A run receipt must belong to this tenant and region')
        price = await conn.fetchrow("""SELECT p.model,p.input_usd,p.output_usd,p.updated_at FROM tank.proof_prices p
            WHERE p.active AND (p.input_usd>0 OR p.output_usd>0) AND p.model=coalesce(
              (SELECT override_model FROM tank.baseline_settings WHERE task_type=$1),
              (SELECT nullif(baseline_model,'') FROM tank.policy WHERE task_type=$1
                AND (tenant_id=$2 OR tenant_id IS NULL) ORDER BY tenant_id NULLS LAST LIMIT 1),
              (SELECT model FROM tank.provider_standards WHERE provider='openai'))""", task, tenant)
        cost = None if any(row['cost_status'] != 'set' or row['cost_usd'] is None for row in rows) else float(sum(Decimal(str(row['cost_usd'])) for row in rows))
        before_in, before_out = tokens(payload), tokens(output)
        comparison = float(before_in * price['input_usd'] + before_out * price['output_usd']) if price else None
        receipt = {'ledger_id': str(ids[0]), 'source_ledger_ids': [str(value) for value in ids],
                   'tenant_id': str(tenant), 'region': rt.box_region(), 'skill': skill, 'outcome': outcome,
                   'cost': cost, 'would_have_cost': comparison,
                   'cost_usd': cost, 'baseline_cost_usd': comparison,
                   'comparison_model': price['model'] if price else None,
                   'comparison_status': 'estimated' if price else 'not_set',
                   'comparison_tokenizer': 'cl100k_base',
                   'reference_tokens_in': before_in, 'reference_tokens_out': before_out,
                   'tokens_in': sum(row['tokens_in'] for row in rows),
                   'tokens_out': sum(row['tokens_out'] for row in rows),
                   'price_checked_at': price['updated_at'].isoformat() if price else None}
        saved = await conn.fetchval("""INSERT INTO tank.agent_receipts(ledger_id,tenant_id,room,receipt)
            VALUES($1,$2,'skala',$3::jsonb) ON CONFLICT(ledger_id) DO NOTHING RETURNING receipt""",
            ids[0], tenant, json.dumps(receipt))
        if saved is None:
            saved = await conn.fetchval("SELECT receipt FROM tank.agent_receipts WHERE ledger_id=$1 AND tenant_id=$2 AND room='skala'", ids[0], tenant)
            if saved is None:
                raise ValueError('Run receipt already belongs to another room')
        return json.loads(saved) if isinstance(saved, str) else saved


async def latest(conn, tenant, region):
    rows = await conn.fetch("""SELECT DISTINCT ON (r.receipt->>'skill') r.receipt
        FROM tank.agent_receipts r JOIN tank.ledger l ON l.id=r.ledger_id AND l.tenant_id=r.tenant_id
        WHERE r.tenant_id=$1 AND l.region=$2 AND r.room='skala'
        ORDER BY r.receipt->>'skill',r.created_at DESC,r.ledger_id DESC""", tenant, region)
    values = [json.loads(row['receipt']) if isinstance(row['receipt'], str) else row['receipt'] for row in rows]
    return {value['skill']: value for value in values}
