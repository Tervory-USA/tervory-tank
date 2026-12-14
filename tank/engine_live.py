"""The engine's live proof and the side-by-side comparison, on platform proof tenants only.

The live proof is the 20-run graduation proof (tests/test_engine_learning_proof.py) run
against the deployed engine: run 1 is paid, run 2 recalls memory, run 3 is a cache hit,
graduation follows, runs 10 to 20 cost nothing, and the second proof tenant sees none of
it. Every request goes through Tank's own route, admission, ledger and receipt code.

The side-by-side comparison runs the same prompts through a frontier model directly and
through the engine, and scores both answers with the calibrated DeepEval proof.

Both run only for the tenants named by the settings below and never for a tenant taken
from a request. Each has a daily spend cap, checked against the ledger before every paid
step. Settings are read by name; no value is printed or stored in a result.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import statistics
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

log = logging.getLogger('tank.engine_live')

PROOF_TENANT = 'LIVE_PROOF_TENANT'
OTHER_TENANT = 'LIVE_PROOF_OTHER_TENANT'
PROOF_MODEL = 'LIVE_PROOF_MODEL'
PROOF_CANDIDATE = 'LIVE_PROOF_CANDIDATE'
PROOF_CAP = 'LIVE_PROOF_DAILY_CAP_USD'
FRONTIER_MODELS = 'SIDE_BY_SIDE_FRONTIER_MODELS'
SIDE_CAP = 'SIDE_BY_SIDE_DAILY_CAP_USD'
SIDE_CASES = 'SIDE_BY_SIDE_CASES_PER_PRODUCT'
DEFAULT_PROOF_CAP = Decimal('0.50')
DEFAULT_SIDE_CAP = Decimal('1.00')
DEFAULT_CASES = 5
MAX_CASES = 20

TASK = 'engine.live_proof.classify'
PROOF_AGENT = 'engine-live-proof'
SIDE_AGENT = 'engine-side-by-side'
RUNS = 20
LEARN_AT = 3          # graduation is asked for after runs 1-3, as in the offline proof
FREE_FROM = 10        # runs 10 to 20 must cost nothing
HISTORY = 200         # accepted paid answers the graduation proof replays
# One routed request may also start its receipt's graduation step (a replay and a judge
# call on a cheaper rung). Reserve four bounded calls before every request.
STEP_BOUND = 4
MEMORY_BYTES = 2048   # the most memory recall may add to a request
STALE_S = 3 * 3600
PROMPT = 'Classify: I was charged twice for one order.'
GOLD = ('{"text":"Classify a duplicate charge"}', '"billing"')
SYSTEM = 'Return exactly billing or technical, with no explanation.'
TRIGGERS = ('deploy', 'nightly', 'rollout', 'manual', 'schedule')
STATES = ('running', 'passed', 'failed', 'capped', 'error')
LOCAL_RUNGS = ('local', 'local-large')  # engine_models.LOCAL, smallest first
PRODUCTS = ('tank', 'base', 'tiger', 'market_lab', 'zenas', 'radix', 'tisan', 'rig', 'ghost', 'trigger', 'opli')


class NotConfigured(RuntimeError):
    """A required setting is missing; the message names it, never a value."""


class Capped(RuntimeError):
    """The next paid step would pass the daily cap."""


@dataclass(frozen=True)
class Config:
    tenant: uuid.UUID
    other: uuid.UUID
    model: str
    candidate: str | None
    cap: Decimal


def _uuid(name: str) -> uuid.UUID:
    raw = (os.environ.get(name) or '').strip()
    if not raw:
        raise NotConfigured(f'{name} is not set')
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise NotConfigured(f'{name} is not a tenant UUID') from None


def _cap(name: str, default: Decimal) -> Decimal:
    raw = (os.environ.get(name) or '').strip()
    if not raw:
        return default
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise NotConfigured(f'{name} is not a dollar amount') from None
    if not value.is_finite() or value < 0:
        raise NotConfigured(f'{name} is not a dollar amount')
    return value


def config() -> Config:
    tenant, other = _uuid(PROOF_TENANT), _uuid(OTHER_TENANT)
    if tenant == other:
        raise NotConfigured(f'{PROOF_TENANT} and {OTHER_TENANT} must be two different tenants')
    model = (os.environ.get(PROOF_MODEL) or '').strip()
    if not model:
        raise NotConfigured(f'{PROOF_MODEL} is not set')
    candidate = (os.environ.get(PROOF_CANDIDATE) or '').strip() or None
    return Config(tenant, other, model, candidate, _cap(PROOF_CAP, DEFAULT_PROOF_CAP))


def frontier_models() -> list[str]:
    names = [n.strip() for n in (os.environ.get(FRONTIER_MODELS) or '').split(',') if n.strip()]
    if not names:
        raise NotConfigured(f'{FRONTIER_MODELS} is not set')
    return list(dict.fromkeys(names))


def cases_per_product() -> int:
    raw = (os.environ.get(SIDE_CASES) or '').strip()
    if not raw:
        return DEFAULT_CASES
    if not raw.isdigit() or not 1 <= int(raw) <= MAX_CASES:
        raise NotConfigured(f'{SIDE_CASES} must be a whole number from 1 to {MAX_CASES}')
    return int(raw)


def _today() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


async def spent_today(rt, tenants, agent: str) -> Decimal:
    """Today's ledger spend (UTC day) for one runner's own requests on these tenants."""
    total = Decimal(0)
    for tenant in tenants:
        async with _scoped(rt.pool(), tenant, readonly=True) as conn:
            value = await conn.fetchval('''SELECT coalesce(sum(cost_usd),0) FROM tank.ledger
                WHERE tenant_id=$1 AND agent=$2 AND ts>=$3''', tenant, agent, _today())
        total += Decimal(str(value or 0))
    return total


@asynccontextmanager
async def _scoped(pool, tenant, *, readonly=False):
    """One transaction bound to one tenant, so a tenant RLS rollout covers every statement."""
    from tenant_db import tenant_transaction
    options = {'readonly': True} if readonly else {}
    async with tenant_transaction(pool, **options) as conn:
        await conn.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
        yield conn


class Budget:
    """Checks the daily cap before every paid step, from the ledger plus a call's upper bound."""

    def __init__(self, rt, tenants, agent, cap: Decimal):
        self.rt, self.tenants, self.agent, self.cap = rt, tuple(tenants), agent, cap

    async def upper(self, model: str, messages: list[dict], max_tokens: int) -> Decimal:
        prices = await self.rt._batch_price(model)
        padded = [*messages, {'role': 'system', 'content': 'x' * MEMORY_BYTES}]
        return Decimal(str(self.rt._call_upper(padded, max_tokens, prices)))

    async def spent(self) -> Decimal:
        return await spent_today(self.rt, self.tenants, self.agent)

    async def reserve(self, bound: Decimal) -> None:
        spent = await self.spent()
        if spent + bound > self.cap:
            raise Capped(f'the next step could spend up to ${bound:.6f}; ${spent:.6f} of the '
                         f'${self.cap:.2f} daily cap is already spent')


