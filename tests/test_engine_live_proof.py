"""The live proof and side-by-side runners: real Tank HTTP and SQL, fake models, proof tenants only."""
import asyncio
import json
import uuid
from decimal import Decimal

import pytest

import engine_learning_world as world
import engine_live
import test_tank_tenant_boundaries

# Re-export the disposable-database fixture under its own name (an assignment, not an import).
boundary = test_tank_tenant_boundaries.boundary
LEARNING = ('ENGINE_LEARNING_REPLAY_ENABLED', 'ENGINE_STATUS_NUMBERS_ENABLED', 'ENGINE_ROLLBACK_ENABLED')


def configure(monkeypatch, b, cap='5', candidate=world.TRAINED):
    for name in LEARNING:
        monkeypatch.setenv(name, 'true')
    proof, other = b.tenants
    monkeypatch.setenv(engine_live.PROOF_TENANT, str(proof))
    monkeypatch.setenv(engine_live.OTHER_TENANT, str(other))
    monkeypatch.setenv(engine_live.PROOF_MODEL, world.PAID)
    monkeypatch.setenv(engine_live.PROOF_CAP, cap)
    if candidate:
        monkeypatch.setenv(engine_live.PROOF_CANDIDATE, candidate)
    return proof, other


async def finish(b, path, body):
    started = await b.client.post(path, json=body)
    assert started.status_code == 200, started.text
    run = started.json()
    assert run['state'] == 'running' and not run['already_running']
    while b.tank._background:
        await asyncio.gather(*b.tank._background.copy())
    read = await b.client.get(f"{path}/{run['id']}")
    assert read.status_code == 200, read.text
    return read.json()


async def status(b, tenant):
    response = await b.client.get('/v1/engine/status', params={'tenant_id': str(tenant)}, headers=b.founder)
    assert response.status_code == 200, response.text
    return response.json()


async def client_rows(b, client):
    """Every row any proof could leave for a tenant, across the tables the proof writes."""
    async with b.pool.acquire() as conn:
        return {table: await conn.fetchval(f'SELECT count(*) FROM tank.{table} WHERE tenant_id=$1', client)
                for table in ('policy', 'evals', 'ledger', 'engine_receipts', 'engine_candidates', 'engine_state',
                              'engine_graduations', 'engine_live_proofs', 'engine_side_by_side', 'transcripts')}


@pytest.mark.asyncio
async def test_live_proof_passes_and_records_every_run(boundary, monkeypatch):
    b = await world.build(boundary, monkeypatch)
    proof, other = configure(monkeypatch, b)
    client = uuid.uuid4()
    before = await client_rows(b, client)
    result = await finish(b, '/v1/engine/live-proof/runs', {'trigger': 'deploy', 'commit': 'a' * 40})
    detail = result['detail']
    assert result['state'] == 'passed', detail
    assert result['tenant_id'] == str(proof) and result['trigger'] == 'deploy' and result['commit_sha'] == 'a' * 40
    assert [c['name'] for c in detail['checks']] == ['run 1 is paid', 'run 2 recalls memory', 'run 3 is a cache hit at $0',
                                                     'graduation', 'runs 10-20 cost $0', 'second proof tenant sees nothing']
    assert all(c['passed'] for c in detail['checks'])
    runs = detail['runs']
    assert [r['run'] for r in runs] == list(range(1, 21))
    assert runs[0]['model'] == world.PAID and runs[0]['cost_usd'] > 0 and runs[0]['memory_hits'] == 0
    assert runs[1]['memory_hits'] == 1 and runs[1]['cost_usd'] > 0
    assert runs[2]['rung'] == 4 and runs[2]['cost_usd'] == 0 and runs[2]['cache_layer']
    assert all(r['cost_usd'] == 0 for r in runs[9:])
    assert detail['graduation']['state'] == 'graduated' and detail['graduation']['serving_model'] == world.TRAINED
    assert detail['history_added'] == engine_live.HISTORY
    assert detail['foreign']['cost_usd'] > 0 and detail['foreign']['memory_hits'] == 0
    assert detail['cost_usd'] == pytest.approx(sum(r['cost_usd'] for r in runs))
    assert detail['would_have_cost_usd'] > detail['cost_usd'] and detail['saved_usd'] > 0
    assert Decimal(str(detail['spent_today_usd'])) <= Decimal('5')
    # The engine status route shows the newest proof for the proof tenant and nothing elsewhere.
    shown = await status(b, proof)
    assert shown['live_proof']['id'] == result['id'] and shown['live_proof']['state'] == 'passed'
    assert shown['live_proof']['detail']['runs'][19]['cost_usd'] == 0
    assert (await status(b, other))['live_proof'] is None
    assert (await status(b, client))['live_proof'] is None
    # Client tenants are never touched: no row anywhere.
    assert await client_rows(b, client) == before
    # A second proof uses a fresh revision, so run 1 is paid again; earlier history is reused.
    again = await finish(b, '/v1/engine/live-proof/runs', {'trigger': 'nightly'})
    assert again['state'] == 'passed', again['detail']
    assert again['detail']['history_added'] == 0 and again['detail']['runs'][0]['cost_usd'] > 0
    assert (await status(b, proof))['live_proof']['id'] == again['id']
    # The proof sets only its own task's paid steps to Auto, on the two proof tenants only.
    async with b.pool.acquire() as conn:
        rows = await conn.fetch('SELECT tenant_id,step_id,mode,updated_by FROM tank.paid_step_settings')
    assert {r['tenant_id'] for r in rows} == {proof, other}
    assert all(r['mode'] == 'auto' and r['updated_by'] == engine_live.PROOF_AGENT
               and r['step_id'].startswith('model.engine.live_proof.classify') for r in rows)


