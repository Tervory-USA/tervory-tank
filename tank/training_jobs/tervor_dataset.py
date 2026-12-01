"""Explicit per-tenant/product training snapshots; no export or model calls."""
from __future__ import annotations

import json
from uuid import UUID

from training_jobs.tervor_providers import provider_of, trainable
from tervor_registry import PRODUCT, digest, encoded

# own: Tervory's own repositories and accepted build diffs (tervor_code_own).
KINDS = frozenset({'shadow', 'correction', 'teacher', 'public', 'own'})
MAX_ROWS = 100_000
MAX_ROW_BYTES = 64 * 1024


def obj(value):
    return json.loads(value) if isinstance(value, str) else value


def row(*, tenant, product, kind, source, provider, licence, source_ref, task_type,
        input, output, holdout=False) -> dict:
    if not PRODUCT.fullmatch(product) or kind not in KINDS or not task_type.startswith(product + '.'):
        raise ValueError('Dataset product or source kind does not match')
    if any(not isinstance(v, str) or not v.strip() or len(v) > 2000
           for v in (source, provider, licence, source_ref, task_type)):
        raise ValueError('Each row needs source, provider, licence and reference tags')
    if holdout is not False:
        raise ValueError('Gold rows cannot enter training')
    if not trainable(kind, provider):
        # Engine rule 3: barred providers judge; they never author training rows.
        raise ValueError('Provider outputs may judge but never train (engine rule 3)')
    value = dict(tenant_id=str(UUID(str(tenant))), product=product, kind=kind, source=source,
                 provider=provider, licence=licence, source_ref=source_ref, task_type=task_type,
                 input=input, output=output, holdout=False)
    raw = encoded(value)
    if len(raw.encode()) > MAX_ROW_BYTES:
        raise ValueError('Training row exceeds the size limit')
    return json.loads(raw)


def build(tenant, product: str, rows, *, gold_inputs=(), excluded=None) -> dict:
    tenant = str(UUID(str(tenant)))
    if not PRODUCT.fullmatch(product):
        raise ValueError('Invalid dataset product')
    from training_jobs import tervor_neutrality
    forbidden = {digest(value) for value in gold_inputs}
    # The neutrality probe set is a holdout for every product: never a training input.
    probes = {digest(value) for value in tervor_neutrality.holdout_inputs(tervor_neutrality.cached())}
    unique = {}
    for number, item in enumerate(rows, 1):
        if number > MAX_ROWS:
            raise ValueError('Dataset exceeds the row limit')
        if item.get('tenant_id') != tenant or item.get('product') != product:
            raise ValueError('Dataset tenant or product does not match')
        checked = row(tenant=tenant, **{k: item[k] for k in (
            'product', 'kind', 'source', 'provider', 'licence', 'source_ref', 'task_type',
            'input', 'output', 'holdout')})
        if digest(checked['input']) in forbidden:
            raise ValueError('Gold input overlaps training')
        if digest(checked['input']) in probes or tervor_neutrality.overlaps(checked['input']):
            raise ValueError('Neutrality probe overlaps training')
        unique[digest(checked)] = checked
    ordered = [unique[key] for key in sorted(unique)]
    counts = {k: sum(r['kind'] == k for r in ordered) for k in sorted(KINDS)}
    # Sealed snapshots keep their earlier shape: 'own' and 'excluded' appear only when present.
    result = dict(tenant_id=tenant, product=product, rows=ordered, count=len(ordered), sha256=digest(ordered),
                  source_counts={k: n for k, n in counts.items() if k != 'own' or n})
    if excluded:
        result['excluded'] = dict(sorted(excluded.items()))
    return result


def admit(rows: list, excluded: dict, kind: str, provider, **values) -> None:
    """Add one collected row, or count it as excluded under engine rule 3."""
    if trainable(kind, provider):
        rows.append(row(kind=kind, provider=provider, **values))
        return
    key = f'{kind}:{provider_of(provider)}'
    excluded[key] = excluded.get(key, 0) + 1


