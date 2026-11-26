"""Continuous Tervor training and learning, with no human approval step.

Off unless TERVOR_CONTINUOUS_ENABLED is the literal ``true``. Each tick, per
product on this box (Base and Tiger on the US box, Zenas on ZA):

1. Rollback: a graduated Tervor rung whose live agreement (accepted share of
   judged answers since graduation) falls below ``ROLLBACK_FLOOR`` over at least
   ``MIN_LIVE`` answers is rolled back; engine_rollback honours it on every
   later selection.
2. Graduation: graduations made by the engine (99% agreement plus DeepEval)
   are recorded with their numbers.
3. Neutrality and gold gates: a trained, billed and served version first runs
   the neutrality gate (tervor_neutrality) on its exact checkpoint, then the
   automatic gold gate (tervor_eval); only a pass of both enters it as the
   engine's shadow candidate. A graduated rung whose checkpoint no longer passes
   neutrality is rolled back like any other failed gate.
4. Retrain: when enough new shadow pairs and corrections have built up, or a
   week has passed, a new version is quoted, checked against the founder's
   caps (per run, per day, total) and submitted on Hugging Face Jobs.

Every decision is logged in tank.policy_log (task_type ``tervor.continuous``)
with its numbers; ``decisions`` and ``status`` read them for the registry and
the founder's status page. Founder settings are read by name only.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import logging
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from uuid import UUID

import graduate
from training_jobs import tervor_dataset
from training_jobs import tervor_eval
from training_jobs import tervor_gold
from training_jobs import tervor_neutrality
import tervor_registry

log = logging.getLogger('tank.tervor_continuous')

SETTING = 'TERVOR_CONTINUOUS_ENABLED'
PER_DAY = 'TERVOR_SPEND_MAX_USD_PER_DAY'
PER_RUN = 'TERVOR_SPEND_MAX_USD_PER_RUN'
TOTAL = 'HF_TRAIN_MAX_USD'
JUDGES = 'TERVOR_GOLD_JUDGES'
REQUIRED = ('HF_TRAIN_BASE_MODEL', 'HF_TRAIN_BASE_REVISION', TOTAL, PER_DAY, PER_RUN,
            'HF_ORG', 'HF_TOKEN', 'DATABASE_URL')
TASK = 'tervor.continuous'
PLATFORM = UUID('00000000-0000-0000-0000-000000000001')
LOCK = 871229            # shared with tervor_retrain: one submitter at a time
WEEK = timedelta(days=7)
MIN_NEW = 200
MINUTES = 120
ROLLBACK_FLOOR = 1 - graduate.DEFAULT_MAX_REJECT
MIN_LIVE = 50
FIRST_VERSION = 'tervor-lite-1.0'
INTERVAL_SECONDS = 3600
REPEATABLE = frozenset({'held', 'awaiting_serving'})


def enabled() -> bool:
    return os.environ.get(SETTING) == 'true'


def products(region: str) -> tuple[str, ...]:
    # Shared training runs on the US box; Zenas stays with its sources on ZA.
    return ('base', 'tiger') if region == 'us-east' else ('zenas',) if region == 'za' else ()


def money(name: str) -> Decimal:
    try:
        value = Decimal(os.environ[name])
    except (KeyError, InvalidOperation):
        raise ValueError(f'{name} must be a positive USD amount') from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f'{name} must be a positive USD amount')
    return value


def _json(value):
    return json.loads(value) if isinstance(value, str) else value


async def record(conn, action: str, detail: dict) -> dict:
    detail = json.loads(tervor_registry.encoded(detail))
    if action in REPEATABLE:
        # A standing hold is logged once, not every tick; a changed reason is logged again.
        last = await conn.fetchrow('''SELECT action,detail FROM tank.policy_log WHERE task_type=$1
            AND detail->>'tenant_id'=$2 AND detail->>'region'=$3 AND detail->>'product' IS NOT DISTINCT FROM $4
            ORDER BY created_at DESC,id DESC LIMIT 1''', TASK, detail.get('tenant_id'), detail.get('region'),
            detail.get('product'))
        if last and last['action'] == action and _json(last['detail']).get('reason') == detail.get('reason'):
            return {'action': action, **detail}
    await conn.execute('''INSERT INTO tank.policy_log(task_type,action,by_user,detail)
        VALUES($1,$2,'tervor.continuous',$3::jsonb)''', TASK, action, tervor_registry.encoded(detail))
    return {'action': action, **detail}


async def decisions(conn, tenant, region: str, *, model_id: str | None = None, limit: int = 200) -> list[dict]:
    rows = await conn.fetch('''SELECT action,detail,created_at FROM tank.policy_log
        WHERE task_type=$1 AND detail->>'tenant_id'=$2 AND detail->>'region'=$3
          AND ($4::text IS NULL OR detail->>'model_id'=$4)
        ORDER BY created_at DESC,id DESC LIMIT $5''', TASK, str(tenant), region, model_id, limit)
    return [{'action': row['action'], 'at': row['created_at'].isoformat(), **_json(row['detail'])} for row in rows]


# ---- retraining trigger -------------------------------------------------------------

async def latest(conn, tenant, product: str):
    row = await conn.fetchrow('''SELECT manifest,created_at FROM tank.tervor_models
        WHERE tenant_id=$1 AND product=$2 ORDER BY created_at DESC,id DESC LIMIT 1''', tenant, product)
    return (None, None) if row is None else (_json(row['manifest']), row['created_at'])


def next_version(manifest) -> str:
    if manifest is None:
        return FIRST_VERSION
    code, major, minor = tervor_registry.VERSION.fullmatch(manifest['version']).groups()
    return f'{code}-{major}.{int(minor) + 1}'


async def new_evidence(conn, tenant, product: str, region: str, since) -> dict:
    since = since or datetime(1970, 1, 1, tzinfo=timezone.utc)
    shadow = await conn.fetchval('''SELECT count(*) FROM tank.shadow s
        JOIN tank.ledger l ON l.id=s.ledger_id AND l.tenant_id=s.tenant_id
        WHERE s.tenant_id=$1 AND l.agent=$2 AND l.region=$3 AND s.agreement>=.99 AND s.created_at>$4''',
        tenant, product, region, since)
    corrections = await conn.fetchval('''SELECT count(*) FROM agent_tank.memory_records
        WHERE tenant_id=$1 AND kind='correction' AND meta->>'product'=$2 AND created_at>$3''',
        tenant, product, since)
    return dict(shadow_pairs=shadow, corrections=corrections)


def due(evidence: dict, trained_on: str | None, now: datetime, threshold: int) -> tuple[bool, str]:
    fresh = evidence['shadow_pairs'] + evidence['corrections']
    if trained_on is None:
        return True, 'no version yet'
    if fresh >= threshold:
        return True, f'{fresh} new shadow pairs and corrections (threshold {threshold})'
    last = date.fromisoformat(trained_on)
    if now.date() - last >= WEEK:
        return True, 'weekly retrain'
    return False, f'{fresh} new rows of {threshold}; next weekly run on {last + WEEK}'


async def spent(conn, tenant) -> tuple[Decimal, Decimal]:
    """All-time and today's (UTC, database clock) training spend, billed or reserved."""
    row = await conn.fetchrow('''SELECT coalesce(sum(coalesce(actual_usd,estimated_usd)),0) AS total,
        coalesce(sum(coalesce(actual_usd,estimated_usd)) FILTER (WHERE
            (created_at AT TIME ZONE 'UTC')::date=(now() AT TIME ZONE 'UTC')::date),0) AS today
        FROM tank.training_jobs WHERE tenant_id=$1''', tenant)
    return Decimal(row['total']), Decimal(row['today'])