@pytest.mark.asyncio
async def test_live_proof_records_savings_ledger_rows(boundary, monkeypatch):
    b = await world.build(boundary, monkeypatch)
    configure(monkeypatch, b)
    monkeypatch.setenv('ENGINE_LEDGER_ENABLED', 'true')
    async with b.pool.acquire() as conn:
        await conn.execute("""INSERT INTO tank.proof_prices(model,family,input_usd,output_usd)
            VALUES($1,'fixture',0.000001,0.000002) ON CONFLICT DO NOTHING""", world.PAID)
    result = await finish(b, '/v1/engine/live-proof/runs', {'trigger': 'manual'})
    ledger = result['detail']['ledger']
    assert ledger['enabled'] and ledger['intact'] and ledger['missing_runs'] == []
    assert result['detail']['checks'][-1] == {'name': 'savings ledger has every run', 'passed': True, 'detail': 'chain intact'}
    assert result['state'] == 'passed'


@pytest.mark.asyncio
async def test_live_proof_fails_when_graduation_does_not_happen(boundary, monkeypatch):
    b = await world.build(boundary, monkeypatch)
    configure(monkeypatch, b)
    b.models.right = {world.PAID}  # the candidate now answers wrongly, so it cannot graduate
    result = await finish(b, '/v1/engine/live-proof/runs', {'trigger': 'deploy'})
    assert result['state'] == 'failed'
    checks = {c['name']: c for c in result['detail']['checks']}
    assert not checks['graduation']['passed'] and checks['graduation']['detail'].startswith('state ')
    assert checks['run 1 is paid']['passed'] and checks['second proof tenant sees nothing']['passed']
    assert (await status(b, b.tenants[0]))['live_proof']['state'] == 'failed'


@pytest.mark.asyncio
async def test_live_proof_respects_its_daily_cap(boundary, monkeypatch):
    b = await world.build(boundary, monkeypatch)
    proof, other = configure(monkeypatch, b, cap='0.02')
    result = await finish(b, '/v1/engine/live-proof/runs', {'trigger': 'nightly'})
    assert result['state'] == 'capped'
    assert 'daily cap' in result['detail']['reason']
    spent = await engine_live.spent_today(b.tank, (proof, other), engine_live.PROOF_AGENT)
    assert 0 < spent <= Decimal('0.02')
    # A later run the same day, with the cap now equal to today's spend, stops before any model call.
    monkeypatch.setenv(engine_live.PROOF_CAP, str(spent))
    calls = len(b.models.calls)
    later = await finish(b, '/v1/engine/live-proof/runs', {'trigger': 'nightly'})
    assert later['state'] == 'capped' and len(b.models.calls) == calls
    assert later['detail']['runs'] == [] and later['detail']['cost_usd'] == 0
    assert await engine_live.spent_today(b.tank, (proof, other), engine_live.PROOF_AGENT) == spent