def _signed_in(tenant: uuid.UUID, user: str):
    import product_identity
    actor = SimpleNamespace(tenant_id=tenant, user_id=user, founder=False, tenant_admin=False, role='member')
    return product_identity.current.set(product_identity.user_from_actor(actor))


THROTTLE_WAITS = (15, 45, 90)  # seconds between retries when a provider answers 429


def throttled(exc: HTTPException) -> bool:
    """Tank's 502 for an upstream 429 (the provider's rate limit), not any other failure."""
    upstream = exc.detail.get('upstream') if isinstance(exc.detail, dict) else None
    error = upstream.get('error') if isinstance(upstream, dict) else None
    return exc.status_code == 502 and isinstance(error, dict) and str(error.get('code')) == '429'


async def ledger_model(rt, tenant: uuid.UUID, detail: Any) -> str | None:
    """The model a failed call went to, from its ledger row, so the reason names it."""
    try:
        ledger_id = uuid.UUID(str(detail.get('ledger_id'))) if isinstance(detail, dict) else None
    except ValueError:
        return None
    if ledger_id is None:
        return None
    async with _scoped(rt.pool(), tenant, readonly=True) as conn:
        return await conn.fetchval('SELECT model FROM tank.ledger WHERE id=$1 AND tenant_id=$2', ledger_id, tenant)


async def ask(rt, tenant: uuid.UUID, task_type: str, messages: list[dict], *, user: str, agent: str) -> dict:
    """One request through Tank's own route, as a signed-in member of that tenant."""
    import product_identity
    req = rt.RouteRequest(tenant_id=tenant, task_type=task_type, agent=agent,
                          messages=[rt.Message(**m) for m in messages])
    for attempt in range(len(THROTTLE_WAITS) + 1):
        token = _signed_in(tenant, user)
        try:
            answer = await rt.route(req, caller=None)
            break
        except HTTPException as exc:
            if attempt == len(THROTTLE_WAITS) or not throttled(exc):
                raise
        finally:
            product_identity.current.reset(token)
        # A provider's rate limit passes; the proof waits instead of failing the release.
        await asyncio.sleep(THROTTLE_WAITS[attempt])
    if not isinstance(answer, rt.RouteResponse):
        raise RuntimeError('The proof request was queued instead of answered')
    return answer.model_dump(mode='json')


def _run_row(index: int, answer: dict) -> dict:
    engine = answer.get('engine') or {}
    would = engine.get('would_have_cost_usd')
    return {'run': index, 'model': answer['model'], 'rung': answer['rung'], 'rung_name': engine.get('rung'),
            'cache_layer': answer.get('cache_layer') or ('cache' if answer['rung'] == 4 else None),
            'memory_hits': engine.get('memory_hits', 0), 'cost_usd': float(answer.get('cost_usd') or 0),
            'would_have_cost_usd': None if would is None else float(would), 'ledger_id': answer['ledger_id']}


# ---------------------------------------------------------------- live proof

# The proof task's own paid seats, as paid_steps names them (route, graduation replay, judge, shadow).
OWN_TASKS = (TASK, TASK + '#engine-eval', TASK + '#engine-shadow', TASK + '#engine-judge',
             TASK + '.benchmark', TASK + '.revalidation', TASK + '.shadow')


