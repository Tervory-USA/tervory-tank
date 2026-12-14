"""The serving ladder, real SQL and optional cloud-local CPU inference."""
import json
import os
from urllib.parse import urlsplit
from types import SimpleNamespace

import httpx
import pytest

import engine_ladder as engine
from test_tank_tenant_boundaries import boundary  # noqa: F401


def enable_local(monkeypatch):
    monkeypatch.setenv('ENGINE_LOCAL_URL', os.environ.get('ENGINE_LOCAL_URL') or 'http://127.0.0.1:18089')
    monkeypatch.setenv('ENGINE_LARGE_URL', os.environ.get('ENGINE_LARGE_URL') or 'http://127.0.0.1:18090')


def test_rung_order_and_exact_eval(monkeypatch):
    enable_local(monkeypatch)
    assert engine.order({'model': 'skill:base.extract@2.0.0', 'escalation_model': 'sol'}) == [
        'skill:base.extract@2.0.0', 'local', 'local-large', 'llama-small', 'gpt-oss-small', 'qwen-small', 'gpt-oss', 'llama', 'sol']
    # A free local baseline never climbs to a paid seat; only smaller local rungs sit below it.
    assert engine.order({'model': 'local-large'}) == ['local', 'local-large']
    assert engine.order({'model': 'local'}) == ['local']
    # An offline local baseline still falls through to the open seats.
    monkeypatch.delenv('ENGINE_LOCAL_URL')
    assert engine.order({'model': 'local-large'}) == list(engine.OPEN)
    enable_local(monkeypatch)
    assert engine.score('billing', 'not billing', 'exact') == 0
    assert engine.score({'label': 'billing'}, '{"label":"billing"}', 'exact') == 1


@pytest.mark.asyncio
async def test_only_failed_evals_climb(monkeypatch):
    enable_local(monkeypatch)
    async def cases(*args):
        return [{'input': 'fixture'}]
    async def roster():
        return [{'name': name} for name in (*engine.LOCAL, *engine.OPEN, 'sol')]
    checked = []
    async def evaluate(rt, req, policy, model, *args):
        checked.append(model)
        return {'local': .98, 'local-large': 1}[model]
    monkeypatch.setattr(engine, 'cases', cases)
    monkeypatch.setattr(engine, 'evaluate', evaluate)
    result = await engine.select(SimpleNamespace(list_models=roster), None, {'model': 'sol'})
    assert checked == ['local', 'local-large'] and result['model'] == 'local-large'
    # A cheaper rung that cannot answer steps up to the task's own model, and only that one.
    assert result['fallbacks'] == ['sol']
    checked.clear()
    async def unknown(*args):
        checked.append(args[3])
        return None
    monkeypatch.setattr(engine, 'evaluate', unknown)
    assert (await engine.select(SimpleNamespace(list_models=roster), None, {'model': 'sol'}))['model'] == 'local'
    assert checked == ['local']


@pytest.mark.asyncio
async def test_eval_cases_do_not_cross_tenants(boundary):  # noqa: F811
    b = boundary
    for i, tenant in enumerate(b.tenants):
        req = SimpleNamespace(tenant_id=tenant, task_type='fixture.boundary')
        rows = await engine.cases(b.tank, req)
        assert len(rows) == i + 1
        assert all(row['input']['text'] == f'client secret {i}' for row in rows)


async def setup_engine(b, monkeypatch):
    enable_local(monkeypatch)
    monkeypatch.setattr(b.tank, '_roster_cache', None)
    async with b.pool.acquire() as conn:
        await conn.execute("""INSERT INTO tank.policy(task_type,model,system_prompt,max_tokens_out,cache_scope)
            VALUES('engine.classify','luna','Return exactly billing or technical, with no explanation.',32,'tenant')""")
    return b.tank.RouteRequest(tenant_id=b.tenants[0], task_type='engine.classify',
        messages=[b.tank.Message(role='user', content='Classify: I was charged twice.')])


def local_gateway(b, monkeypatch):
    """Only local models can leave this test process; paid models are fake."""
    original = httpx.AsyncClient
    calls = []
    b.model_requests = []
    async def dispatch(request):
        data = json.loads(request.content)
        b.model_requests.append(data)
        calls.append(data['model'])
        if data['model'] in engine.LOCAL:
            base = os.environ['ENGINE_LOCAL_URL'] if data['model'] == 'local' else os.environ['ENGINE_LARGE_URL']
            assert urlsplit(base).hostname in {'127.0.0.1', '::1'}
            data.pop('disable_fallbacks', None)
            data['temperature'] = 0
            async with original(trust_env=False, timeout=120) as client:
                response = await client.post(base + request.url.path, json=data)
            response.headers['x-litellm-response-cost'] = '0'
            response.headers['x-litellm-model-group'] = data['model']
            return response
        return httpx.Response(200, headers={'x-litellm-response-cost': '0.001',
            'x-litellm-model-group': data['model']}, json={'choices': [{'message': {'content': 'billing'}}],
            'usage': {'prompt_tokens': 40, 'completion_tokens': 2}})
    monkeypatch.setattr(b.tank.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(dispatch), **kw))
    return calls


