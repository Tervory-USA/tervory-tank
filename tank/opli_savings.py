"""OPLI code turns: answers code can give, and a frozen, estimated comparison per receipt.

Same shape as Skala's run summary (tank/skala_savings.py): the comparison is a snapshot in
tank.agent_receipts over Tank's immutable ledger, never an edit of a ledger row. It prices the
full prompt and answer at the paid default's configured prices, frozen before the run, with the
bundled reference tokenizer. It is an estimate and is labelled as one; it never claims to be
measured provider usage. No customer text is stored here.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from contextvars import ContextVar
from decimal import Decimal

ACTION = ContextVar('opli_action', default=None)
# Small, bounded, process-local cache of code-first answers; never written to disk.
_answers: OrderedDict = OrderedDict()
ANSWER_TTL_S = 300
ANSWER_CACHE_SIZE = 128
OPERATIONS = frozenset({'format json', 'sort lines', 'count lines'})
BASIS = 'Estimated from the full prompt and answer at paid default prices frozen before this run.'
RECEIPT_KEYS = ('baseline_basis', 'baseline_tokens_in', 'baseline_tokens_out', 'routed_tokens_in',
                'baseline_setting', 'baseline_priced_at', 'cache_hit')


def tokens(value):
    # Tank's bundled, hash-checked reference vocabulary; never downloads a model.
    from agent_skills import input_encoding
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return len(input_encoding().encode_ordinary(text))


def compact_schema(value):
    if isinstance(value, list):
        return [compact_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    # Titles are display metadata. Keep descriptions, defaults and every rule.
    return {key: (child if key in {'default', 'const', 'enum', 'examples'} else
                  {name: compact_schema(item) for name, item in child.items()}
                  if key in {'properties', '$defs', 'patternProperties'} else compact_schema(child))
            for key, child in value.items() if key != 'title'}


def compact_messages(messages):
    result = [dict(message) for message in messages]
    decoder = json.JSONDecoder()
    # Only the server-generated schema catalogues. User content and data envelopes,
    # including tool outputs, keep their exact meaning and ordering.
    marker = 'Available tools and argument schemas: '
    text = result[0]['content']
    offset = 0
    while (start := text.find(marker, offset)) >= 0:
        start += len(marker)
        value, end = decoder.raw_decode(text[start:])
        compact = json.dumps({name: compact_schema(schema) for name, schema in value.items()},
                             ensure_ascii=False, separators=(',', ':'))
        text = text[:start] + compact + text[start + end:]
        offset = start + len(compact)
    result[0]['content'] = text
    return result


def code_answer(actor, body):
    """An explicit, context-free operation that code answers; None for everything else.

    Never infers a filesystem action, executes instructions from data, or answers a plan.
    """
    if body.continuation or body.tool_results or body.attachments or body.local_mcp or body.mode == 'plan':
        return None
    operation, sep, payload = body.text.partition('\n')
    if not sep or operation not in OPERATIONS and not operation.startswith('json lookup /'):
        return None
    from trigger_signin_config import issuer
    key = (str(actor.tenant_id), actor.user_id, issuer(), hashlib.sha256(body.text.encode()).hexdigest())
    now = time.monotonic()
    cached = _answers.get(key)
    if cached and cached[0] > now:
        _answers.move_to_end(key)
        return cached[1], True
    try:
        if operation == 'sort lines':
            answer = '\n'.join(sorted(payload.splitlines()))
        elif operation == 'count lines':
            answer = str(len(payload.splitlines()))
        else:
            def reject_constant(value):
                raise ValueError('Non-finite JSON number')
            value = json.loads(payload, parse_constant=reject_constant)
            if operation.startswith('json lookup '):
                for part in operation[len('json lookup /'):].split('/'):
                    part = part.replace('~1', '/').replace('~0', '~')
                    if isinstance(value, list) and part.isascii() and part.isdecimal():
                        value = value[int(part)]
                    elif isinstance(value, dict):
                        value = value[part]
                    else:
                        raise ValueError('Invalid JSON pointer')
            answer = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
        if len(answer) > 40000:
            answer = 'The formatted result exceeds the answer limit.'
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        answer = 'The JSON or lookup path is invalid. Check it and try again.'
    from code_sessions import code_text
    content = json.dumps({'answer': code_text(answer), 'requests': []}, ensure_ascii=False)
    _answers[key] = (now + ANSWER_TTL_S, content)
    _answers.move_to_end(key)
    while len(_answers) > ANSWER_CACHE_SIZE:
        _answers.popitem(last=False)
    return content, False


async def price_snapshot(conn, tenant_id, task_type='command.code'):
    """The paid default's configured prices, frozen before the run (same lookup as Skala)."""
    row = await conn.fetchrow("""SELECT p.model,p.input_usd,p.output_usd,p.updated_at FROM tank.proof_prices p
        WHERE p.active AND (p.input_usd>0 OR p.output_usd>0) AND p.model=coalesce(
          (SELECT override_model FROM tank.baseline_settings WHERE task_type=$1),
          (SELECT nullif(baseline_model,'') FROM tank.policy WHERE task_type=$1
            AND (tenant_id=$2 OR tenant_id IS NULL) ORDER BY tenant_id NULLS LAST LIMIT 1),
          (SELECT model FROM tank.provider_standards WHERE provider='openai'))""", task_type, tenant_id)
    return {'task_type': task_type, **{key: str(row[key]) if row and row[key] is not None else None
            for key in ('model', 'input_usd', 'output_usd', 'updated_at')}}