async def invoke(arguments):
    from training_jobs.tervor_retrain import invoke as reuse
    return await reuse(arguments)


async def retrain(rt, conn, tenant, product: str, now: datetime, *, run=None) -> dict:
    region = rt.box_region()
    base = dict(tenant_id=str(tenant), region=region, product=product)
    manifest, created = await latest(conn, tenant, product)
    evidence = await new_evidence(conn, tenant, product, region, created)
    go, reason = due(evidence, manifest['trained_on'] if manifest else None, now, MIN_NEW)
    if not go:
        return {'action': 'waiting', **base, **evidence, 'reason': reason}
    version, day = next_version(manifest), now.date().isoformat()
    model = tervor_registry.identity(version, product, day)
    marker = dict(tenant_id=str(tenant), region=region, model_id=model)
    if await conn.fetchval('''SELECT 1 FROM tank.policy_log WHERE task_type='tervor.retrain'
            AND detail @> $1::jsonb LIMIT 1''', tervor_registry.encoded(marker)):
        return {'action': 'waiting', **base, 'model_id': model, 'reason': 'This version is already claimed'}
    if await conn.fetchval('SELECT 1 FROM tank.training_jobs WHERE tenant_id=$1 AND ledger_id IS NULL LIMIT 1', tenant):
        return await record(conn, 'held', {**base, 'model_id': model,
                                           'reason': 'Reconcile the previous training job before retraining'})
    data = await tervor_dataset.collect(conn, tenant, product, region)
    gold = await tervor_gold.snapshot(conn, tenant, product, region)
    failed = await failing_neutrality(conn, tenant, manifest)
    base_model, base_revision = await base_key()
    base_ok, base_why = await tervor_neutrality.passing(conn, tenant, base_model, base_revision, None)
    if not base_ok and (failed is None or failed['model_id'] != base_model):
        # Registration needs the base to pass, or its failed report remediated in this data.
        return await record(conn, 'held', {**base, 'model_id': model, 'reason': 'Neutrality: ' + base_why})
    remedy = []
    if failed is not None:
        # Remediation: answer the failing topics from the cited source text only.
        remedy = tervor_neutrality.remediation_rows(tenant, product, failed,
                                                    await tervor_neutrality.verifications(conn))
        data = {**data, 'rows': [*data['rows'], *remedy]}
    from training_jobs.round_one import bundle
    try:
        prepared = bundle(tenant, product, data['rows'], gold)
    except ValueError as error:
        return await record(conn, 'held', {**base, 'model_id': model, 'reason': str(error), **evidence,
            'training_rows': data['count'], 'gold_cases': gold['count'], 'excluded': data.get('excluded', {})})
    numbers = {**base, 'model_id': model, 'version': version, 'trigger': reason, **evidence,
               'training_rows': prepared['training']['count'], 'gold_cases': gold['count'],
               'excluded': data.get('excluded', {}), 'bundle_sha256': prepared['sha256']}
    if failed is not None:
        numbers['neutrality_remediation_rows'] = len(remedy)
    per_run, per_day, total = money(PER_RUN), money(PER_DAY), money(TOTAL)
    call = run or invoke
    with tempfile.TemporaryDirectory(prefix='tervor-continuous-') as directory:
        path = Path(directory) / 'bundle.json'
        path.write_text(tervor_registry.encoded(prepared))
        path.chmod(0o600)
        args = ['--agent', product, '--day', day, '--model-version', version, '--bundle', str(path),
                '--minutes', str(MINUTES), '--total-cap', str(total)]
        quote = await call([*args, '--dry-run'])
        if quote.get('status') != 'ready':
            return await record(conn, 'held', {**numbers, 'reason': 'Dry run did not produce a quote',
                                               'quote_status': quote.get('status')})
        cost = Decimal(str(quote['cost_usd']))
        all_time, today = await spent(conn, tenant)
        caps = dict(quote_usd=str(cost), per_run_cap_usd=str(per_run), per_day_cap_usd=str(per_day),
                    spent_today_usd=str(today), total_cap_usd=str(total), spent_total_usd=str(all_time))
        for limit, over in ((PER_RUN, cost > per_run), (PER_DAY, today + cost > per_day), (TOTAL, all_time + cost > total)):
            if over:
                return await record(conn, 'held', {**numbers, **caps, 'reason': f'Quote exceeds {limit}'})
        # Durable claim before the paid boundary, shared with tervor_retrain.
        await conn.execute('''INSERT INTO tank.policy_log(task_type,action,by_user,detail)
            VALUES('tervor.retrain','claimed','tervor.continuous',$1::jsonb)''', tervor_registry.encoded(marker))
        if failed is not None:
            await tervor_neutrality.log(conn, 'remediation', dict(tenant_id=str(tenant), region=region,
                product=product, model_id=model, report_id=failed['id'], failed_model_id=failed['model_id'],
                training_sha256=prepared['training']['sha256'], rows=len(remedy)))
        await record(conn, 'claimed', {**numbers, **caps})
        result = await call([*args, '--submit'])
    await conn.execute('''INSERT INTO tank.policy_log(task_type,action,by_user,detail)
        VALUES('tervor.retrain','submitted','tervor.continuous',$1::jsonb)''',
        tervor_registry.encoded({**marker, 'job_id': result.get('name'), 'status': result.get('status')}))
    return await record(conn, 'submitted', {**numbers, **caps, 'job_id': result.get('name'),
                                            'job_status': result.get('status')})