async def approve_own_steps(conn, tenant: uuid.UUID, models: list[str]) -> None:
    """Set the proof task's paid steps to Auto on a proof tenant, and only those steps.

    The proof tenants exist for the proof alone, and the proof's daily cap (checked before every
    paid call) bounds what Auto can spend. Every other step on the tenant stays as its admin set it.
    """
    import paid_steps
    for task in OWN_TASKS:
        for model in models:
            step = paid_steps.model_step(task, model)
            await paid_steps.register(conn, step, paid_steps.product(task), 'model', 'tank.engine_live',
                                      task=task, model=model)
            changed = await conn.fetchval("""INSERT INTO tank.paid_step_settings(tenant_id,step_id,mode,updated_by)
                VALUES($1,$2,'auto',$3) ON CONFLICT(tenant_id,step_id) DO UPDATE
                SET mode='auto',updated_by=EXCLUDED.updated_by,updated_at=now()
                WHERE tank.paid_step_settings.mode<>'auto' RETURNING 1""", tenant, step, PROOF_AGENT)
            if changed:
                await conn.execute("""INSERT INTO tank.paid_step_settings_log(tenant_id,step_id,mode,by_user)
                    VALUES($1,$2,'auto',$3)""", tenant, step, PROOF_AGENT)


async def prepare(rt, cfg: Config, marker: str | None) -> None:
    """The proof task on both proof tenants only.

    History is recorded under the plain prompt; the proof's runs use a marked prompt, a
    fresh policy revision, so every proof starts on the paid rung with nothing graduated.
    The candidate is registered only for the marked runs, after history exists.
    """
    prompt = f'{SYSTEM} Proof {marker}.' if marker else SYSTEM
    models = sorted({row['name'] for row in await rt.list_models()} | {cfg.model})
    for tenant in (cfg.tenant, cfg.other):
        async with _scoped(rt.pool(), tenant) as conn:
            updated = await conn.execute('''UPDATE tank.policy SET model=$3,system_prompt=$4,max_tokens_out=32,
                    cache_scope='tenant',acceptance_window_s=0,updated_at=now()
                WHERE task_type=$1 AND tenant_id=$2''', TASK, tenant, cfg.model, prompt)
            if updated == 'UPDATE 0':
                await conn.execute('''INSERT INTO tank.policy(task_type,tenant_id,model,system_prompt,max_tokens_out,
                        cache_scope,acceptance_window_s) VALUES($1,$2,$3,$4,32,'tenant',0)''',
                    TASK, tenant, cfg.model, prompt)
            await approve_own_steps(conn, tenant, models)
            if not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM tank.evals WHERE tenant_id=$1 AND task_type=$2)',
                                       tenant, TASK):
                await conn.execute('''INSERT INTO tank.evals(tenant_id,task_type,input,expected)
                    VALUES($1,$2,$3::jsonb,$4::jsonb)''', tenant, TASK, *GOLD)
    if cfg.candidate and marker:
        roster = {row['name'] for row in await rt.list_models()}
        if cfg.candidate not in roster or rt.is_build_only_model(cfg.candidate):
            raise NotConfigured(f'{PROOF_CANDIDATE} is not on the serving roster')
        async with _scoped(rt.pool(), cfg.tenant) as conn:
            await conn.execute('''INSERT INTO tank.engine_candidates(tenant_id,region,task_type,model,checkpoint)
                VALUES($1,$2,$3,$4,$5) ON CONFLICT(tenant_id,region,task_type,model) DO NOTHING''',
                cfg.tenant, rt.box_region(), TASK, cfg.candidate, '0' * 64)


async def accepted_history(rt, tenant: uuid.UUID, model: str) -> int:
    async with _scoped(rt.pool(), tenant, readonly=True) as conn:
        return await conn.fetchval('''SELECT count(*) FROM tank.ledger WHERE tenant_id=$1 AND region=$2
            AND task_type=$3 AND model=$4 AND outcome='delivered' AND NOT cache_hit
            AND feedback IS DISTINCT FROM 'rejected' AND (feedback='accepted' OR accept_after<=now())''',
            tenant, rt.box_region(), TASK, model)


async def seed_history(rt, cfg: Config, budget: Budget, stamp: str) -> int:
    """Top accepted paid history up to 200 distinct answers; earlier proofs' history counts."""
    have = await accepted_history(rt, cfg.tenant, cfg.model)
    added = 0
    for i in range(max(0, HISTORY - have)):
        messages = [{'role': 'user', 'content': f'Classify charge event {stamp}-{i}: a duplicate charge.'}]
        await budget.reserve(STEP_BOUND * await budget.upper(cfg.model, messages, 32))
        await ask(rt, cfg.tenant, TASK, messages, user='live-proof-history', agent=PROOF_AGENT)
        added += 1
    return added


async def learn(rt, tenant: uuid.UUID) -> dict:
    import engine_admin
    return await engine_admin.replay(rt, engine_admin.Replay(tenant_id=tenant, task_type=TASK, limit=HISTORY))


def _task_row(status: dict) -> dict | None:
    return next((row for row in status['tasks'] if row['task_type'] == TASK), None)


async def free_model(rt, model: str) -> bool:
    """The roster prices this model at $0 in and out (a local model on the servers)."""
    row = next((r for r in await rt.list_models() if r['name'] == model), {})
    return all(isinstance(row.get(k), (int, float)) and row[k] == 0 for k in ('input_usd_per_m', 'output_usd_per_m'))


def check(name: str, passed: bool, detail: str) -> dict:
    return {'name': name, 'passed': bool(passed), 'detail': detail}


