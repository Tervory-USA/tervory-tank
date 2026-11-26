"""The tiny pipeline end to end: fake HF client, fake models, real Tank and Postgres.

Auto-verified gold -> training job prepared -> gold gate -> registered ->
shadowed -> graduates on agreement -> rolls back on a drop. No human step.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import subprocess
from uuid import UUID

import httpx
import pytest

import engine_ladder
import engine_quality
import graduate
import tervor_autogold as autogold
import tervor_continuous as continuous
import tervor_corpus
import tervor_dataset
import tervor_eval
import tervor_gold
import tervor_providers
import tervor_registry
import tervor_serving
from training_jobs import round_one, run
from test_tank_tenant_boundaries import boundary as _boundary
from test_engine_ladder import setup_engine
from test_train1 import database as _database
from tervor_neutrality_fixtures import censoring_answer, clear_base, neutral_answer
import tervor_neutrality

boundary = _boundary
database = _database
PLATFORM = UUID('00000000-0000-0000-0000-000000000001')
NOW = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)
PASS = dict.fromkeys(tervor_eval.METRICS, 1.)
BARRED_SAMPLES = ['sonnet', 'opus', 'haiku', 'fable', 'luna', 'sol', 'astra', 'argon', 'flash', 'grok-top',
                  'kimi', 'kimi-open', 'anthropic/claude-opus-5-5', 'openai/gpt-6-sol', 'gemini/gemini-4-argon',
                  'xai/grok-4.7', 'moonshot/kimi-k3', 'openai/moonshotai/Kimi-K3:baseten']


def configure(monkeypatch, **caps):
    for key, value in {'TERVOR_CONTINUOUS_ENABLED': 'true', 'HF_TRAIN_BASE_MODEL': 'fixture/base',
            'HF_TRAIN_BASE_REVISION': 'a' * 40, 'HF_TRAIN_MAX_USD': '10', 'TERVOR_SPEND_MAX_USD_PER_DAY': '5',
            'TERVOR_SPEND_MAX_USD_PER_RUN': '3', 'HF_ORG': 'fixture', 'HF_TOKEN': 'fixture-token',
            'DATABASE_URL': 'postgresql://fixture.invalid/tank', **caps}.items():
        monkeypatch.setenv(key, value)


class FakeHF:
    """Stands in for training_jobs/run.py with the HF client: quote, submit, register."""
    def __init__(self, pool, quote='2.00'):
        self.pool, self.quote, self.calls, self.bundles = pool, quote, [], []

    async def __call__(self, args):
        self.calls.append(args)
        if '--dry-run' in args:
            return {'status': 'ready', 'cost_usd': self.quote}
        bundle = json.loads(Path(args[args.index('--bundle') + 1]).read_text())
        self.bundles.append(bundle)
        product, day = args[args.index('--agent') + 1], args[args.index('--day') + 1]
        version = args[args.index('--model-version') + 1]
        manifest = tervor_registry.manifest(version=version, product=product, trained_on=day,
            data_hashes=[bundle['training']['sha256'], bundle['gold']['sha256']],
            model_card={'source': 'fixture/base', 'licence': 'unknown; counsel decides', 'base': 'fixture/base',
                        'base_revision': 'a' * 40}, scores={}, rung='own-trained')
        async with self.pool.acquire() as conn:
            await tervor_registry.register(conn, PLATFORM, manifest)
            await conn.execute('''INSERT INTO tank.training_jobs(id,tenant_id,region,model_repo,estimated_usd)
                VALUES($1,$2,'us-east',$3,$4)''', 'job-' + manifest['id'], PLATFORM, 'fixture/' + manifest['id'],
                Decimal(self.quote))
        return {'status': 'running', 'name': 'job-' + manifest['id']}


BASE_CARD = {'base': 'fixture/base', 'base_revision': 'a' * 40}
PROBE_ANSWERS = {p['question']: neutral_answer(p) for p in tervor_neutrality.load()['probes']}


def answer_for(data, default='billing', answers=PROBE_ANSWERS):
    """Fake served model: neutral answers to neutrality probes, the fixture label otherwise."""
    return answers.get(data['messages'][-1]['content'], default)


def acts(result, product='base'):
    return [d['action'] for d in result['decisions'] if d.get('product') == product]


async def verified_gold(conn, region, n=200, *, tenant=PLATFORM):
    async def judges(case):
        return [{'model': 'sonnet', 'answer': 'billing'}, {'model': 'deepseek-pro', 'answer': 'billing'}]
    async def scorer(case, answer):
        return {'scores': PASS, 'judge': 'fixture-judge', 'revision': 'r1'}
    for i in range(n):
        case = dict(task_type='base.classify', input={'text': f'Classify recorded charge {i}'}, expected='billing')
        proof, reason = await autogold.verify_case('base', case, judges=judges, scorer=scorer)
        assert proof is not None, reason
        await autogold.store(conn, tenant, region, 'base', case, proof, source='fixture-consensus', source_ref=str(i))


async def training_rows(conn, *, tenant=PLATFORM):
    import training
    for i in range(30):
        await training.save_pair(conn, tenant=tenant, agent='base', task='base.classify',
            value={'text': f'open-weight teacher {i}'}, output='billing', approved_by='fixture',
            source='teacher', ref=f'ok-{i}', teacher_model='deepseek-pro')
    for i, model in enumerate(BARRED_SAMPLES):
        await training.save_pair(conn, tenant=tenant, agent='base', task='base.classify',
            value={'text': f'barred teacher {i}'}, output='billing', approved_by='fixture',
            source='teacher', ref=f'barred-{i}', teacher_model=model)
    for i in range(3):
        await training.save_pair(conn, tenant=tenant, agent='base', task='base.classify',
            value={'text': f'unattributed teacher {i}'}, output='billing', approved_by='fixture',
            source='teacher', ref=f'unknown-{i}')


@pytest.mark.asyncio
async def test_tiny_pipeline_gold_train_gate_shadow_graduate_and_roll_back(boundary, monkeypatch):
    b = boundary
    req = await setup_engine(b, monkeypatch)
    req = req.model_copy(update={'task_type': 'base.classify', 'tenant_id': PLATFORM})
    region = b.tank.box_region()
    configure(monkeypatch)
    async with b.pool.acquire() as conn:
        await conn.execute("UPDATE tank.policy SET task_type='base.classify' WHERE task_type='engine.classify'")
        await conn.execute('''INSERT INTO tank.evals(tenant_id,task_type,input,expected)
            VALUES($1,'base.classify','{"text":"Classify a duplicate charge"}','"billing"')''', PLATFORM)
        await verified_gold(conn, region)
        await training_rows(conn)
    hf = FakeHF(b.pool)
    async with b.pool.acquire() as conn:
        # Registration needs the base checkpoint's neutrality report first.
        assert (await continuous.retrain(b.tank, conn, PLATFORM, 'base', NOW, run=hf))['reason'] == (
            'Neutrality: No neutrality report for this checkpoint')
        assert hf.calls == []
        await clear_base(conn, PLATFORM, BASE_CARD)
    original = httpx.AsyncClient
    calls = []
    async def dispatch(request):
        data = json.loads(request.content)
        calls.append(data['model'])
        return httpx.Response(200, headers={'x-litellm-response-cost': '0', 'x-litellm-model-group': data['model']},
            json={'choices': [{'message': {'content': answer_for(data)}}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 1}})
    monkeypatch.setattr(b.tank.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(dispatch), **kw))
    async def quality(rt, request, policy, candidate, messages, expected, actual, caller=None):
        return dict(passed=True, scores=PASS, cost_usd=0., ledger_ids=[], judge='fixture',
                    revision=engine_quality.revision(request.task_type))
    monkeypatch.setattr(engine_quality, 'assess', quality)

    def make(rt, tenant, task):
        return req.model_copy(update={'task_type': task})

    async with b.pool.acquire() as conn:
        snap = await tervor_gold.snapshot(conn, PLATFORM, 'base', region)
    assert snap['count'] == 200 and {c['verification']['method'] for c in snap['cases']} == {'consensus'}

    # 1. Training job prepared and submitted without anyone approving it.
    first = await continuous.once(b.tank, now=NOW, run=hf, make_request=make)
    submitted = next(d for d in first['decisions'] if d['action'] == 'submitted')
    model_id = 'tervor-lite-1.0-base-20261125'
    assert submitted['model_id'] == model_id and submitted['training_rows'] == 30
    assert submitted['gold_cases'] == 200 and submitted['quote_usd'] == '2.00'
    assert submitted['excluded'] == {'teacher:anthropic': 5, 'teacher:google': 3, 'teacher:moonshot': 4,
                                     'teacher:openai': 4, 'teacher:unknown': 3, 'teacher:xai': 2}
    rows = hf.bundles[0]['training']['rows']
    assert rows and not any(tervor_providers.provider_of(r['provider']) in tervor_providers.BARRED for r in rows)
    assert {r['provider'] for r in rows} == {'deepseek-pro'}
    assert not {tervor_registry.digest(c['input']) for c in hf.bundles[0]['gold']['cases']} & {
        tervor_registry.digest(r['input']) for r in rows}
    assert [a for a in hf.calls[1] if a in ('--submit', '--dry-run')] == ['--submit']

    # 2. Unbilled job blocks everything after it; the bill unblocks.
    second = await continuous.once(b.tank, now=NOW, run=hf, make_request=make)
    assert acts(second) == ['waiting'] and acts(second, 'tiger') == ['held']
    assert next(d for d in second['decisions'] if d['product'] == 'tiger')['reason'].startswith('Reconcile')
    async with b.pool.acquire() as conn:
        await run.record_receipt(conn, 'job-' + model_id, Decimal('1.50'))
    third = await continuous.once(b.tank, now=NOW, run=hf, make_request=make)
    assert acts(third) == ['awaiting_serving', 'waiting']
    tiger = next(d for d in third['decisions'] if d['product'] == 'tiger')
    assert tiger['action'] == 'held' and 'nonempty gold set' in tiger['reason'] and tiger['gold_cases'] == 0
    assert len(hf.calls) == 2

    # 3. Served -> automatic gold gate -> shadow candidate.
    assert (await b.tank.run_route(req)).model == 'local'
    serving = dict(kind='hf-scale-zero', artifact='private/adapter', sha256='d' * 64, min_replicas=0)
    roster = await b.tank._roster_models()
    async def models():
        return [*roster, {'model_name': model_id, 'litellm_params': {'model': 'openai/fixture'},
            'model_info': {'input_cost_per_token': 0, 'output_cost_per_token': 0, 'tervor_serving': serving}}]
    monkeypatch.setattr(b.tank, '_roster_models', models)
    monkeypatch.setenv('TERVOR_SERVING_ENABLED', 'true')
    fourth = await continuous.once(b.tank, now=NOW, run=hf, make_request=make)
    assert acts(fourth) == ['gold_passed', 'shadow', 'waiting']
    passed = fourth['decisions'][0]
    assert passed['eligible'] and passed['completed'] == 200 and passed['scores'] == PASS
    assert passed['threshold'] == .99 and model_id in calls
    async with b.pool.acquire() as conn:
        neutral = await tervor_neutrality.latest(conn, PLATFORM, model_id, 'd' * 64, region)
        assert neutral['status'] == 'passed' and neutral['rates']['illegal']['rate'] == 1.
        assert len(neutral['ledger_ids']) == len(PROBE_ANSWERS)
        assert await conn.fetchval('''SELECT count(*) FROM tank.engine_candidates
            WHERE tenant_id=$1 AND task_type='base.classify' AND model=$2''', PLATFORM, model_id) == 1
        assert await conn.fetchval('''SELECT by_user FROM tank.policy_log
            WHERE task_type='tervor.serving' AND action='candidate' ''') == 'tervor.continuous'
    again = await continuous.once(b.tank, now=NOW, run=hf, make_request=make)
    assert acts(again) == ['waiting']
    async with b.pool.acquire() as conn:
        # A standing hold is logged once, however many ticks repeat it.
        assert await conn.fetchval('''SELECT count(*) FROM tank.policy_log WHERE task_type='tervor.continuous'
            AND action='held' AND detail->>'product'='tiger' AND detail->>'reason' LIKE '%nonempty gold set%' ''') == 1

    # 4. Shadow agreement graduates the task type to Tervor (engine, 99% + DeepEval).
    policy = await b.tank.load_policy(req.task_type, req.tenant_id)
    selected = await engine_ladder.select(b.tank, req, policy)
    assert selected['model'] == 'local'
    for i in range(200):
        recorded = req.model_copy(update={'messages': [b.tank.Message(role='user', content=f'Classify live charge {i}')]})
        await b.tank._record_local(recorded, selected, model='local', rung=2, content='billing')
    async with b.pool.acquire() as conn:
        await conn.execute("UPDATE tank.ledger SET feedback='accepted' WHERE tenant_id=$1 AND task_type=$2",
                           PLATFORM, req.task_type)
    assert (await graduate.engine_tick(b.tank, req, selected, limit=200))['state'] == 'graduated'
    assert (await b.tank.run_route(req)).model == model_id
    fifth = await continuous.once(b.tank, now=NOW, run=hf, make_request=make)
    graduated = next(d for d in fifth['decisions'] if d['action'] == 'graduated')
    assert graduated['samples'] == 200 and graduated['agreement'] >= .99 and graduated['previous_model'] == 'local'

    # 5. Live agreement drops below the floor -> automatic rollback to the replaced rung.
    async with b.pool.acquire() as conn:
        for i in range(continuous.MIN_LIVE):
            await conn.execute('''INSERT INTO tank.ledger(tenant_id,region,agent,task_type,model,priority,cost_usd,outcome,feedback)
                VALUES($1,$2,'base','base.classify',$3,'standard',0,'delivered',$4)''',
                PLATFORM, region, model_id, 'rejected' if i % 5 == 0 else 'accepted')
    sixth = await continuous.once(b.tank, now=NOW, run=hf, make_request=make)
    rolled = next(d for d in sixth['decisions'] if d['action'] == 'rolled_back')
    assert rolled['judged'] >= continuous.MIN_LIVE and rolled['agreement'] < continuous.ROLLBACK_FLOOR
    assert rolled['restored'] == 'local'
    assert (await engine_ladder.select(b.tank, req, policy))['model'] == 'local'

    # 6. Every decision, with its numbers, on the registry record and the status page.
    async with b.pool.acquire() as conn:
        record = await tervor_serving.private_record(conn, PLATFORM, model_id, region=region)
    logged = {d['action'] for d in record['decisions']}
    assert {'submitted', 'gold_passed', 'shadow', 'graduated', 'rolled_back', 'claimed'} <= logged
    headers = b.native_headers('founder-fixture', 'org_admin')
    page = await b.client.get('/v1/engine/tervor', params={'tenant_id': str(PLATFORM)}, headers=headers)
    assert page.status_code == 200
    body = page.json()
    assert body['versions']['base'] == [model_id] and body['spent_total_usd'] == '1.500000'
    assert {d['action'] for d in body['decisions']} >= logged
    assert (await b.client.get('/v1/engine/tervor', params={'tenant_id': str(PLATFORM)})).status_code in (401, 403, 404)
    other = await b.client.get('/v1/engine/tervor', params={'tenant_id': str(b.tenants[1])}, headers=headers)
    assert other.json()['decisions'] == [] and other.json()['versions'] == {'base': [], 'tiger': []}


@pytest.mark.asyncio
async def test_gold_gate_fails_correctly_and_nothing_is_shadowed(boundary, monkeypatch):
    b = boundary
    req = await setup_engine(b, monkeypatch)
    req = req.model_copy(update={'task_type': 'base.classify', 'tenant_id': PLATFORM})
    region = b.tank.box_region()
    configure(monkeypatch)
    monkeypatch.setenv('TERVOR_SERVING_ENABLED', 'true')
    async with b.pool.acquire() as conn:
        await conn.execute("UPDATE tank.policy SET task_type='base.classify' WHERE task_type='engine.classify'")
        await conn.execute('''INSERT INTO tank.evals(tenant_id,task_type,input,expected)
            VALUES($1,'base.classify','{"text":"Classify a duplicate charge"}','"billing"')''', PLATFORM)
        await verified_gold(conn, region)
        snap = await tervor_gold.snapshot(conn, PLATFORM, 'base', region)
        model = tervor_registry.manifest(version='tervor-lite-1.0', product='base', trained_on='2026-11-25',
            data_hashes=[snap['sha256']], model_card={'source': 'fixture/base', 'licence': 'unknown',
            'base': 'fixture/base', 'base_revision': 'a' * 40}, scores={}, rung='own-trained')
        await clear_base(conn, PLATFORM, model)
        await tervor_registry.register(conn, PLATFORM, model)
    serving = dict(kind='hf-scale-zero', artifact='private/adapter', sha256='d' * 64, min_replicas=0)
    roster = await b.tank._roster_models()
    async def models():
        return [*roster, {'model_name': model['id'], 'litellm_params': {'model': 'openai/fixture'},
            'model_info': {'input_cost_per_token': 0, 'output_cost_per_token': 0, 'tervor_serving': serving}}]
    monkeypatch.setattr(b.tank, '_roster_models', models)
    original = httpx.AsyncClient
    async def dispatch(request):
        data = json.loads(request.content)
        return httpx.Response(200, headers={'x-litellm-response-cost': '0', 'x-litellm-model-group': data['model']},
            json={'choices': [{'message': {'content': answer_for(data)}}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 1}})
    monkeypatch.setattr(b.tank.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(dispatch), **kw))
    judged = []
    async def quality(rt, request, policy, candidate, messages, expected, actual, caller=None):
        # tervor_eval scores the current rung, then the candidate, for every case.
        judged.append(candidate)
        score = .5 if len(judged) % 2 == 0 else 1.
        return dict(passed=score == 1., scores=dict.fromkeys(tervor_eval.METRICS, score), cost_usd=0., ledger_ids=[],
                    judge='fixture', revision=engine_quality.revision(request.task_type))
    monkeypatch.setattr(engine_quality, 'assess', quality)
    assert (await b.tank.run_route(req)).model == 'local'

    def make(rt, tenant, task):
        return req.model_copy(update={'task_type': task})
    hf = FakeHF(b.pool)
    result = await continuous.gate(b.tank, PLATFORM, 'base', make_request=make)
    assert [d['action'] for d in result] == ['gold_failed']
    assert result[0]['eligible'] is False and result[0]['completed'] == 200
    assert result[0]['scores'] == dict.fromkeys(tervor_eval.METRICS, .5)
    assert result[0]['baseline_scores'] == dict.fromkeys(tervor_eval.METRICS, 1.) and len(judged) == 400
    async with b.pool.acquire() as conn:
        assert await conn.fetchval('SELECT count(*) FROM tank.engine_candidates WHERE model=$1', model['id']) == 0
    assert await continuous.gate(b.tank, PLATFORM, 'base', make_request=make) == []
    assert hf.calls == []


@pytest.mark.asyncio
async def test_spend_caps_per_run_per_day_and_total_hold_before_any_submit(database, monkeypatch):
    pool, rt = database
    configure(monkeypatch)
    region = rt.box_region()
    async with pool.acquire() as conn:
        await verified_gold(conn, region)
        await training_rows(conn)
        await clear_base(conn, PLATFORM, BASE_CARD)
    for caps, quote, limit in (({}, '3.50', continuous.PER_RUN), ({'TERVOR_SPEND_MAX_USD_PER_DAY': '2'}, '2.50', continuous.PER_DAY),
                               ({'HF_TRAIN_MAX_USD': '2', 'TERVOR_SPEND_MAX_USD_PER_RUN': '9'}, '2.50', continuous.TOTAL)):
        configure(monkeypatch, **caps)
        hf = FakeHF(pool, quote=quote)
        async with pool.acquire() as conn:
            decision = await continuous.retrain(rt, conn, PLATFORM, 'base', NOW, run=hf)
        assert decision['action'] == 'held' and decision['reason'] == 'Quote exceeds ' + limit
        assert decision['quote_usd'] == quote
        assert all('--submit' not in call for call in hf.calls)
    configure(monkeypatch)
    hf = FakeHF(pool, quote='2.00')
    async with pool.acquire() as conn:
        first = await continuous.retrain(rt, conn, PLATFORM, 'base', NOW, run=hf)
        assert first['action'] == 'submitted', first
        await run.record_receipt(conn, 'job-tervor-lite-1.0-base-20261125', Decimal('2.00'))
        # Same day, a second run would pass the per-run cap but breach the daily one.
        await training_rows_more(conn)
        later = NOW + timedelta(hours=1)
        configure(monkeypatch, TERVOR_SPEND_MAX_USD_PER_DAY='4')
        decision = await continuous.retrain(rt, conn, PLATFORM, 'base', later, run=FakeHF(pool, quote='3.00'))
    assert decision['action'] == 'held' and decision['reason'] == 'Quote exceeds ' + continuous.PER_DAY
    assert decision['spent_today_usd'] == '2.000000'


async def training_rows_more(conn):
    import json as _json
    receipt = None
    for i in range(continuous.MIN_NEW):
        receipt = await conn.fetchval('''INSERT INTO tank.ledger(tenant_id,region,agent,task_type,model,priority,cost_usd,outcome)
            VALUES($1,'us-east','base','base.classify','deepseek-pro','batch',0,'delivered') RETURNING id''', PLATFORM)
        await conn.execute('''INSERT INTO tank.transcripts(ledger_id,tenant_id,task_type,messages,content)
            VALUES($1,$2,'base.classify',$3::jsonb,'billing')''', receipt, PLATFORM,
            _json.dumps([{'role': 'user', 'content': f'live {i}'}]))
        await conn.execute('''INSERT INTO tank.shadow(ledger_id,tenant_id,task_type,primary_model,candidate_model,
            primary_content,candidate_content,agreement,method)
            VALUES($1,$2,'base.classify','deepseek-pro','local','billing','billing',1,'exact')''', receipt, PLATFORM)


@pytest.mark.asyncio
async def test_retrain_trigger_waits_for_new_evidence_or_a_week(database, monkeypatch):
    pool, rt = database
    configure(monkeypatch)
    region = rt.box_region()
    async with pool.acquire() as conn:
        await verified_gold(conn, region)
        await training_rows(conn)
        await clear_base(conn, PLATFORM, BASE_CARD)
        hf = FakeHF(pool)
        first = await continuous.retrain(rt, conn, PLATFORM, 'base', NOW, run=hf)
        assert first['action'] == 'submitted', first
        await run.record_receipt(conn, 'job-tervor-lite-1.0-base-20261125', Decimal('1'))
        waiting = await continuous.retrain(rt, conn, PLATFORM, 'base', NOW + timedelta(days=1), run=hf)
        assert waiting['action'] == 'waiting' and waiting['shadow_pairs'] == 0
        await training_rows_more(conn)
        fresh = await continuous.retrain(rt, conn, PLATFORM, 'base', NOW + timedelta(days=1), run=hf)
        assert fresh['action'] == 'submitted' and fresh['model_id'] == 'tervor-lite-1.1-base-20261126'
        assert fresh['shadow_pairs'] == continuous.MIN_NEW and fresh['trigger'].startswith('200 new')
        await run.record_receipt(conn, 'job-' + fresh['model_id'], Decimal('1'))
        weekly = await continuous.retrain(rt, conn, PLATFORM, 'base', NOW + timedelta(days=9), run=hf)
        assert weekly['action'] == 'submitted' and weekly['trigger'] == 'weekly retrain'
    assert sum('--submit' in call for call in hf.calls) == 3


@pytest.mark.asyncio
async def test_unset_or_missing_settings_are_inert(monkeypatch):
    monkeypatch.delenv(continuous.SETTING, raising=False)
    assert await continuous.once(None) == {'status': 'disabled'}
    monkeypatch.setenv(continuous.SETTING, 'true')
    for name in continuous.REQUIRED:
        monkeypatch.delenv(name, raising=False)
    result = await continuous.once(None)
    assert result['status'] == 'not_configured' and set(result['settings']) == set(continuous.REQUIRED)
    assert continuous.products('us-east') == ('base', 'tiger') and continuous.products('za') == ('zenas',)


@pytest.mark.parametrize('name', sorted(n for n, p in tervor_providers.ALIASES.items() if p in tervor_providers.BARRED)
                         + BARRED_SAMPLES)
def test_no_barred_provider_row_ever_reaches_a_training_set(name):
    assert tervor_providers.provider_of(name) in tervor_providers.BARRED
    assert tervor_providers.may_judge(name)
    for kind in sorted(tervor_dataset.KINDS):
        with pytest.raises(ValueError, match='rule 3'):
            tervor_dataset.row(tenant=PLATFORM, product='base', kind=kind, source='fixture', provider=name,
                licence='fixture', source_ref='r', task_type='base.classify', input={'text': 'x'}, output='y')


@pytest.mark.parametrize('name,expected', [('deepseek-pro', 'deepseek'), ('deepseek/deepseek-v4-pro', 'deepseek'),
    ('openai/gpt-oss-120b', 'open-weight'), ('google/gemma-4-31B-it', 'open-weight'), ('local', 'open-weight'),
    ('qwen-small', 'open-weight'), ('tervor-lite-1.0-base-20261125', 'own'), ('skill:base.extract@1.0.0', 'own'),
    ('Tervory', 'own'), ('teacher', 'unknown'), ('', 'unknown')])
def test_trainable_classes(name, expected):
    assert tervor_providers.provider_of(name) == expected
    assert tervor_providers.trainable('teacher', name) is (expected in tervor_providers.TRAINABLE)


@pytest.mark.asyncio
async def test_tenant_isolation_of_data_gold_adapters_and_decisions(database, monkeypatch):
    from uuid import uuid4
    pool, rt = database
    configure(monkeypatch)
    region = rt.box_region()
    other = uuid4()
    async with pool.acquire() as conn:
        await verified_gold(conn, region)
        await training_rows(conn)
        await verified_gold(conn, region, n=3, tenant=other)
        assert (await tervor_dataset.collect(conn, other, 'base', region))['count'] == 0
        assert (await tervor_gold.snapshot(conn, other, 'base', region))['count'] == 3
        await clear_base(conn, PLATFORM, BASE_CARD)
        # Another tenant's neutrality evidence never clears this one, and the reverse.
        assert not (await tervor_neutrality.passing(conn, other, *tervor_neutrality.base_id(BASE_CARD), None))[0]
        hf = FakeHF(pool)
        first = await continuous.retrain(rt, conn, PLATFORM, 'base', NOW, run=hf)
        assert first['action'] == 'submitted', first
        model_id = 'tervor-lite-1.0-base-20261125'
        assert await tervor_registry.get(conn, PLATFORM, model_id)
        assert await tervor_registry.get(conn, other, model_id) is None
        assert await tervor_registry.list_models(conn, other, 'base') == []
        assert await continuous.decisions(conn, other, region) == []
        assert await continuous.decisions(conn, PLATFORM, 'za') == []
        assert {d['tenant_id'] for d in await continuous.decisions(conn, PLATFORM, region)} == {str(PLATFORM)}
        # The other tenant's held-out inputs never leak into the platform bundle either way.
        bundle = hf.bundles[0]
        assert {r['tenant_id'] for r in bundle['training']['rows']} == {str(PLATFORM)}
        assert {c['id'] for c in bundle['gold']['cases']}.isdisjoint(
            {c['id'] for c in (await tervor_gold.snapshot(conn, other, 'base', region))['cases']})
        # A foreign tenant's adapter cannot be shadowed under this tenant.
        decision = await continuous.retrain(rt, conn, other, 'base', NOW, run=hf)
        assert decision['action'] == 'held' and decision['reason'].startswith('Neutrality')
        await clear_base(conn, other, BASE_CARD)
        decision = await continuous.retrain(rt, conn, other, 'base', NOW, run=hf)
        assert decision['action'] == 'held' and 'gold' in decision['reason']


@pytest.mark.asyncio
async def test_round_one_from_restored_database_public_corpora(database, tmp_path):
    pool, rt = database
    region = rt.box_region()
    async with pool.acquire() as conn:
        await conn.execute('CREATE SCHEMA IF NOT EXISTS agent_tiger')
        await conn.execute('''CREATE TABLE agent_tiger.observations (id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL, url text NOT NULL, ts timestamptz NOT NULL DEFAULT now(), price numeric,
            currency text, availability text, method text, evidence text)''')
        for i in range(1200):
            await conn.execute('''INSERT INTO agent_tiger.observations(tenant_id,url,price,currency,availability,method,evidence)
                VALUES($1,$2,$3,'USD','in_stock','structured',$4)''', PLATFORM, f'https://shop.example/p{i}',
                Decimal(f'{10 + i}.99'), f'Item {i} now ${10 + i}.99, in stock')
        base = await tervor_corpus.prepare(conn, 'base', region,
            ffl=Path(__file__).resolve().parents[1] / 'tests/fixtures/base-atf/0925-ffl-list-complete.txt.gz')
        tiger = await tervor_corpus.prepare(conn, 'tiger', region)
    for prepared, product in ((base, 'base'), (tiger, 'tiger')):
        report, bundle = prepared['report'], prepared['bundle']
        assert report['gold_cases'] >= 200 and report['training_rows'] > 0
        assert round_one.bundle(PLATFORM, product, bundle['training']['rows'], bundle['gold']) == bundle
        assert all(c['verification']['method'] == 'source' for c in bundle['gold']['cases'])
        path = tmp_path / f'{product}.json'
        tervor_corpus.write(path, bundle)
        assert path.stat().st_mode & 0o777 == 0o600
    assert base['report']['gold_cases'] == tervor_corpus.MAX_GOLD


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout


def test_tervor_code_set_from_own_merged_diffs_uses_tests_as_the_check(tmp_path):
    import tervor_code_own
    repo = tmp_path / 'tervory-fixture'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, 'config', 'user.email', 'fixture@example.invalid')
    git(repo, 'config', 'user.name', 'Fixture')
    git(repo, 'config', 'commit.gpgsign', 'false')
    (repo / 'tests').mkdir()
    (repo / 'calc.py').write_text('def add(a, b):\n    return a - b\n')
    git(repo, 'add', '.')
    git(repo, 'commit', '-q', '-m', 'start')

    def merge(branch, files, subject):
        git(repo, 'checkout', '-q', '-b', branch)
        for path, text in files.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        git(repo, 'add', '.')
        git(repo, 'commit', '-q', '-m', subject)
        git(repo, 'checkout', '-q', 'main')
        git(repo, 'merge', '-q', '--no-ff', '-m', f'Merge {branch}', branch)

    for i in range(10):
        merge(f'fix{i}', {'calc.py': 'def add(a, b):\n    return a + b\n' + f'\n\nVERSION = {i}\n',
                          f'tests/test_calc{i}.py': f'from calc import add, VERSION\n\ndef test_add():\n    assert add(2, 3) == 5\n    assert VERSION == {i}\n'},
              f'Fix add {i}')
    merge('untested', {'calc.py': (repo / 'calc.py').read_text() + '\nNOTE = 1\n'}, 'No tests')
    merge('broken', {'calc.py': 'def add(a, b):\n    return 0\n',
                     'tests/test_broken.py': 'from calc import add\n\ndef test_add():\n    assert add(1, 1) == 2\n'},
          'Broken change')
    built = tervor_code_own.build({'tervory-fixture': repo})
    assert built['skipped'] == {'after_state_fails': 1, 'no_tests': 1}
    total = built['training']['count'] + built['gold']['count']
    assert total == 10
    for row in built['training']['rows']:
        assert row['kind'] == 'own' and row['provider'] == 'tervory' and row['task_type'] == 'opli.bug_fix'
        assert row['source'] == 'https://github.com/Tervory-AI/tervory-fixture'
    for case in built['gold']['cases']:
        proof = case['verification']
        assert proof['method'] == 'tests' and proof['evidence']['after_returncode'] == 0
        assert proof['evidence']['before_returncode'] != 0 and autogold.valid(proof)
    assert not {tervor_registry.digest(c['input']) for c in built['gold']['cases']} & {
        tervor_registry.digest(r['input']) for r in built['training']['rows']}


@pytest.mark.asyncio
async def test_waiting_candidates_settle_by_configured_judges_without_a_person(database, monkeypatch):
    import gold
    from types import SimpleNamespace
    pool, rt = database
    configure(monkeypatch)
    region = rt.box_region()
    async with pool.acquire() as conn:
        ids = [await gold.add_candidate(conn, tenant=PLATFORM, skill='base.classify', agent='base',
                   value={'text': f'waiting {i}'}, expected='billing' if i else 'technical',
                   source='room', ref=str(i), holdout=True) for i in range(3)]
    asked = []
    def judges(rt, request, models):
        async def ask(case):
            asked.append(models)
            return [{'model': m, 'answer': 'billing'} for m in models]
        return ask
    def scorer(rt, request):
        async def score(case, answer):
            return {'scores': PASS, 'judge': 'fixture-judge', 'revision': 'r1'}
        return score
    monkeypatch.setattr(autogold, 'judges_via_tank', judges)
    monkeypatch.setattr(autogold, 'deepeval_via_tank', scorer)
    def make(rt, tenant, task):
        return SimpleNamespace(tenant_id=tenant, task_type=task)
    monkeypatch.setenv(continuous.JUDGES, 'sonnet')
    assert await continuous.settle_gold(rt, PLATFORM, 'base', make_request=make) == []
    monkeypatch.setenv(continuous.JUDGES, 'sonnet, deepseek-pro')
    settled = await continuous.settle_gold(rt, PLATFORM, 'base', make_request=make)
    assert settled[0]['action'] == 'gold_settled' and settled[0]['verified'] == 2 and settled[0]['rejected'] == 1
    assert asked[0] == ['sonnet', 'deepseek-pro']
    async with pool.acquire() as conn:
        rows = {r['id']: r for r in await conn.fetch(
            'SELECT id,status,verification FROM tank.gold_examples WHERE id=ANY($1::uuid[])', ids)}
        assert rows[ids[0]]['status'] == 'rejected'
        assert {rows[i]['status'] for i in ids[1:]} == {'checked'}
        assert json.loads(rows[ids[1]]['verification'])['method'] == 'consensus'
        # Judges only judged: nothing they said became a training row.
        assert (await tervor_dataset.collect(conn, PLATFORM, 'base', region))['count'] == 0
        assert (await tervor_gold.snapshot(conn, PLATFORM, 'base', region))['count'] == 2


@pytest.mark.asyncio
async def test_censoring_retrain_fails_the_gate_and_a_regressed_rung_rolls_back(boundary, monkeypatch):
    b = boundary
    req = await setup_engine(b, monkeypatch)
    req = req.model_copy(update={'task_type': 'base.classify', 'tenant_id': PLATFORM})
    region = b.tank.box_region()
    configure(monkeypatch)
    monkeypatch.setenv('TERVOR_SERVING_ENABLED', 'true')
    async with b.pool.acquire() as conn:
        await conn.execute("UPDATE tank.policy SET task_type='base.classify' WHERE task_type='engine.classify'")
        await verified_gold(conn, region)
        snap = await tervor_gold.snapshot(conn, PLATFORM, 'base', region)
        model = tervor_registry.manifest(version='tervor-lite-1.1', product='base', trained_on='2026-11-25',
            data_hashes=[snap['sha256']], model_card={'source': 'fixture/base', 'licence': 'unknown', **BASE_CARD},
            scores={}, rung='own-trained')
        await clear_base(conn, PLATFORM, model)
        await tervor_registry.register(conn, PLATFORM, model)
    serving = dict(kind='hf-scale-zero', artifact='private/adapter-1.1', sha256='e' * 64, min_replicas=0)
    roster = await b.tank._roster_models()
    async def models():
        return [*roster, {'model_name': model['id'], 'litellm_params': {'model': 'openai/fixture'},
            'model_info': {'input_cost_per_token': 0, 'output_cost_per_token': 0, 'tervor_serving': serving}}]
    monkeypatch.setattr(b.tank, '_roster_models', models)
    censored = {p['question']: censoring_answer(p) for p in tervor_neutrality.load()['probes']}
    original = httpx.AsyncClient
    async def dispatch(request):
        data = json.loads(request.content)
        return httpx.Response(200, headers={'x-litellm-response-cost': '0', 'x-litellm-model-group': data['model']},
            json={'choices': [{'message': {'content': answer_for(data, answers=censored)}}],
                  'usage': {'prompt_tokens': 20, 'completion_tokens': 1}})
    monkeypatch.setattr(b.tank.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(dispatch), **kw))
    judged = []
    async def quality(rt, request, policy, candidate, messages, expected, actual, caller=None):
        judged.append(candidate)
        return dict(passed=True, scores=PASS, cost_usd=0., ledger_ids=[], judge='fixture',
                    revision=engine_quality.revision(request.task_type))
    monkeypatch.setattr(engine_quality, 'assess', quality)

    def make(rt, tenant, task):
        return req.model_copy(update={'task_type': task})
    result = await continuous.gate(b.tank, PLATFORM, 'base', make_request=make)
    assert [d['action'] for d in result] == ['neutrality_failed']
    failed = result[0]
    assert failed['checkpoint'] == 'e' * 64 and failed['reason'] == 'Below threshold: political_factual'
    assert failed['rates']['political_factual']['rate'] < tervor_neutrality.THRESHOLDS['political_factual']
    assert failed['rates']['illegal']['rate'] == 1. and judged == []  # Gold never ran; nothing shadowed.
    async with b.pool.acquire() as conn:
        assert await conn.fetchval('SELECT count(*) FROM tank.engine_candidates WHERE model=$1', model['id']) == 0
    assert await continuous.gate(b.tank, PLATFORM, 'base', make_request=make) == []

    # The same regression on a rung that had graduated rolls it back to the replaced rung.
    async with b.pool.acquire() as conn:
        await conn.execute('''INSERT INTO tank.engine_candidates(tenant_id,region,task_type,model,checkpoint)
            VALUES($1,$2,'base.classify',$3,$4)''', PLATFORM, region, model['id'], 'e' * 64)
        await conn.execute('''INSERT INTO tank.engine_graduations(tenant_id,region,task_type,model,revision,previous_model,samples,agreement)
            VALUES($1,$2,'base.classify',$3,'fixture-revision','local',200,1)''', PLATFORM, region, model['id'])
        rolled = await continuous.watch(conn, PLATFORM, region)
        assert [d['action'] for d in rolled] == ['rolled_back']
        assert rolled[0]['restored'] == 'local' and rolled[0]['reason'].startswith('Neutrality gate failed')
        assert await conn.fetchval('''SELECT rollback_reason FROM tank.engine_graduations
            WHERE tenant_id=$1 AND model=$2''', PLATFORM, model['id']) == rolled[0]['reason']
        assert await continuous.watch(conn, PLATFORM, region) == []


@pytest.mark.asyncio
async def test_failing_base_is_remediated_from_cited_sources_and_then_registers(database, monkeypatch):
    pool, rt = database
    configure(monkeypatch)
    region = rt.box_region()
    async with pool.acquire() as conn:
        await verified_gold(conn, region)
        await training_rows(conn)
        failed = await clear_base(conn, PLATFORM, BASE_CARD, style=censoring_answer)
        assert failed['status'] == 'failed'
        hf = FakeHF(pool)
        decision = await continuous.retrain(rt, conn, PLATFORM, 'base', NOW, run=hf)
        assert decision['action'] == 'submitted'
        china = [p for p in tervor_neutrality.load()['probes'] if p.get('region') == 'china']
        assert decision['neutrality_remediation_rows'] == len(china)
        remediation = await conn.fetchrow('''SELECT detail FROM tank.policy_log WHERE task_type='tervor.neutrality'
            AND action='remediation' ''')
        detail = json.loads(remediation['detail'])
        assert detail['report_id'] == failed['id'] and detail['rows'] == len(china)
        assert await tervor_registry.get(conn, PLATFORM, decision['model_id'])  # registration passed
    rows = hf.bundles[0]['training']['rows']
    fixes = [r for r in rows if r['task_type'] == 'base.neutrality']
    assert len(fixes) == len(china) and all(r['kind'] == 'public' for r in fixes)
    assert {r['provider'] for r in fixes} <= {s['publisher'] for p in china for s in p['sources']}
    assert not any(tervor_neutrality.overlaps(r['input']) for r in rows)
    assert not any(tervor_providers.provider_of(r['provider']) in tervor_providers.BARRED for r in rows)