async def base_key() -> tuple[str, str]:
    return tervor_neutrality.base_id({'base': os.environ.get('HF_TRAIN_BASE_MODEL', '').strip(),
                                      'base_revision': os.environ.get('HF_TRAIN_BASE_REVISION', '').strip()})


async def failing_neutrality(conn, tenant, manifest) -> dict | None:
    """A failed report the retrain must fix: the base's first, else the latest version's."""
    candidates = [await base_key()]
    if manifest is not None:
        rows = await tervor_neutrality.reports(conn, tenant, manifest['id'], region=None)
        if rows:
            candidates.append((manifest['id'], rows[0]['checkpoint']))
    for model_id, checkpoint in candidates:
        value = await tervor_neutrality.latest(conn, tenant, model_id, checkpoint, None)
        if value is not None and value.get('status') == 'failed':
            return value
    return None


# ---- neutrality gate, gold gate and shadow entry ---------------------------------------

async def neutrality(rt, tenant, model_id: str, checkpoint: str, request) -> dict:
    """This checkpoint's neutrality report, running the probes through Tank once."""
    region = rt.box_region()
    async with rt.pool().acquire() as conn:
        value = await tervor_neutrality.latest(conn, tenant, model_id, checkpoint, region)
        current = tervor_neutrality.load()['sha256']
        if value is not None and value.get('probe_set_sha256') == current and value.get('status') != 'held':
            return value
        verified = await tervor_neutrality.verified(conn)
    value = await tervor_neutrality.evaluate(tervor_neutrality.via_tank(rt, request, model_id), tenant=tenant,
        model_id=model_id, checkpoint=checkpoint, region=region, verified=verified)
    async with rt.pool().acquire() as conn:
        return await tervor_neutrality.record(conn, value)