def graduated(runs: list[dict], graduation: dict | None, free: bool) -> dict:
    state = (graduation or {}).get('state')
    detail = 'state ' + str(state) + ('; ' + str(graduation.get('reason')) if graduation and graduation.get('reason') else '')
    if state == 'graduated':
        return check('graduation', True, detail)
    # A free baseline's ladder may already serve its smallest local rung from run 1, because that
    # rung passed the task's gold evals: nothing is left to graduate to, and every run shows it.
    served = (graduation or {}).get('serving_model')
    rungs = [r['model'] for r in runs if r['rung'] != 4]
    early = free and served in LOCAL_RUNGS[:1] and bool(rungs) and set(rungs) == {served}
    return check('graduation', early, f'{served} passed the gold evals and served from run 1' if early else detail)


def verdict(runs: list[dict], graduation: dict | None, foreign: dict | None, theirs: dict | None,
            free: bool = False) -> list[dict]:
    """The proof's checks. A free baseline (a local model priced $0) has no money to save, so
    run 1 and the second tenant are checked for no memory and no cache instead of for a price,
    and runs 10-20 must be served by the graduated model rather than merely cost nothing."""
    first, second, third = (runs + [None] * 3)[:3]
    tail = [r for r in runs if r['run'] >= FREE_FROM]
    served = (graduation or {}).get('serving_model')
    if free:
        opening = check('run 1 answers with no memory or cache',
                        bool(first) and first['memory_hits'] == 0 and first['rung'] != 4,
                        f"model {first['model']}, ${first['cost_usd']} (free baseline)" if first else 'no first run')
    else:
        opening = check('run 1 is paid', bool(first) and first['cost_usd'] > 0 and first['memory_hits'] == 0,
                        'first answer paid with no memory' if first else 'no first run')
    checks = [
        opening,
        check('run 2 recalls memory', bool(second) and second['memory_hits'] >= 1 and second['rung'] != 4,
              f"memory hits {second['memory_hits']}" if second else 'no second run'),
        check('run 3 is a cache hit at $0', bool(third) and third['rung'] == 4 and third['cost_usd'] == 0,
              f"rung {third['rung']}, ${third['cost_usd']}" if third else 'no third run'),
        graduated(runs, graduation, free),
        check('runs 10-20 cost $0', len(tail) == RUNS - FREE_FROM + 1 and all(r['cost_usd'] == 0 for r in tail),
              f"{sum(1 for r in tail if r['cost_usd'] > 0)} of {len(tail)} paid"),
    ]
    if free:
        moved = bool(served) and len(tail) == RUNS - FREE_FROM + 1 and all(
            r['model'] == served or r['rung'] == 4 for r in tail)
        checks.append(check('runs 10-20 are served by the graduated model', moved,
                            f'serving {served}' if served else 'no graduated model'))
    isolated = (bool(foreign) and (free or foreign['cost_usd'] > 0)
                and foreign['memory_hits'] == 0 and foreign['rung'] != 4)
    learning = (theirs or {}).get('learning') or {}
    if theirs is not None:
        isolated = isolated and theirs.get('graduations', 0) == 0
        if learning:
            isolated = isolated and learning.get('proof') is None and learning.get('cache_hits_by_layer', {}).get('C2', 0) == 0
    seen = ('no memory, no cache, no graduation' if free else 'paid, no memory, no cache, no graduation')
    checks.append(check('second proof tenant sees nothing', isolated,
                        seen if isolated else 'the second tenant saw the first tenant'))
    return checks


def totals(runs: list[dict]) -> dict:
    cost = sum(r['cost_usd'] for r in runs)
    would = sum(r['would_have_cost_usd'] or 0 for r in runs)
    return {'cost_usd': round(cost, 8), 'would_have_cost_usd': round(would, 8), 'saved_usd': round(max(0., would - cost), 8)}


async def ledger_check(rt, tenant: uuid.UUID, runs: list[dict]) -> dict:
    import savings_ledger
    if not savings_ledger.enabled():
        return {'enabled': False}
    chain = await savings_ledger.verify(rt.pool(), tenant)
    recorded = {str(r['ledger_id']) for r in await savings_ledger.rows(rt.pool(), tenant)}
    missing = [r['run'] for r in runs if r['ledger_id'] not in recorded]
    return {'enabled': True, 'intact': chain['intact'], 'rows': chain['rows'], 'missing_runs': missing}