@pytest.mark.asyncio
async def test_live_proof_routes_take_no_tenant_and_need_the_service_key(boundary, monkeypatch):
    b = await world.build(boundary, monkeypatch)
    client = uuid.uuid4()
    assert (await b.client.post('/v1/engine/live-proof/runs', json={'trigger': 'deploy'})).status_code == 503
    assert 'LIVE_PROOF_TENANT is not set' in (await b.client.post('/v1/engine/live-proof/runs', json={'trigger': 'deploy'})).text
    configure(monkeypatch, b)
    refused = [
        await b.client.post('/v1/engine/live-proof/runs', json={'trigger': 'deploy', 'tenant_id': str(client)}),
        await b.client.post('/v1/engine/live-proof/runs', json={'trigger': 'deploy'}, headers={'x-tervory-tenant': str(client)}),
        await b.client.post('/v1/engine/live-proof/runs', json={'trigger': 'deploy'}, headers=b.native_headers('founder-fixture', 'org_admin')),
        await b.client.post('/v1/engine/side-by-side/runs', json={'trigger': 'schedule', 'tenant_id': str(client)}),
    ]
    assert [r.status_code for r in refused] == [422, 422, 422, 422]
    for key in ('', 'wrong-key'):
        answer = await b.client.post('/v1/engine/live-proof/runs', json={'trigger': 'deploy'}, headers={'X-Tank-Key': key})
        assert answer.status_code == 404
    monkeypatch.setenv('TANK_KEY_BASE', 'room-key-fixture')
    answer = await b.client.post('/v1/engine/live-proof/runs', json={'trigger': 'deploy'}, headers={'X-Tank-Key': 'room-key-fixture'})
    assert answer.status_code == 404
    assert (await b.client.get(f'/v1/engine/live-proof/runs/{uuid.uuid4()}')).status_code == 404
    assert await client_rows(b, client) == dict.fromkeys(await client_rows(b, client), 0)


async def side_by_side_gold(b):
    import gold
    async with b.pool.acquire() as conn:
        for text, holdout in (('Classify a refund that was charged twice', False),
                              ('Classify a sealed holdout duplicate charge', True)):
            await conn.execute("""INSERT INTO tank.gold_examples(tenant_id,region,skill_id,agent,input,expected,status,holdout,
                    source,source_ref,input_hash) VALUES($1,'us-east',$2,'base',$3::jsonb,'"billing"','checked',$4,'fixture',$5,$5)""",
                gold.PLATFORM_TENANT, b.task_type, json.dumps({'text': text}), holdout, uuid.uuid4().hex)


@pytest.mark.asyncio
async def test_side_by_side_compares_quality_cost_and_latency_per_task_type(boundary, monkeypatch):
    b = await world.build(boundary, monkeypatch)
    proof, other = configure(monkeypatch, b)
    monkeypatch.setenv(engine_live.FRONTIER_MODELS, world.PAID)
    await side_by_side_gold(b)
    result = await finish(b, '/v1/engine/side-by-side/runs', {'trigger': 'schedule', 'product': 'base'})
    detail = result['detail']
    assert result['state'] == 'passed', detail
    assert detail['skipped'] == [], detail['skipped']
    assert result['product'] == 'base' and detail['cases'] == 1 and detail['samples'] == 2
    arms = detail['by_task_type'][b.task_type]
    assert set(arms) == {'frontier:' + world.PAID, 'engine'}
    for arm in arms.values():
        assert arm['samples'] == arm['scored'] == arm['passed'] == 1 and arm['pass_rate'] == 1
        assert arm['correctness'] == arm['faithfulness'] == arm['task'] == 1
        assert arm['latency_ms_p50'] is not None and arm['latency_ms_mean'] is not None
    assert arms['frontier:' + world.PAID]['cost_usd'] > 0
    assert detail['cost_usd'] == pytest.approx(sum(a['cost_usd'] for a in arms.values()))
    async with b.pool.acquire() as conn:
        direct = await conn.fetch("SELECT tenant_id,model FROM tank.ledger WHERE task_type LIKE '%#side-by-side'")
        assert {(r['tenant_id'], r['model']) for r in direct} == {(proof, world.PAID)}
        sealed = await conn.fetchval("SELECT count(*) FROM tank.transcripts WHERE messages::text LIKE '%sealed holdout%'")
        assert sealed == 0
    # Results are tenant-scoped: the proof tenant sees them, the other tenant and clients do not.
    assert (await status(b, proof))['side_by_side']['id'] == result['id']
    assert (await status(b, other))['side_by_side'] is None
    assert (await status(b, uuid.uuid4()))['side_by_side'] is None