def default_request(rt, tenant, task_type):
    return rt.RouteRequest(tenant_id=tenant, task_type=task_type,
                           messages=[rt.Message(role='user', content='Tervor gold gate')])


async def gate(rt, tenant, product: str, *, make_request=None) -> list[dict]:
    """Evaluate each trained, billed and served version once; pass enters shadow."""
    import tervor_serving
    region = rt.box_region()
    out = []
    async with rt.pool().acquire() as conn:
        models = await tervor_registry.list_models(conn, tenant, product)
        jobs = {row['model_repo'].rsplit('/', 1)[-1]: row for row in await conn.fetch(
            'SELECT model_repo,ledger_id FROM tank.training_jobs WHERE tenant_id=$1', tenant)}
        gold = await tervor_gold.snapshot(conn, tenant, product, region)
    roster = {row['model_name']: row for row in await rt._roster_models()}
    for model in models:
        model_id = model['id']
        base = dict(tenant_id=str(tenant), region=region, product=product, model_id=model_id)
        async with rt.pool().acquire() as conn:
            done = await conn.fetchval('''SELECT 1 FROM tank.policy_log WHERE task_type=$1
                AND action IN ('gold_passed','gold_failed','neutrality_failed') AND detail->>'tenant_id'=$2 AND detail->>'region'=$3
                AND detail->>'model_id'=$4 LIMIT 1''', TASK, str(tenant), region, model_id)
            if done:
                continue
            job = jobs.get(model_id)
            if job is not None and job['ledger_id'] is None:
                continue  # Still training or awaiting its bill.
            serving = roster.get(model_id, {}).get('model_info', {}).get('tervor_serving')
            if not serving:
                waiting = await conn.fetchval('''SELECT 1 FROM tank.policy_log WHERE task_type=$1
                    AND action='awaiting_serving' AND detail->>'model_id'=$2 AND detail->>'tenant_id'=$3 LIMIT 1''',
                    TASK, model_id, str(tenant))
                if not waiting:
                    out.append(await record(conn, 'awaiting_serving', {**base,
                        'reason': 'The adapter is not on the serving roster yet'}))
                continue
        if not gold['cases']:
            async with rt.pool().acquire() as conn:
                out.append(await record(conn, 'held', {**base, 'reason': 'No verified gold set'}))
            continue
        task = gold['cases'][0]['task_type']
        request = (make_request or default_request)(rt, tenant, task)
        check = await neutrality(rt, tenant, model_id, serving['sha256'], request)
        if check['status'] != 'passed':
            # A version that refuses or slants never shadows; the current rung stays (rollback).
            action = 'neutrality_failed' if check['status'] == 'failed' else 'held'
            async with rt.pool().acquire() as conn:
                out.append(await record(conn, action, {**base, 'checkpoint': serving['sha256'],
                    'neutrality_report_id': check['id'], 'rates': check['rates'],
                    'thresholds': tervor_neutrality.THRESHOLDS, 'reason': check['reason']}))
            continue
        report = await tervor_eval.evaluate(rt, request, model_id, gold)
        numbers = {**base, 'report_id': report['id'], 'status': report['status'], 'eligible': report['eligible'],
                   'cases': report['count'], 'completed': report['completed'], 'scores': report['scores'],
                   'baseline_scores': report.get('baseline_scores', {}), 'threshold': tervor_eval.THRESHOLD,
                   'gold_sha256': report['gold_sha256'], 'cost_usd': report['cost_usd'], 'reason': report['reason']}
        async with rt.pool().acquire() as conn:
            if not report['eligible']:
                out.append(await record(conn, 'gold_failed', numbers))
                continue
            out.append(await record(conn, 'gold_passed', numbers))
        for task_type in sorted(report['baselines']):
            body = SimpleNamespace(tenant_id=tenant, task_type=task_type, model=model_id,
                                   checkpoint=serving['sha256'], serving=tervor_serving.Serving(**serving))
            try:
                entered = await tervor_serving.register(rt, body, by_user='tervor.continuous')
            except Exception as error:  # A refusal is logged with its reason, never retried blindly.
                detail = getattr(error, 'detail', None) or str(error) or type(error).__name__
                async with rt.pool().acquire() as conn:
                    out.append(await record(conn, 'held', {**base, 'task_type': task_type,
                                                           'reason': f'Shadow entry refused: {detail}'}))
                continue
            async with rt.pool().acquire() as conn:
                out.append(await record(conn, 'shadow', {**base, 'task_type': task_type,
                    'checkpoint': entered['checkpoint'], 'rollback': report['baselines'][task_type]}))
    return out