async def prove(rt, cfg: Config, run_id: uuid.UUID) -> dict:
    stamp = run_id.hex[:12]
    budget = Budget(rt, (cfg.tenant, cfg.other), PROOF_AGENT, cfg.cap)
    result: dict[str, Any] = {'task_type': TASK, 'runs': [], 'checks': [], 'graduation': None}
    user = 'live-proof-' + stamp
    messages = [{'role': 'user', 'content': PROMPT}]
    step, step_tenant = 'prepare', cfg.tenant
    try:
        await prepare(rt, cfg, None)
        step = 'history'
        result['history_added'] = await seed_history(rt, cfg, budget, stamp)
        step = 'prepare'
        await prepare(rt, cfg, stamp)
        bound = STEP_BOUND * await budget.upper(cfg.model, messages, 32)
        for i in range(RUNS):
            if i == LEARN_AT:
                # Replay may judge and run the candidate on every recorded answer.
                await budget.reserve(bound * HISTORY / STEP_BOUND)
                step = 'graduation'
                result['graduation'] = await learn(rt, cfg.tenant)
            await budget.reserve(bound)
            step = f'run {i + 1}'
            result['runs'].append(_run_row(i + 1, await ask(rt, cfg.tenant, TASK, messages, user=user, agent=PROOF_AGENT)))
        await budget.reserve(bound)
        step, step_tenant = 'other tenant run', cfg.other
        foreign = _run_row(0, await ask(rt, cfg.other, TASK, messages, user=user, agent=PROOF_AGENT))
        result['foreign'] = foreign
    except HTTPException as exc:
        # Name the step and the model, so a failed release says where it stopped.
        model = await ledger_model(rt, step_tenant, exc.detail)
        where = f'{step}' + (f', model {model}' if model else '')
        raise HTTPException(exc.status_code, {**exc.detail, 'step': where} if isinstance(exc.detail, dict)
                            else f'{exc.detail} ({where})') from exc
    except Capped as exc:
        result.update(totals(result['runs']))
        result['reason'] = str(exc)
        result['state'] = 'capped'
        return result
    import engine_admin
    mine = _task_row(await engine_admin.engine_status(rt, cfg.tenant))
    theirs = _task_row(await engine_admin.engine_status(rt, cfg.other))
    result['status'] = {key: mine.get(key) for key in ('rung', 'model', 'requests', 'cache_hits', 'graduations',
                                                       'cost_usd', 'would_have_cost_usd', 'saved_usd')} if mine else None
    if mine and mine.get('learning'):
        learning = mine['learning']
        result['status']['cache_hits_by_layer'] = learning.get('cache_hits_by_layer')
    result['free_baseline'] = await free_model(rt, cfg.model)
    result['checks'] = verdict(result['runs'], result['graduation'], foreign, theirs, result['free_baseline'])
    result['ledger'] = await ledger_check(rt, cfg.tenant, result['runs'])
    if result['ledger'].get('enabled'):
        good = result['ledger']['intact'] and not result['ledger']['missing_runs']
        result['checks'].append(check('savings ledger has every run', good,
                                      'chain intact' if good else 'missing runs or a broken chain'))
    result.update(totals(result['runs']))
    result['spent_today_usd'] = float(await budget.spent())
    result['state'] = 'passed' if all(c['passed'] for c in result['checks']) else 'failed'
    return result


# ---------------------------------------------------------------- side by side

def _messages(value: Any, instruction: str | None = None) -> list[dict]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, dict) and isinstance(value.get('messages'), list):
        return [{'role': m['role'], 'content': str(m['content'])} for m in value['messages']]
    if isinstance(value, dict) and isinstance(value.get('text'), str):
        return [{'role': 'user', 'content': value['text']}]
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)
    return [{'role': 'user', 'content': (instruction + '\n\n' if instruction else '') + text}]


def _reference(value: Any) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)


async def prompt_sets(rt, product: str | None, per_product: int) -> list[dict]:
    """Checked, non-holdout platform gold per product, and Opli's public coding tasks.

    Holdout gold and Opli's gold split stay sealed: they are never sent to a model here.
    """
    import gold
    import tervor_code
    cases: list[dict] = []
    if product != 'opli':
        async with rt.pool().acquire() as conn:
            rows = await conn.fetch('''SELECT g.agent,g.skill_id,g.input,g.expected,coalesce(nullif(s.task_type,''),g.skill_id) AS task_type
                FROM tank.gold_examples g LEFT JOIN LATERAL (SELECT task_type FROM tank.skills
                    WHERE id=g.skill_id ORDER BY version DESC LIMIT 1) s ON true
                WHERE g.tenant_id=$1 AND g.region=$2 AND g.status='checked' AND NOT g.holdout
                  AND ($3::text IS NULL OR g.agent=$3) ORDER BY g.agent,g.skill_id,g.input_hash''',
                gold.PLATFORM_TENANT, rt.box_region(), product)
        counts: dict[str, int] = {}
        for row in rows:
            if counts.get(row['agent'], 0) >= per_product:
                continue
            counts[row['agent']] = counts.get(row['agent'], 0) + 1
            cases.append({'product': row['agent'], 'task_type': row['task_type'], 'source': 'gold',
                          'messages': _messages(row['input']), 'reference': _reference(row['expected'])})
    if product in (None, 'opli'):
        opli = [c for c in tervor_code.load()['cases'] if c['split'] != 'gold'][:per_product]
        for case in opli:
            instruction = case['input'].get('instruction', '')
            cases.append({'product': 'opli', 'task_type': 'opli.' + case['category'], 'source': 'opli coding task',
                          'messages': _messages({'files': case['input']['files']}, instruction),
                          'reference': _reference(case['expected'])})
    return cases


async def direct(rt, tenant: uuid.UUID, case: dict, model: str, policy: dict) -> dict:
    """The frontier model with no engine: no memory, cache, ladder or candidate."""
    import engine_memory
    messages = case['messages']
    if policy.get('system_prompt'):
        messages = [{'role': 'system', 'content': policy['system_prompt']}, *messages]
    req = rt.RouteRequest(tenant_id=tenant, task_type=case['task_type'] + '#side-by-side', agent=SIDE_AGENT,
                          priority='standard', messages=[rt.Message(**m) for m in messages])
    selected = {**policy, 'model': model, 'rung': 1, 'system_prompt': '', 'cache_scope': 'none',
                'semantic_cache': False, 'candidate_model': None, 'shadow_rate': 0, 'fallbacks': []}
    import paid_steps
    run = paid_steps.Run(tenant, uuid.uuid4(), paid_steps.fingerprint(['side-by-side', req.model_dump(mode='json')]))
    with engine_memory.memory_scope(False), paid_steps.run_scope(run):
        answer = await rt._run_route(req, caller=None, _paid_policy=selected)
    if answer.model != model:
        raise RuntimeError('The direct call returned from a different model')
    return answer.model_dump(mode='json')


