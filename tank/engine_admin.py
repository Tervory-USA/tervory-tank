"""Founder registration for a served trained checkpoint; registration never promotes."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from command import Actor, identity, require_founder
from tervor_serving import Serving


class Candidate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tenant_id: uuid.UUID
    task_type: str = Field(min_length=1, max_length=200)
    model: str = Field(min_length=1, max_length=200)
    checkpoint: str = Field(pattern=r'^[a-f0-9]{64}$')
    serving: Serving | None = None


def build_router(rt):
    router = APIRouter(prefix='/v1/engine', tags=['engine'])
    __import__('codebase_index').register(router, rt, identity, require_founder)
    # Live proof and side-by-side runs: Workspace service key only, proof tenants from settings.
    __import__('engine_live').register(router, rt)

    @router.get('/status')
    async def status(tenant_id: uuid.UUID, actor: Actor = Depends(identity)):
        require_founder(actor)
        return await engine_status(rt, tenant_id)

    @router.get('/tervor')
    async def tervor(tenant_id: uuid.UUID, actor: Actor = Depends(identity)):
        """Continuous training state: versions, spend and every logged decision."""
        require_founder(actor)
        from training_jobs import tervor_continuous
        return await tervor_continuous.status(rt, tenant_id)

    @router.post('/candidates')
    async def register(body: Candidate, actor: Actor = Depends(identity)):
        require_founder(actor)
        if body.model.startswith('tervor-'):
            import tervor_serving
            return await tervor_serving.register(rt, body)
        roster = {row['name']: row for row in await rt.list_models()}
        if body.model not in roster or rt.is_build_only_model(body.model):
            raise HTTPException(422, 'Candidate must be on the serving roster')
        await rt.load_policy(body.task_type, body.tenant_id)
        async with rt.pool().acquire() as conn:
            await conn.execute('''INSERT INTO tank.engine_candidates(tenant_id,region,task_type,model,checkpoint)
                VALUES($1,$2,$3,$4,$5) ON CONFLICT(tenant_id,region,task_type,model)
                DO UPDATE SET checkpoint=excluded.checkpoint,created_at=now()''',
                body.tenant_id, rt.box_region(), body.task_type, body.model, body.checkpoint)
        return {'state': 'candidate', 'model': body.model, 'checkpoint': body.checkpoint}

    # BEGIN ENGINE LEARNING: each route answers exactly like main (404) until its setting is true.
    # The setting is checked before identity and validation, so an unset setting
    # answers every caller exactly as an unknown path does.
    @router.get('/shadow-coverage', dependencies=[Depends(coverage_gate)])
    async def shadow_coverage(tenant_id: uuid.UUID, actor: Actor = Depends(identity)):
        require_founder(actor)
        return await __import__('engine_coverage').listing(rt, tenant_id)

    @router.post('/learn', dependencies=[Depends(replay_gate)])
    async def learn(body: Replay, actor: Actor = Depends(identity)):
        require_founder(actor)
        return await replay(rt, body)
    # END ENGINE LEARNING

    return router


REPLAY_SETTING = 'ENGINE_LEARNING_REPLAY_ENABLED'


def replay_enabled():
    return __import__('os').environ.get(REPLAY_SETTING) == 'true'


def coverage_gate():
    if not __import__('engine_coverage').enabled():
        raise HTTPException(404, 'Not Found')


def replay_gate():
    if not replay_enabled():
        raise HTTPException(404, 'Not Found')


class Replay(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tenant_id: uuid.UUID
    task_type: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=200, ge=1, le=200)


async def replay(rt, body):
    """Replay one tenant's accepted recorded traffic now, through the same proof as every request."""
    import engine_ladder
    import graduate
    import paid_steps
    req = rt.RouteRequest(tenant_id=body.tenant_id, task_type=body.task_type,
                          messages=[rt.Message(role='user', content='engine learning replay')])
    policy = await rt.load_policy(body.task_type, body.tenant_id)
    if rt.is_build_only_model(policy['model']):
        raise HTTPException(409, 'Build-only policies never enter the serving ladder')
    run = paid_steps.Run(body.tenant_id, uuid.uuid4(), paid_steps.fingerprint(['engine-replay', body.model_dump(mode='json')]))
    with paid_steps.run_scope(run):
        selected = await engine_ladder.select(rt, req, policy)
        result = await graduate.engine_tick(rt, req, selected, limit=body.limit)
        after = await engine_ladder.select(rt, req, policy)
    return {**result, 'serving_model': after['model'], 'serving_rung': engine_ladder.rung(after['model'])}


# The agreed switch-on order (the same list as ops/servers/release.py; tests keep them equal).
SWITCH_ORDER = tuple('ENGINE_' + name + '_ENABLED' for name in (
    'LEDGER', 'STATUS_NUMBERS', 'C1', 'C4', 'C5_ALL_PROVIDERS', 'SHARED_WORK', 'IDEMPOTENCY',
    'CODE_GATE', 'CODE_PROGRESS', 'CODE_TOOL_LIMITS', 'CODE_PREFLIGHT', 'CODE_SPIN',
    'CODE_SLICING', 'CODE_OUTPUT_CAPS', 'CODE_TENANT_CAPS', 'CODE_FIX_MEMORY',
    'CODE_ROLLBACK', 'CODE_DIFFS', 'CODE_ADMISSION', 'ROUTER_LATENCY', 'ROUTER',
    'SHADOW_COVERAGE', 'LEARNING_REPLAY', 'ROLLBACK', 'I8', 'SEMANTIC_CALIBRATION', 'STRIPE_METERING'))