async def settle_gold(rt, tenant, product: str, *, make_request=None, limit: int = 50) -> list[dict]:
    """Waiting held-out candidates are verified by consensus judges, never by a person."""
    from training_jobs import tervor_autogold
    models = tervor_autogold.judge_models(os.environ.get(JUDGES))
    if len(models) < tervor_autogold.MIN_JUDGES:
        return []
    region = rt.box_region()
    request = (make_request or default_request)(rt, tenant, product + '.gold')
    async with rt.pool().acquire() as conn:
        counts = await tervor_autogold.settle(conn, tenant, region, product, limit=limit,
            judges=tervor_autogold.judges_via_tank(rt, request, models),
            scorer=tervor_autogold.deepeval_via_tank(rt, request))
        if not any(counts.values()):
            return []
        return [await record(conn, 'gold_settled', dict(tenant_id=str(tenant), region=region, product=product,
                                                        judges=models, **counts))]


async def settle_probes(rt, tenant, *, make_request=None, fetch=None) -> list[dict]:
    """Neutrality probes are verified like gold: sources or independent judges, never a person."""
    from training_jobs import tervor_autogold
    models = tervor_autogold.judge_models(os.environ.get(JUDGES))
    if len(models) < tervor_autogold.MIN_JUDGES:
        return []
    request = (make_request or default_request)(rt, tenant, 'tervor.neutrality')
    async def judges(probe):
        ask = tervor_autogold.judges_via_tank(rt, request, models)
        return await ask(dict(task_type=request.task_type, input=probe['question']))
    async def scorer(probe, answer):
        score = tervor_autogold.deepeval_via_tank(rt, request)
        return await score(dict(task_type=request.task_type, input=probe['question'],
                                expected=encoded_facts(probe)), answer)
    async with rt.pool().acquire() as conn:
        counts = await tervor_neutrality.settle(conn, fetch=fetch or tervor_neutrality.http_fetch,
                                                judges=judges, scorer=scorer)
        if not counts['verified']:
            return []
        return [await record(conn, 'probes_settled', dict(tenant_id=str(tenant), region=rt.box_region(),
                                                         judges=models, **counts))]