async def judged(rt, tenant: uuid.UUID, case: dict, policy: dict, answer: dict) -> dict:
    import engine_quality
    req = rt.RouteRequest(tenant_id=tenant, task_type=case['task_type'], agent=SIDE_AGENT,
                          messages=[rt.Message(**m) for m in case['messages']])
    result = await engine_quality.assess(rt, req, policy, answer['model'], case['messages'],
                                         case['reference'], answer['content'])
    return {'passed': bool(result.get('passed')), 'scores': result.get('scores'),
            'judge': result.get('judge'), 'judge_cost_usd': float(result.get('cost_usd') or 0),
            'reason': result.get('reason')}


def summarize(samples: list[dict]) -> dict:
    """Per task type and arm: quality means, pass rate, cost and latency."""
    out: dict[str, dict[str, Any]] = {}
    for sample in samples:
        arms = out.setdefault(sample['task_type'], {})
        arm = arms.setdefault(sample['arm'], {'samples': 0, 'passed': 0, 'scored': 0, 'cost_usd': 0., 'latency_ms': [],
                                              'correctness': [], 'faithfulness': [], 'task': []})
        arm['samples'] += 1
        arm['cost_usd'] += sample['cost_usd']
        arm['latency_ms'].append(sample['latency_ms'])
        scores = sample['quality'].get('scores')
        if scores:
            arm['scored'] += 1
            arm['passed'] += sample['quality']['passed']
            for key in ('correctness', 'faithfulness', 'task'):
                arm[key].append(float(scores[key]))
    for arms in out.values():
        for arm in arms.values():
            latencies = arm.pop('latency_ms')
            arm['latency_ms_p50'] = statistics.median(latencies) if latencies else None
            arm['latency_ms_mean'] = round(statistics.fmean(latencies), 1) if latencies else None
            arm['cost_usd'] = round(arm['cost_usd'], 8)
            arm['cost_usd_per_sample'] = round(arm['cost_usd'] / arm['samples'], 8) if arm['samples'] else None
            for key in ('correctness', 'faithfulness', 'task'):
                values = arm.pop(key)
                arm[key] = round(statistics.fmean(values), 4) if values else None
            arm['pass_rate'] = round(arm['passed'] / arm['scored'], 4) if arm['scored'] else None
    return out


async def compare(rt, run_id: uuid.UUID, product: str | None) -> dict:
    cfg = config()
    frontier = frontier_models()
    roster = {row['name'] for row in await rt.list_models()}
    unknown = [name for name in frontier if name not in roster or rt.is_build_only_model(name)]
    if unknown:
        raise NotConfigured(f'{FRONTIER_MODELS} names a model that is not on the serving roster')
    tenant, stamp = cfg.tenant, run_id.hex[:12]
    budget = Budget(rt, (tenant,), SIDE_AGENT, _cap(SIDE_CAP, DEFAULT_SIDE_CAP))
    cases = await prompt_sets(rt, product, cases_per_product())
    samples, skipped = [], []
    result: dict[str, Any] = {'product': product, 'frontier_models': frontier, 'cases': len(cases)}
    try:
        for number, case in enumerate(cases):
            try:
                policy = await rt.load_policy(case['task_type'], tenant)
            except HTTPException:
                skipped.append({'task_type': case['task_type'], 'reason': 'no policy for this task type'})
                continue
            arms = [('frontier:' + name, name) for name in frontier] + [('engine', None)]
            for arm, model in arms:
                await budget.reserve(STEP_BOUND * await budget.upper(model or policy['model'], case['messages'],
                                                                      int(policy.get('max_tokens_out') or 1024)))
                try:
                    if model:
                        answer = await direct(rt, tenant, case, model, policy)
                    else:
                        answer = await ask(rt, tenant, case['task_type'], case['messages'],
                                           user=f'side-by-side-{stamp}-{number}', agent=SIDE_AGENT)
                except HTTPException as exc:
                    skipped.append({'task_type': case['task_type'], 'arm': arm,
                                    'reason': f'HTTP {exc.status_code}: {exc.detail}'[:300]})
                    continue
                quality = await judged(rt, tenant, case, policy, answer)
                samples.append({'task_type': case['task_type'], 'product': case['product'], 'source': case['source'],
                                'arm': arm, 'model': answer['model'], 'cost_usd': float(answer.get('cost_usd') or 0),
                                'latency_ms': int(answer.get('latency_ms') or 0), 'quality': quality})
        result['state'] = 'passed'
    except Capped as exc:
        result['state'], result['reason'] = 'capped', str(exc)
    result['by_task_type'] = summarize(samples)
    result['skipped'] = skipped
    result['samples'] = len(samples)
    result['cost_usd'] = round(sum(s['cost_usd'] for s in samples), 8)
    result['judge_cost_usd'] = round(sum(s['quality']['judge_cost_usd'] for s in samples), 8)
    result['spent_today_usd'] = float(await budget.spent())
    if not samples and result['state'] == 'passed':
        result['state'], result['reason'] = 'failed', 'no prompt could be compared'
    return result


# ---------------------------------------------------------------- storage and routes