# Read as the older literal '1'; every other switch is the literal 'true'.
SWITCH_ONE = frozenset({'ENGINE_C1_ENABLED', 'ENGINE_C4_ENABLED', 'ENGINE_I8_ENABLED'})


def switches() -> dict:
    """Which engine switches this Tank runs with, and the rollout step reached (names only)."""
    import os
    on = [name for name in SWITCH_ORDER
          if os.environ.get(name) == ('1' if name in SWITCH_ONE else 'true')]
    steps = [name.removeprefix('ENGINE_').removesuffix('_ENABLED') for name in on]
    return {'on': steps, 'reached': steps[-1] if steps else None,
            'in_order': on == list(SWITCH_ORDER[:len(on)])}


async def engine_status(rt, tenant_id):
    import engine_ladder
    import engine_tracing
    import engine_runtime
    async with rt.pool().acquire() as conn:
        tasks = await conn.fetch('''SELECT task_type FROM tank.policy WHERE tenant_id=$1 OR tenant_id IS NULL
            UNION SELECT task_type FROM tank.engine_state WHERE tenant_id=$1 AND region=$2
            UNION SELECT task_type FROM tank.engine_receipts WHERE tenant_id=$1 AND region=$2''', tenant_id, rt.box_region())
        states = await conn.fetch('''SELECT task_type,model FROM tank.engine_state
            WHERE tenant_id=$1 AND region=$2''', tenant_id, rt.box_region())
        receipts = await conn.fetch('''SELECT r.task_type,count(*) AS requests,
            count(*) FILTER(WHERE (r.detail->>'memory_hits')::integer>0) AS memory_hits,
            count(*) FILTER(WHERE l.cache_hit) AS cache_hits,
            coalesce(sum((r.detail->>'would_have_cost_usd')::numeric),0) AS would_have_cost_usd
            FROM tank.engine_receipts r JOIN tank.ledger l ON l.id=r.ledger_id AND l.tenant_id=r.tenant_id
            WHERE r.tenant_id=$1 AND r.region=$2 GROUP BY r.task_type''', tenant_id, rt.box_region())
        costs = await conn.fetch('''SELECT split_part(task_type,'#engine-',1) AS task_type,
            coalesce(sum(cost_usd),0) AS cost_usd,
            coalesce(sum(cost_usd) FILTER(WHERE task_type LIKE '%#engine-%'),0) AS evaluation_cost_usd
            FROM tank.ledger l WHERE l.tenant_id=$1 AND l.region=$2
              AND (l.task_type LIKE '%#engine-eval' OR l.task_type LIKE '%#engine-shadow' OR l.task_type LIKE '%#engine-judge'
                   OR EXISTS (SELECT 1 FROM tank.engine_receipts r
                       WHERE r.tenant_id=l.tenant_id AND r.region=l.region AND r.ledger_id=l.id))
            GROUP BY split_part(task_type,'#engine-',1)''',
            tenant_id, rt.box_region())
        moves = await conn.fetch('''SELECT task_type,count(*) AS graduations FROM tank.engine_graduations
            WHERE tenant_id=$1 AND region=$2 GROUP BY task_type''', tenant_id, rt.box_region())
    current = {r['task_type']: r['model'] for r in states}
    usage, spend, graduations = ({r['task_type']: dict(r) for r in rows} for rows in (receipts, costs, moves))
    result = []
    roster = {r['name']: r for r in await rt.list_models()}
    cache_usage = await __import__('cache_metrics').status(rt, tenant_id)
    import engine_numbers
    numbers = await engine_numbers.collect(rt, tenant_id) if engine_numbers.enabled() else {}
    for name in sorted({r['task_type'] for r in tasks} | numbers.keys()):
        model = current.get(name)
        rung = engine_ladder.rung(model) if model else 'unselected'
        if model and rung == 'frontier' and all(roster.get(model, {}).get(k) == 0 for k in ('input_usd_per_m', 'output_usd_per_m')):
            rung = 'local trained'
        if model and not engine_runtime.available(model):
            rung = 'offline'
        row = {'task_type': name, 'model': model, 'rung': rung, 'local_status': engine_runtime.local_status(), 'requests': 0, 'memory_hits': 0,
               'cache_hits': 0, 'graduations': 0, 'cost_usd': 0., 'evaluation_cost_usd': 0.,
               'would_have_cost_usd': 0., **usage.get(name, {}), **spend.get(name, {}), **graduations.get(name, {})}
        for key in ('cost_usd', 'evaluation_cost_usd', 'would_have_cost_usd'):
            row[key] = float(row[key])
        row['saved_usd'] = max(0., row['would_have_cost_usd'] - row['cost_usd'])
        row['traces_url'] = engine_tracing.traces_url(tenant_id, name)
        row['cache_layers'] = cache_usage.get(name, __import__('cache_metrics').empty())
        result.append(row)
    if numbers:
        result = [engine_numbers.attach(row, numbers) for row in result]
    # The newest live proof and side-by-side run for this tenant (both None for every client tenant).
    live = await __import__('engine_live').latest(rt, tenant_id)
    return {'tenant_id': str(tenant_id), 'region': rt.box_region(), 'local_status': engine_runtime.local_status(),
            'tasks': result, 'engine_switches': switches(), **live}