@pytest.mark.asyncio
async def test_side_by_side_stops_at_its_cap_and_scores_a_wrong_answer(boundary, monkeypatch):
    b = await world.build(boundary, monkeypatch)
    proof, _ = configure(monkeypatch, b)
    monkeypatch.setenv(engine_live.FRONTIER_MODELS, world.PAID)
    await side_by_side_gold(b)
    b.models.right = set()  # every model answers wrongly
    wrong = await finish(b, '/v1/engine/side-by-side/runs', {'trigger': 'manual', 'product': 'base'})
    arms = wrong['detail']['by_task_type'][b.task_type]
    assert all(arm['pass_rate'] == 0 and arm['correctness'] == 0 for arm in arms.values())
    monkeypatch.setenv(engine_live.SIDE_CAP, '0')
    capped = await finish(b, '/v1/engine/side-by-side/runs', {'trigger': 'manual', 'product': 'base'})
    assert capped['state'] == 'capped' and capped['detail']['samples'] == 0
    assert await engine_live.spent_today(b.tank, (proof,), engine_live.SIDE_AGENT) == Decimal(str(wrong['detail']['spent_today_usd']))
    monkeypatch.setenv(engine_live.FRONTIER_MODELS, 'not-on-the-roster')
    unknown = await finish(b, '/v1/engine/side-by-side/runs', {'trigger': 'manual'})
    assert unknown['state'] == 'error' and engine_live.FRONTIER_MODELS in unknown['detail']['reason']


def test_prompt_sets_keep_sealed_cases_out():
    import tervor_code
    cases = [c for c in tervor_code.load()['cases'] if c['split'] != 'gold']
    assert cases and all(c['split'] in {'train', 'validation'} for c in cases)
    messages = engine_live._messages({'files': {'a.py': 'x = 1\n'}}, 'Fix a.py')
    assert messages == [{'role': 'user', 'content': 'Fix a.py\n\n{"files": {"a.py": "x = 1\\n"}}'}]
    assert engine_live._reference('"billing"') == 'billing'
    assert engine_live._messages('{"text":"hi"}') == [{'role': 'user', 'content': 'hi'}]


def test_semantic_receipt_workflow_verifies_id_at_tank(monkeypatch):
    import io
    import json
    import uuid
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / '.github/scripts'))
    import semantic_receipt

    site = 'https://client.invalid/receipt'
    receipt = str(uuid.uuid4())

    class PublicSite:
        def open(self, url, timeout):
            assert url == site
            return io.BytesIO(json.dumps({'ledger_id': receipt}).encode())

    monkeypatch.setattr(semantic_receipt.urllib.request, 'build_opener', lambda handler: PublicSite())
    def verify_at_tank(method, path, body):
        assert (method, path, body) == ('GET', f'/v1/engine/live-proof/semantic-cache/{receipt}', None)
        return 200, {'ledger_id': receipt, 'cost_usd': 0}
    monkeypatch.setattr(semantic_receipt, 'fetch', lambda key: verify_at_tank)
    assert semantic_receipt.verify(site, 'fixture')['ledger_id'] == receipt
    monkeypatch.setattr(semantic_receipt, 'fetch', lambda key: lambda *args: (404, {}))
    with pytest.raises(ValueError, match='matching'):
        semantic_receipt.verify(site, 'fixture')


def test_proof_waits_out_a_provider_rate_limit_and_nothing_else(monkeypatch):
    from fastapi import HTTPException
    limit = HTTPException(502, {'ledger_id': str(uuid.uuid4()), 'upstream': {'error': {'code': '429'}}})
    other = HTTPException(502, {'ledger_id': str(uuid.uuid4()), 'upstream': {'error': {'code': '401'}}})
    assert engine_live.throttled(limit) and not engine_live.throttled(other)
    assert not engine_live.throttled(HTTPException(502, {'ledger_id': 'x', 'upstream': 'no answer'}))

    class Answer:
        def model_dump(self, mode):
            return {'model': 'paid'}

    class Rt:
        def __init__(self, failures):
            self.failures, self.calls = list(failures), 0
            self.RouteRequest = lambda **kw: kw
            self.Message = lambda **kw: kw
            self.RouteResponse = Answer

        async def route(self, req, caller):
            self.calls += 1
            if self.failures:
                raise self.failures.pop(0)
            return Answer()

    waits = []

    async def no_wait(seconds):
        waits.append(seconds)
    monkeypatch.setattr(engine_live.asyncio, 'sleep', no_wait)
    tenant = uuid.uuid4()
    rt = Rt([limit, limit])
    assert asyncio.run(engine_live.ask(rt, tenant, 't', [{'role': 'user', 'content': 'hi'}], user='u', agent='a')) == {'model': 'paid'}
    assert rt.calls == 3 and waits == list(engine_live.THROTTLE_WAITS[:2])
    rt = Rt([other])
    with pytest.raises(HTTPException):
        asyncio.run(engine_live.ask(rt, tenant, 't', [{'role': 'user', 'content': 'hi'}], user='u', agent='a'))
    assert rt.calls == 1
    rt = Rt([limit] * 4)
    with pytest.raises(HTTPException):
        asyncio.run(engine_live.ask(rt, tenant, 't', [{'role': 'user', 'content': 'hi'}], user='u', agent='a'))
    assert rt.calls == 4