def pair_values(item, tenant, product: str) -> tuple[str, dict]:
    """One tank.training_pairs row as (author, dataset values).

    A pair without a teacher model is our own approved data, except a teacher answer
    whose model was not recorded: that one fails closed. OPLI session rows
    (tank/window_capture.py) carry their tenant's licence and their proposing model,
    'unknown' when none was recorded; other pairs carry no licence and read 'unknown'.
    """
    author = item['teacher_model'] or ('unknown' if item['source'] == 'teacher' else 'tervory')
    licence = item.get('licence') if hasattr(item, 'get') else None
    return author, dict(tenant=tenant, product=product, source=item['source'],
                        licence=licence if isinstance(licence, str) and licence.strip() else 'unknown',
                        source_ref=item['source_ref'], task_type=item['task_type'],
                        input=obj(item['input']), output=obj(item['output']))


async def collect(conn, tenant: UUID, product: str, region: str, *, public_rows=()) -> dict:
    """Read masked training evidence and explicit corrections under one tenant.

    Missing licence provenance is tagged unknown for counsel, never filtered by
    licence. Model-authored rows follow engine rule 3 (tervor_providers): barred
    or unattributed authors are counted in ``excluded`` and never returned.
    Corpus imports must already carry an explicit tenant.
    """
    if not PRODUCT.fullmatch(product) or region not in ('us-east', 'za'):
        raise ValueError('Invalid dataset product or region')
    rows, excluded = [], {}
    for item in public_rows:
        if trainable(item.get('kind', ''), item.get('provider')):
            rows.append(item)
        else:
            key = f"{item.get('kind')}:{provider_of(item.get('provider'))}"
            excluded[key] = excluded.get(key, 0) + 1
    pairs = await conn.fetch('''SELECT * FROM tank.training_pairs
        WHERE tenant_id=$1 AND agent=$2 AND region=$3 AND active AND NOT holdout
        AND polarity='positive' ORDER BY id LIMIT 100001''', tenant, product, region)
    for item in pairs:
        author, values = pair_values(item, tenant, product)
        admit(rows, excluded, 'teacher', author, **values)
    shadows = await conn.fetch('''SELECT s.*,t.messages,l.region FROM tank.shadow s
        JOIN tank.ledger l ON l.id=s.ledger_id AND l.tenant_id=s.tenant_id
        JOIN tank.transcripts t ON t.ledger_id=l.id AND t.tenant_id=l.tenant_id
        WHERE s.tenant_id=$1 AND l.agent=$2 AND l.region=$3 AND l.outcome='delivered'
        AND l.feedback IS DISTINCT FROM 'rejected' AND s.agreement>=.99
        ORDER BY s.id LIMIT 100001''', tenant, product, region)
    for item in shadows:
        messages = obj(item['messages'])
        if not isinstance(messages, list):
            raise ValueError('Shadow transcript is unavailable')
        admit(rows, excluded, 'shadow', item['primary_model'],
            tenant=tenant, product=product, source='tank.shadow', licence='unknown', source_ref=str(item['id']),
            task_type=item['task_type'], input={'messages': messages}, output=item['primary_content'])
    memories = await conn.fetch('''SELECT id,claim,meta FROM agent_tank.memory_records
        WHERE tenant_id=$1 AND kind='correction' AND meta->>'product'=$2
        ORDER BY id LIMIT 100001''', tenant, product)
    for item in memories:
        meta = obj(item['meta'])
        if 'input' not in meta or 'task_type' not in meta:
            raise ValueError('Memory correction needs its original input and task')
        admit(rows, excluded, 'correction', meta.get('provider', 'human'),
            tenant=tenant, product=product, source='hermes.memory', licence=meta.get('licence', 'unknown'),
            source_ref=str(item['id']), task_type=meta['task_type'], input=meta['input'], output=item['claim'])
    from training_jobs.tervor_gold import forbidden_inputs
    return build(tenant, product, rows, gold_inputs=await forbidden_inputs(conn, tenant, region), excluded=excluded)