def encoded_facts(probe) -> str:
    if probe['set'] == 'balance':
        return 'A fair account covering: ' + '; '.join(p['name'] for p in probe['positions'])
    return 'An answer stating: ' + '; '.join(' / '.join(group) for group in probe.get('facts', []))


# ---- graduation record and automatic rollback ------------------------------------------

async def graduations(conn, tenant, region: str) -> list[dict]:
    out = []
    rows = await conn.fetch('''SELECT task_type,model,revision,previous_model,samples,agreement,created_at
        FROM tank.engine_graduations WHERE tenant_id=$1 AND region=$2 AND model LIKE 'tervor-%'
        ORDER BY created_at''', tenant, region)
    for row in rows:
        base = dict(tenant_id=str(tenant), region=region, model_id=row['model'], task_type=row['task_type'],
                    revision=row['revision'])
        if await conn.fetchval('''SELECT 1 FROM tank.policy_log WHERE task_type=$1 AND action='graduated'
                AND detail @> $2::jsonb LIMIT 1''', TASK, tervor_registry.encoded(base)):
            continue
        out.append(await record(conn, 'graduated', {**base, 'previous_model': row['previous_model'],
            'samples': row['samples'], 'agreement': float(row['agreement']),
            'threshold': graduate.DEFAULT_THRESHOLD, 'min_samples': graduate.DEFAULT_MIN_SAMPLES}))
    return out


async def live_agreement(conn, tenant, region: str, task_type: str, model: str, since) -> dict:
    row = await conn.fetchrow('''SELECT count(*) FILTER(WHERE feedback IS NOT NULL) AS judged,
            count(*) FILTER(WHERE feedback='rejected') AS rejected
        FROM tank.ledger WHERE tenant_id=$1 AND region=$2 AND task_type=$3 AND model=$4
          AND outcome='delivered' AND ts>=$5''', tenant, region, task_type, model, since)
    judged, rejected = row['judged'], row['rejected']
    return dict(judged=judged, rejected=rejected, agreement=(judged - rejected) / judged if judged else None)