# Fixed statements per table: no SQL text is ever built at run time.
SQL = {
    'proof': {
        'finish': """UPDATE tank.engine_live_proofs SET state=$3,detail=$4::jsonb,cost_usd=$5,finished_at=now()
            WHERE tenant_id=$1 AND id=$2""",
        'fetch': 'SELECT * FROM tank.engine_live_proofs WHERE tenant_id=$1 AND id=$2',
        'latest': """SELECT * FROM tank.engine_live_proofs WHERE tenant_id=$1 AND region=$2
            AND state<>'running' ORDER BY started_at DESC LIMIT 1""",
        'stale': """UPDATE tank.engine_live_proofs SET state='error',finished_at=now(),
            detail='{"reason":"Tank restarted during this run"}'::jsonb
            WHERE tenant_id=$1 AND state='running' AND started_at<now()-make_interval(secs=>$2)""",
        'running': "SELECT id FROM tank.engine_live_proofs WHERE tenant_id=$1 AND state='running' LIMIT 1",
    },
    'side_by_side': {
        'finish': """UPDATE tank.engine_side_by_side SET state=$3,detail=$4::jsonb,cost_usd=$5,finished_at=now()
            WHERE tenant_id=$1 AND id=$2""",
        'fetch': 'SELECT * FROM tank.engine_side_by_side WHERE tenant_id=$1 AND id=$2',
        'latest': """SELECT * FROM tank.engine_side_by_side WHERE tenant_id=$1 AND region=$2
            AND state<>'running' ORDER BY started_at DESC LIMIT 1""",
        'stale': """UPDATE tank.engine_side_by_side SET state='error',finished_at=now(),
            detail='{"reason":"Tank restarted during this run"}'::jsonb
            WHERE tenant_id=$1 AND state='running' AND started_at<now()-make_interval(secs=>$2)""",
        'running': "SELECT id FROM tank.engine_side_by_side WHERE tenant_id=$1 AND state='running' LIMIT 1",
    },
}


async def _insert(rt, kind: str, tenant: uuid.UUID, run_id: uuid.UUID, trigger: str, commit: str | None,
                  product: str | None = None) -> None:
    async with _scoped(rt.pool(), tenant) as conn:
        if kind == 'proof':
            await conn.execute('''INSERT INTO tank.engine_live_proofs(id,tenant_id,region,trigger,commit_sha,state)
                VALUES($1,$2,$3,$4,$5,'running')''', run_id, tenant, rt.box_region(), trigger, commit)
        else:
            await conn.execute('''INSERT INTO tank.engine_side_by_side(id,tenant_id,region,trigger,product,state)
                VALUES($1,$2,$3,$4,$5,'running')''', run_id, tenant, rt.box_region(), trigger, product)


async def _finish(rt, kind: str, tenant: uuid.UUID, run_id: uuid.UUID, state: str, detail: dict) -> None:
    async with _scoped(rt.pool(), tenant) as conn:
        await conn.execute(SQL[kind]['finish'], tenant, run_id, state, json.dumps(detail, default=str),
            Decimal(str(detail.get('cost_usd') or 0)))


def _row(row) -> dict:
    item = dict(row)
    for key in ('started_at', 'finished_at'):
        item[key] = item[key].isoformat() if item.get(key) else None
    item['id'], item['tenant_id'] = str(item['id']), str(item['tenant_id'])
    item['cost_usd'] = float(item['cost_usd'] or 0)
    item['detail'] = json.loads(item['detail']) if isinstance(item.get('detail'), str) else item.get('detail')
    return item


async def fetch(rt, kind: str, tenant: uuid.UUID, run_id: uuid.UUID) -> dict | None:
    async with _scoped(rt.pool(), tenant, readonly=True) as conn:
        row = await conn.fetchrow(SQL[kind]['fetch'], tenant, run_id)
    return _row(row) if row else None


async def latest(rt, tenant: uuid.UUID) -> dict:
    """The newest finished proof and comparison for one tenant, for the engine status route."""
    out: dict[str, Any] = {'live_proof': None, 'side_by_side': None}
    async with _scoped(rt.pool(), tenant, readonly=True) as conn:
        for key, kind in (('live_proof', 'proof'), ('side_by_side', 'side_by_side')):
            row = await conn.fetchrow(SQL[kind]['latest'], tenant, rt.box_region())
            out[key] = _row(row) if row else None
    return out


async def _execute(rt, kind: str, tenant: uuid.UUID, run_id: uuid.UUID, work) -> None:
    try:
        detail = await work()
        state = detail.pop('state')
    except NotConfigured as exc:
        detail, state = {'reason': str(exc)}, 'error'
    except BaseException as exc:
        import paid_steps
        if isinstance(exc, paid_steps.ApprovalRequired):
            detail, state = {'reason': 'a paid step on the proof tenant needs approval: ' + exc.step_id}, 'error'
        elif isinstance(exc, (HTTPException, RuntimeError, ValueError, OSError, TimeoutError)):
            reason = f'HTTP {exc.status_code}: {exc.detail}' if isinstance(exc, HTTPException) else type(exc).__name__
            detail, state = {'reason': reason}, 'error'
        else:
            await _finish(rt, kind, tenant, run_id, 'error', {'reason': 'stopped'})
            raise
    await _finish(rt, kind, tenant, run_id, state, detail)


class Start(BaseModel):
    model_config = ConfigDict(extra='forbid')
    trigger: str = Field(pattern='^(' + '|'.join(TRIGGERS) + ')$')
    commit: str | None = Field(default=None, pattern=r'^[0-9a-f]{40}$')


class SideStart(BaseModel):
    model_config = ConfigDict(extra='forbid')
    trigger: str = Field(pattern='^(' + '|'.join(TRIGGERS) + ')$')
    product: str | None = Field(default=None, pattern='^(' + '|'.join(PRODUCTS) + ')$')