def _row(run, model, rung=2, cost=0.0, memory=1):
    return {'run': run, 'model': model, 'rung': rung, 'memory_hits': memory, 'cost_usd': cost}


def test_a_free_baseline_is_checked_without_prices():
    runs = [_row(1, 'local-large', memory=0), _row(2, 'local-large'), _row(3, 'local-large', rung=4)]
    runs += [_row(i, 'local') for i in range(4, 21)]
    graduation = {'state': 'graduated', 'serving_model': 'local'}
    foreign = _row(0, 'local-large', memory=0)
    checks = {c['name']: c for c in engine_live.verdict(runs, graduation, foreign, None, free=True)}
    assert all(c['passed'] for c in checks.values()), checks
    assert 'run 1 is paid' not in checks and checks['runs 10-20 are served by the graduated model']['passed']
    # The paid proof still demands a paid first run and a paid second tenant.
    paid = {c['name']: c for c in engine_live.verdict(runs, graduation, foreign, None)}
    assert not paid['run 1 is paid']['passed'] and not paid['second proof tenant sees nothing']['passed']
    # Runs 10-20 still on the baseline fail the free proof even though they cost nothing.
    stuck = runs[:9] + [_row(i, 'local-large') for i in range(10, 21)]
    checks = {c['name']: c for c in engine_live.verdict(stuck, graduation, foreign, None, free=True)}
    assert not checks['runs 10-20 are served by the graduated model']['passed']


def test_a_free_baseline_whose_smallest_rung_serves_from_run_1_needs_no_graduation():
    runs = [_row(1, 'local', memory=0), _row(2, 'local'), _row(3, 'local', rung=4)]
    runs += [_row(i, 'local') for i in range(4, 21)]
    held = {'state': 'held', 'reason': 'nothing cheaper', 'serving_model': 'local'}
    checks = {c['name']: c for c in engine_live.verdict(runs, held, _row(0, 'local', memory=0), None, free=True)}
    assert checks['graduation']['passed'] and 'served from run 1' in checks['graduation']['detail']
    # Not for a paid baseline, and not when another model answered along the way.
    assert not {c['name']: c for c in engine_live.verdict(runs, held, None, None)}['graduation']['passed']
    mixed = [_row(1, 'local-large', memory=0), *runs[1:]]
    checks = {c['name']: c for c in engine_live.verdict(mixed, held, None, None, free=True)}
    assert not checks['graduation']['passed']


@pytest.mark.asyncio
async def test_free_local_proof_passes_with_no_paid_call(boundary, monkeypatch):
    """Server A's own models only: local-large is the task's model, the small local rung passes
    the gold check and serves from run 1, and no paid or open seat is ever called."""
    b = await world.build(boundary, monkeypatch)
    configure(monkeypatch, b, candidate=None)
    monkeypatch.setenv(engine_live.PROOF_MODEL, 'local-large')
    b.models.right = {'local', 'local-large'}
    result = await finish(b, '/v1/engine/live-proof/runs', {'trigger': 'manual'})
    detail = result['detail']
    assert result['state'] == 'passed', detail
    assert detail['free_baseline'] is True
    assert {c['name'] for c in detail['checks']} >= {'run 1 answers with no memory or cache', 'graduation',
                                                      'runs 10-20 are served by the graduated model'}
    assert set(b.models.calls) <= {'local', 'local-large'}, set(b.models.calls)
    assert detail['cost_usd'] == 0 and detail['spent_today_usd'] == 0
    runs = detail['runs']
    assert runs[1]['memory_hits'] >= 1 and runs[2]['rung'] == 4
    assert detail['foreign']['memory_hits'] == 0 and detail['foreign']['rung'] != 4


@pytest.mark.asyncio
async def test_free_local_proof_fails_when_no_local_rung_passes_the_gold_check(boundary, monkeypatch):
    b = await world.build(boundary, monkeypatch)
    configure(monkeypatch, b, candidate=None)
    monkeypatch.setenv(engine_live.PROOF_MODEL, 'local-large')
    b.models.right = set()
    started = await b.client.post('/v1/engine/live-proof/runs', json={'trigger': 'manual'})
    assert started.status_code == 200, started.text
    while b.tank._background:
        await asyncio.gather(*b.tank._background.copy())
    read = (await b.client.get(f"/v1/engine/live-proof/runs/{started.json()['id']}")).json()
    assert read['state'] != 'passed'
    assert set(b.models.calls) <= {'local', 'local-large'}, set(b.models.calls)