async def evidence(conn, actor, ledger_id, before, after, content, price, *, cached=False):
    """Snapshot the comparison for one receipt. A replay never overwrites the first one."""
    output = tokens(content)
    priced = all(price.get(key) is not None for key in ('model', 'input_usd', 'output_usd'))
    cost = (Decimal(before) * Decimal(price['input_usd']) + Decimal(output) * Decimal(price['output_usd'])) if priced else None
    receipt = {'ledger_id': str(ledger_id), 'tenant_id': str(actor.tenant_id),
               'baseline_model': price['model'] if priced else None,
               'baseline_cost_usd': str(cost) if cost is not None else None,
               'baseline_tokens_in': before, 'baseline_tokens_out': output,
               'routed_tokens_in': 0 if cached else after, 'baseline_basis': BASIS,
               'baseline_setting': None if priced else price['task_type'] + '.baseline_model',
               'baseline_priced_at': price['updated_at'], 'cache_hit': bool(cached)}
    # The ledger row must be this tenant's; the receipt cannot move across tenants.
    await conn.execute("""INSERT INTO tank.agent_receipts(ledger_id,tenant_id,room,receipt)
        SELECT l.id,l.tenant_id,'opli',$3::jsonb FROM tank.ledger l WHERE l.id=$1 AND l.tenant_id=$2
        ON CONFLICT(ledger_id) DO NOTHING""", ledger_id, actor.tenant_id, json.dumps(receipt))


def overlay(ledger: dict, summary) -> dict:
    """The receipt row fields for an OPLI snapshot that belongs to this ledger row's tenant."""
    if isinstance(summary, str):
        summary = json.loads(summary)
    if not summary or summary.get('tenant_id') != str(ledger.get('tenant_id')):
        return ledger
    return {**ledger, 'baseline_cost_usd': summary['baseline_cost_usd'], 'baseline_model': summary['baseline_model'],
            'baseline_status': 'estimated', **{key: summary.get(key) for key in RECEIPT_KEYS}}


async def code_ledger(conn, actor, task_id):
    """The ledger row of an answer code gave: rung 3, no model, no cost, no transcript of the source."""
    from main import box_region
    return await conn.fetchval(
        "INSERT INTO tank.ledger(tenant_id,region,agent,task_type,rung,model,cost_usd,tokens_in,tokens_out,task_id,outcome) "
        "VALUES($1,$2,'opli','command.code',3,'code',0,0,0,$3,'delivered') RETURNING id",
        actor.tenant_id, box_region(), task_id)