@pytest.mark.asyncio
@pytest.mark.skipif(not os.environ.get('ENGINE_LOCAL_URL'), reason='real cloud-local llama.cpp server required')
async def test_classify_real_local_zero_with_receipt(boundary, monkeypatch):  # noqa: F811
    b = boundary
    req = await setup_engine(b, monkeypatch)
    calls = local_gateway(b, monkeypatch)
    answer = await b.tank.run_route(req)
    assert answer.content.strip().lower() == 'billing'
    assert answer.model == 'local' and answer.cost_usd == 0
    assert answer.engine['would_have_cost_usd'] > 0
    assert calls == ['local']
    async with b.pool.acquire() as conn:
        assert await conn.fetchval('SELECT count(*) FROM tank.engine_receipts WHERE tenant_id=$1', b.tenants[0]) == 1
        assert await conn.fetchval('SELECT count(*) FROM tank.engine_receipts WHERE tenant_id=$1', b.tenants[1]) == 0


@pytest.mark.asyncio
@pytest.mark.skipif(not os.environ.get('ENGINE_LOCAL_URL'), reason='real cloud-local llama.cpp server required')
async def test_local_does_not_enter_a_paid_provider_batch(boundary, monkeypatch):  # noqa: F811
    b = boundary
    req = await setup_engine(b, monkeypatch)
    calls = local_gateway(b, monkeypatch)
    req = req.model_copy(update={'priority': 'offpeak'})
    answer = await b.tank.run_route(req)
    assert isinstance(answer, b.tank.RouteResponse) and answer.cost_usd == 0
    req = req.model_copy(update={'priority': 'batch', 'interactive': False})
    async with b.pool.acquire() as conn:
        await conn.execute("UPDATE tank.policy SET batch_eligible=true WHERE task_type='engine.classify'")
    monkeypatch.setenv('TANK_BATCH_MIN', '1')
    result = await b.tank.route_batch(b.tank.BatchRequest(requests=[req]), caller=None)
    assert result['status'] == 'completed' and result['batch'] is False
    assert set(calls) == {'local'}


@pytest.mark.asyncio
async def test_the_task_model_itself_has_no_step_up(monkeypatch):
    async def cases(*args):
        return [{'input': 'fixture'}]
    async def roster():
        return [{'name': 'sol'}]
    async def evaluate(*args):
        return 1
    monkeypatch.setattr(engine, 'cases', cases)
    monkeypatch.setattr(engine, 'evaluate', evaluate)
    monkeypatch.setattr(engine, 'order', lambda policy: ['sol'])
    result = await engine.select(SimpleNamespace(list_models=roster), None, {'model': 'sol'})
    assert result['model'] == 'sol' and result['fallbacks'] == []



@pytest.mark.asyncio
async def test_a_rung_whose_provider_refuses_is_skipped(monkeypatch):
    from fastapi import HTTPException
    async def cases(*args):
        return [{'input': 'fixture'}]
    async def roster():
        return [{'name': name} for name in ('llama-small', 'qwen-small', 'sol')]
    async def evaluate(rt, req, policy, model, *args):
        if model == 'llama-small':
            raise HTTPException(502, {'ledger_id': 'x', 'upstream': {'error': {'code': '402'}}})
        return 1
    monkeypatch.setattr(engine, 'cases', cases)
    monkeypatch.setattr(engine, 'evaluate', evaluate)
    monkeypatch.setattr(engine, 'order', lambda policy: ['llama-small', 'qwen-small', 'sol'])
    result = await engine.select(SimpleNamespace(list_models=roster), None, {'model': 'sol'})
    assert result['model'] == 'qwen-small' and result['fallbacks'] == ['sol']
    assert result['_engine']['attempts'][0] == {'model': 'llama-small', 'agreement': None, 'unavailable': 'provider refused'}

    async def broken(rt, req, policy, model, *args):
        raise HTTPException(502, {'ledger_id': 'x'})
    monkeypatch.setattr(engine, 'evaluate', broken)
    # The task's own model still serves when its own check cannot run (unscored, never skipped).
    result = await engine.select(SimpleNamespace(list_models=roster), None, {'model': 'sol'})
    assert result['model'] == 'sol' and result['_engine']['attempts'][-1]['unscored'] == 'provider refused'
    async def other(rt, req, policy, model, *args):
        raise HTTPException(503, 'not a provider refusal')
    monkeypatch.setattr(engine, 'evaluate', other)
    with pytest.raises(HTTPException):
        await engine.select(SimpleNamespace(list_models=roster), None, {'model': 'sol'})


@pytest.mark.asyncio
async def test_a_rung_whose_paid_eval_is_held_is_skipped(monkeypatch):
    from paid_steps import ShadowHold
    async def cases(*args):
        return [{'input': 'fixture'}]
    async def roster():
        return [{'name': name} for name in ('llama-small', 'qwen-small', 'sol')]
    async def evaluate(rt, req, policy, model, *args):
        if model == 'llama-small':
            raise ShadowHold(409, 'Paid evaluation requires a bounded deployment quote')
        return 1
    monkeypatch.setattr(engine, 'cases', cases)
    monkeypatch.setattr(engine, 'evaluate', evaluate)
    monkeypatch.setattr(engine, 'order', lambda policy: ['llama-small', 'qwen-small', 'sol'])
    result = await engine.select(SimpleNamespace(list_models=roster), None, {'model': 'sol'})
    assert result['model'] == 'qwen-small'
    assert result['_engine']['attempts'][0]['unavailable'] == 'evaluation held'