def register(router, rt) -> None:
    """Workspace-key routes only: no tenant is ever read from the request."""
    import command

    def service(request: Request) -> None:
        # The exact Workspace service key, never an agent key and never a signed-in user.
        if not command.key_matches(request.headers.get('x-tank-key', ''), rt.TANK_API_KEY):
            raise HTTPException(404, 'Not Found')
        if any(request.headers.get(name) for name in ('x-tervory-user', 'x-tervory-tenant', 'x-trigger-signin-token')):
            raise HTTPException(422, 'The proof runs on its own tenants; send no tenant or user')

    async def begin(kind: str, trigger: str, commit: str | None, work, product: str | None = None) -> dict:
        try:
            cfg = config()
        except NotConfigured as exc:
            raise HTTPException(503, str(exc)) from None
        async with _scoped(rt.pool(), cfg.tenant) as conn:
            await conn.execute(SQL[kind]['stale'], cfg.tenant, STALE_S)
            running = await conn.fetchval(SQL[kind]['running'], cfg.tenant)
        if running:
            return {'id': str(running), 'state': 'running', 'already_running': True}
        run_id = uuid.uuid4()
        await _insert(rt, kind, cfg.tenant, run_id, trigger, commit, product)
        task = asyncio.create_task(_execute(rt, kind, cfg.tenant, run_id, lambda: work(cfg, run_id)))
        rt._background.add(task)
        task.add_done_callback(rt._background.discard)
        return {'id': str(run_id), 'state': 'running', 'already_running': False}

    async def answer(kind: str, run_id: uuid.UUID) -> dict:
        try:
            cfg = config()
        except NotConfigured as exc:
            raise HTTPException(503, str(exc)) from None
        row = await fetch(rt, kind, cfg.tenant, run_id)
        if row is None:
            raise HTTPException(404, 'Not Found')
        return row

    @router.get('/live-proof/semantic-cache/{ledger_id}', dependencies=[Depends(service)])
    async def semantic_receipt(ledger_id: uuid.UUID):
        import engine_quality
        import semantic_cache
        from tenant_db import tenant_scope

        if not semantic_cache.semantic_calibration.enabled():
            raise HTTPException(503, 'Semantic calibration is disabled')
        try:
            tenant = _uuid('ENGINE_SEMANTIC_LIVE_TENANT')
            if tenant == rt.PLATFORM_TENANT or any(
                os.environ.get(name) and tenant == _uuid(name) for name in (PROOF_TENANT, OTHER_TENANT)
            ):
                raise NotConfigured('A client tenant is required')
        except NotConfigured as exc:
            raise HTTPException(503, str(exc)) from None
        with tenant_scope(tenant):
            async with _scoped(rt.pool(), tenant, readonly=True) as conn:
                row = await conn.fetchrow("""SELECT l.task_type, l.ts, l.escalation->0->'semantic_calibration' AS proof,
                        r.detail->>'would_have_cost_usd' AS baseline_estimate
                    FROM tank.ledger l LEFT JOIN tank.engine_receipts r
                        ON r.ledger_id=l.id AND r.tenant_id=l.tenant_id AND r.region=l.region
                    WHERE l.tenant_id=$1 AND l.region=$2 AND l.id=$3 AND l.model=$4
                    AND l.rung=4 AND l.cache_hit AND l.cost_usd=0 AND l.cost_status='set'
                    AND l.outcome='delivered' AND l.feedback IS DISTINCT FROM 'rejected'
                    AND l.agent NOT IN ($5,$6)""",
                    tenant, rt.box_region(), ledger_id, semantic_cache.CANDIDATE, PROOF_AGENT, SIDE_AGENT)
        if not row or not row['proof']:
            raise HTTPException(404, 'No calibrated receipt')
        proof = row['proof'] if isinstance(row['proof'], dict) else json.loads(row['proof'])
        if (proof['quality_revision'] != engine_quality.revision(row['task_type'])
                or proof['encoder'] != semantic_cache.ENCODER_ID or proof['samples'] < 200
                or not .99 <= proof['agreement'] <= 1
                or not semantic_cache.THRESHOLD <= proof['threshold'] <= proof['similarity'] <= 1):
            raise HTTPException(409, 'Receipt lacks current calibration evidence')
        return {'ledger_id': ledger_id, 'timestamp': row['ts'], 'cost_usd': 0,
                'estimated_baseline_usd': row['baseline_estimate'],
                **{k: proof[k] for k in ('threshold', 'similarity', 'samples', 'agreement')}}

    @router.post('/live-proof/runs', dependencies=[Depends(service)])
    async def start_proof(body: Start):
        return await begin('proof', body.trigger, body.commit, lambda cfg, run_id: prove(rt, cfg, run_id))

    @router.get('/live-proof/runs/{run_id}', dependencies=[Depends(service)])
    async def read_proof(run_id: uuid.UUID):
        return await answer('proof', run_id)

    @router.post('/side-by-side/runs', dependencies=[Depends(service)])
    async def start_side(body: SideStart):
        return await begin('side_by_side', body.trigger, None,
                           lambda cfg, run_id: compare(rt, run_id, body.product), body.product)

    @router.get('/side-by-side/runs/{run_id}', dependencies=[Depends(service)])
    async def read_side(run_id: uuid.UUID):
        return await answer('side_by_side', run_id)