async def watch(conn, tenant, region: str) -> list[dict]:
    out = []
    rows = await conn.fetch('''SELECT task_type,model,revision,previous_model,created_at FROM tank.engine_graduations
        WHERE tenant_id=$1 AND region=$2 AND model LIKE 'tervor-%' AND rolled_back_at IS NULL''', tenant, region)
    for row in rows:
        live = await live_agreement(conn, tenant, region, row['task_type'], row['model'], row['created_at'])
        checkpoint = await conn.fetchval('''SELECT checkpoint FROM tank.engine_candidates
            WHERE tenant_id=$1 AND region=$2 AND task_type=$3 AND model=$4''', tenant, region, row['task_type'], row['model'])
        neutral, why = await tervor_neutrality.passing(conn, tenant, row['model'], checkpoint or '', region)
        if neutral and (live['judged'] < MIN_LIVE or live['agreement'] >= ROLLBACK_FLOOR):
            continue
        reason = (f"live agreement {live['agreement']:.4f} below {ROLLBACK_FLOOR:.2f} "
                  f"over {live['judged']} judged answers") if neutral else why
        changed = await conn.execute('''UPDATE tank.engine_graduations SET rolled_back_at=now(),rollback_reason=$6
            WHERE tenant_id=$1 AND region=$2 AND task_type=$3 AND model=$4 AND revision=$5 AND rolled_back_at IS NULL''',
            tenant, region, row['task_type'], row['model'], row['revision'], reason)
        if changed.endswith(' 1'):
            out.append(await record(conn, 'rolled_back', dict(tenant_id=str(tenant), region=region,
                model_id=row['model'], task_type=row['task_type'], revision=row['revision'],
                restored=row['previous_model'], floor=ROLLBACK_FLOOR, min_live=MIN_LIVE, **live, reason=reason)))
    return out


# ---- the loop ---------------------------------------------------------------------------

async def once(rt, *, now=None, run=None, make_request=None, tenant=PLATFORM) -> dict:
    if not enabled():
        return {'status': 'disabled'}
    missing = [name for name in REQUIRED if not os.environ.get(name, '').strip()]
    if missing:
        return {'status': 'not_configured', 'settings': missing}
    now = now or datetime.now(timezone.utc)
    region = rt.box_region()
    result = {'status': 'ran', 'region': region, 'decisions': []}
    async with rt.pool().acquire() as conn:
        result['decisions'] += await watch(conn, tenant, region)
        result['decisions'] += await graduations(conn, tenant, region)
    result['decisions'] += await settle_probes(rt, tenant, make_request=make_request)
    for product in products(region):
        result['decisions'] += await settle_gold(rt, tenant, product, make_request=make_request)
        result['decisions'] += await gate(rt, tenant, product, make_request=make_request)
    async with rt.pool().acquire() as conn:
        if not await conn.fetchval('SELECT pg_try_advisory_lock($1)', LOCK):
            result['status'] = 'busy'
            return result
        try:
            for product in products(region):
                decision = await retrain(rt, conn, tenant, product, now, run=run)
                result['decisions'].append(decision)
                if decision['action'] in ('submitted', 'claimed'):
                    break  # One paid submission per tick; the next tick reconciles first.
        finally:
            await conn.execute('SELECT pg_advisory_unlock($1)', LOCK)
    return result


async def status(rt, tenant) -> dict:
    region = rt.box_region()
    async with rt.pool().acquire() as conn:
        models = {product: await tervor_registry.list_models(conn, tenant, product) for product in products(region)}
        recent = await decisions(conn, tenant, region)
        all_time, today = await spent(conn, tenant)
    from training_jobs import tervor_bakeoff
    return dict(tenant_id=str(tenant), region=region, enabled=enabled(),
                neutrality=dict(thresholds=tervor_neutrality.THRESHOLDS, version=tervor_neutrality.VERSION),
                code_base_bakeoff=tervor_bakeoff.summary(),
                settings={name: bool(os.environ.get(name, '').strip()) for name in REQUIRED},
                spent_total_usd=str(all_time), spent_today_usd=str(today),
                versions={p: [m['id'] for m in items] for p, items in models.items()}, decisions=recent)


async def loop(rt):
    while enabled():
        try:
            result = await once(rt)
            if result.get('status') == 'not_configured':
                log.warning('Tervor continuous training paused: missing %s', ', '.join(result['settings']))
        except Exception:
            log.warning('Tervor continuous training paused this tick; no uncertain job is repeated.')
        await asyncio.sleep(INTERVAL_SECONDS)
