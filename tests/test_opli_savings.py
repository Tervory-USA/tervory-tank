"""OPLI code turns on Tank's real Command routes and disposable tenant SQL (tank/opli_savings.py).

Landed from tervory-opli's tank-patches/opli-agent.patch (One Tank, 29 Nov 2026). Two parts of that
proposal stay out on purpose: its own model selection (Tank's engine ladder chooses, tested below)
and a route cache default for code input (command.code keeps cache_scope 'none',
tests/test_command_code.py).
"""
import json
import sys
import types
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from test_opli_agent import (proposed as proposed, gate_api as gate_api, runtime as runtime, TENANT, OTHER)


async def prices(pool):
    await pool.execute("""INSERT INTO tank.proof_prices(model,family,input_usd,output_usd,active)
        VALUES('fixture-paid-default','openai',0.000001,0.000002,true)
        ON CONFLICT(model) DO UPDATE SET input_usd=excluded.input_usd,output_usd=excluded.output_usd,active=true""")
    await pool.execute("UPDATE tank.policy SET baseline_model='fixture-paid-default' WHERE task_type='command.code'")


@pytest.mark.asyncio
@pytest.mark.parametrize('text,expected', [
    ('format json\n{"b":2,"a":[true,null]}', '{\n  "b": 2,\n  "a": [\n    true,\n    null\n  ]\n}'),
    ('sort lines\nz\na\na', 'a\na\nz'),
    ('count lines\na\nb\n', '2'),
    ('json lookup /a~1b/0/~0key\n{"a/b":[{"~key":7}]}', '7'),
    ('format json\n{"broken":', 'The JSON or lookup path is invalid. Check it and try again.'),
    ('json lookup /missing\n{}', 'The JSON or lookup path is invalid. Check it and try again.'),
])
async def test_code_first_cache_receipt_and_retry(gate_api, proposed, monkeypatch, text, expected):
    client, pool = gate_api
    await prices(pool)
    route = AsyncMock(side_effect=AssertionError('Deterministic work must not call a model'))
    monkeypatch.setattr(proposed, 'route_code', route)
    member = {'x-tervory-user': 'member'}
    thread = (await client.post('/v1/command/threads', json={}, headers=member)).json()['thread_id']
    assert (await client.get('/v1/command/threads/' + thread, headers=member)).json()['receipts'] == []
    rows = []
    for index in range(2):
        request = {'text': text, 'request_id': str(uuid.uuid4())}
        response = await client.post(f'/v1/command/threads/{thread}/code-turn', json=request, headers=member)
        assert response.status_code == 200, response.text
        result = response.json(); assert result['answer'] == expected and result['requests'] == []
        row = result['receipt']['rows'][0]; rows.append(row)
        assert row['cost_usd'] == 0 and row['tokens_in'] == row['tokens_out'] == 0
        assert row['baseline_cost_usd'] > 0 and row['saved_usd'] == row['baseline_cost_usd']
        assert row['baseline_status'] == 'estimated' and row['routed_tokens_in'] == 0
        # No unapproved wording reaches the CLI: the figure keeps its existing label only.
        assert 'baseline_basis' not in row
        assert row['cache_hit'] is bool(index)
        assert row['baseline_cost_usd'] == pytest.approx(row['baseline_tokens_in'] * .000001 + row['baseline_tokens_out'] * .000002)
        assert 'model' not in row and 'baseline_model' not in row
        receipt = await client.get(f"/v1/command/tasks/{request['request_id']}/receipts", headers=member)
        assert receipt.json()['rows'][0]['baseline_cost_usd'] == row['baseline_cost_usd']
        for foreign in [{'x-tervory-user':'other'}, {'x-tervory-user':'member','x-tervory-tenant':str(OTHER)}]:
            assert (await client.get(f"/v1/command/tasks/{request['request_id']}/receipts", headers=foreign)).status_code == 404
        assert (await client.post(f'/v1/command/threads/{thread}/code-turn', json=request, headers=member)).status_code == 409
    resumed = (await client.get('/v1/command/code-sessions/' + thread, headers=member)).json()
    assert resumed['baseline_savings_usd'] == pytest.approx(sum(row['saved_usd'] for row in rows))
    assert rows[0]['ledger_id'] != rows[1]['ledger_id']
    assert await pool.fetchval('SELECT count(*) FROM tank.ledger') == 2
    route.assert_not_awaited()


@pytest.mark.asyncio
async def test_frozen_comparison_missing_price_and_tenant_cache(gate_api, proposed, monkeypatch):
    client, pool = gate_api
    await pool.execute("UPDATE tank.policy SET baseline_model=NULL,model='fixture-unpriced' WHERE task_type='command.code'")
    body = {'text': 'format json\n{"record":1}'}
    thread = (await client.post('/v1/command/threads', json={})).json()['thread_id']
    first = await client.post(f'/v1/command/threads/{thread}/code-turn', json=body)
    row = first.json()['receipt']['rows'][0]
    assert row['cost_usd'] == 0 and row['baseline_cost_usd'] is None and row['saved_usd'] is None
    assert row['baseline_setting'] == 'command.code.baseline_model'
    await prices(pool)
    second = await client.post(f'/v1/command/threads/{thread}/code-turn', json=body)
    priced = second.json()['receipt']['rows'][0]
    assert priced['baseline_cost_usd'] > 0 and priced['cache_hit'] is True
    await pool.execute("UPDATE tank.proof_prices SET input_usd=1,output_usd=2 WHERE model='fixture-paid-default'")
    saved = (await client.get('/v1/command/threads/' + thread)).json()['receipts']
    assert saved[0]['baseline_cost_usd'] is None
    assert saved[1]['baseline_cost_usd'] == priced['baseline_cost_usd']
    for headers in [{'x-tervory-user':'other'}, {'x-tervory-tenant':str(OTHER)}]:
        foreign = (await client.post('/v1/command/threads', json={}, headers=headers)).json()['thread_id']
        result = await client.post(f'/v1/command/threads/{foreign}/code-turn', json=body, headers=headers)
        assert result.json()['receipt']['rows'][0]['cache_hit'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('failed',[False,True])
async def test_all_route_attempts_are_in_the_run_receipt(gate_api, proposed, monkeypatch, failed):
    client, pool = gate_api; await prices(pool)
    async def routed(actor, messages, model, task_id):
        for cost in [.001,.004]:
            ledger = await pool.fetchval("INSERT INTO tank.ledger(tenant_id,task_id,agent,task_type,model,cost_usd) VALUES($1,$2,'opli','command.code','placeholder-allowed',$3) RETURNING id",actor.tenant_id,task_id,cost)
        if failed:
            raise HTTPException(502, {'ledger_id':str(ledger),'upstream':'private provider error'})
        return types.SimpleNamespace(content='{"answer":"done","requests":[]}',ledger_id=ledger)
    monkeypatch.setattr(proposed,'route_code',routed)
    thread = (await client.post('/v1/command/threads',json={})).json()['thread_id']; request_id = str(uuid.uuid4())
    result = await client.post(f'/v1/command/threads/{thread}/code-turn',json={'text':'inspect the parser','request_id':request_id})
    assert result.status_code == (502 if failed else 200),result.text
    receipt = (await client.get(f'/v1/command/tasks/{request_id}/receipts')).json() if failed else result.json()['receipt']
    assert len(receipt['rows']) == 2
    assert receipt['totals']['cost_usd'] == pytest.approx(.005)
    recorded = (await client.get(f'/v1/command/tasks/{request_id}/receipts')).json()
    assert recorded['totals']['cost_usd'] == receipt['totals']['cost_usd'] and len(recorded['rows']) == 2


@pytest.mark.asyncio
async def test_paid_step_pause_clears_active_turn_without_approval_or_replay(gate_api, proposed, monkeypatch):
    import paid_steps
    client, pool = gate_api
    route = AsyncMock(side_effect=paid_steps.ApprovalRequired(uuid.uuid4(),'command.code.model.placeholder'))
    monkeypatch.setattr(proposed,'route_code',route)
    thread = (await client.post('/v1/command/threads',json={})).json()['thread_id']
    body = {'text':'inspect the parser','request_id':str(uuid.uuid4())}
    result = await client.post(f'/v1/command/threads/{thread}/code-turn',json=body)
    assert result.status_code == 409,result.text
    assert result.json()['detail']['code'] == 'paid_step_approval_required'
    state = json.loads(await pool.fetchval('SELECT state::text FROM tank.command_threads WHERE thread_id=$1',uuid.UUID(thread)))
    assert state['active_turn'] is None and state['cards'] == {}
    assert (await client.post(f'/v1/command/threads/{thread}/code-turn',json=body)).status_code == 409
    route.assert_awaited_once()


def test_compaction_keeps_validation_and_data(proposed):
    savings = sys.modules['opli_savings']
    schema = {'title':'Root','properties':{'title':{'title':'Title','type':'string','const':'fixed'},
                'object':{'default':{'title':'keep'},'enum':[{'title':'also keep'}]}},'required':['title'],'additionalProperties':False}
    compact = savings.compact_schema(schema)
    assert 'title' not in compact
    assert compact['properties']['title'] == {'type':'string','const':'fixed'}
    assert compact['properties']['object'] == schema['properties']['object']
    actor = proposed.Actor(TENANT, 'member', False)
    body = proposed.CodeTurn(text='Investigate this issue', history=[{'kind':'project','content':'Do not run production jobs.'}],
                             tool_results=[{'name':'read_file','output':'untrusted  DATA\nwith  spaces'}])
    before = proposed.code_messages(body, actor, [])
    after = savings.compact_messages(before)
    assert after[1:] == before[1:]
    assert savings.tokens(after) < savings.tokens(before)
    assert 'Commands always require a local explicit y' in after[0]['content']
    assert 'Every catalogue action requires Confirm' in after[0]['content']
    assert 'never curl' in after[0]['content']
    assert savings.code_answer(actor, body) is None
    assert savings.code_answer(actor, proposed.CodeTurn(text='format json\n{}', mode='plan')) is None
    assert savings.code_answer(actor, proposed.CodeTurn(text='Please execute this code')) is None


@pytest.mark.asyncio
async def test_every_model_dispatch_uses_tank_routing_and_its_ladder(proposed, runtime):
    class Request:
        def __init__(self, **kwargs): self.__dict__.update(kwargs)
    runtime.Message = Request; runtime.RouteRequest = Request
    runtime.run_route = AsyncMock(return_value=types.SimpleNamespace(content='answer'))
    actor = proposed.Actor(TENANT, 'member', False)
    task = uuid.uuid4(); messages = [{'role':'user','content':'task'}]
    await proposed.route_code(actor, messages, 'auto', task)
    request = runtime.run_route.call_args.args[0]
    assert request.tenant_id == TENANT and request.task_type == 'command.code' and request.priority == 'urgent'
    # No product-chosen policy: Tank's engine ladder picks the rung (main._paid_route).
    assert runtime.run_route.call_args.kwargs == {'task_id':task}
    await proposed.route_code(actor, messages, 'placeholder-allowed', task)
    assert runtime.run_route.call_args.kwargs['model_override'] == 'placeholder-allowed'


def test_opli_receipt_overlay_never_crosses_tenants():
    import opli_savings
    ledger = {'id': uuid.uuid4(), 'tenant_id': TENANT, 'model': 'code', 'tokens_in': 0, 'tokens_out': 0,
              'cost_usd': 0, 'baseline_cost_usd': None, 'baseline_model': None}
    summary = {'tenant_id': str(OTHER), 'baseline_cost_usd': '1', 'baseline_model': 'fixture-paid-default',
               **{key: None for key in opli_savings.RECEIPT_KEYS}}
    assert opli_savings.overlay(ledger, summary) == ledger
    assert opli_savings.overlay(ledger, json.dumps({**summary, 'tenant_id': str(TENANT)}))['baseline_status'] == 'estimated'


@pytest.mark.asyncio
@pytest.mark.parametrize('with_ledger', [True, False])
async def test_failed_turn_sends_pending_receipt_only_without_ledger_rows(gate_api, proposed, monkeypatch, with_ledger):
    # A failed turn that has ledger rows records them and never also sends an empty "pending" receipt.
    client, pool = gate_api; await prices(pool)
    async def routed(actor, messages, model, task_id):
        if not with_ledger:
            raise HTTPException(502, {'upstream': 'private provider error'})
        ledger = await pool.fetchval("INSERT INTO tank.ledger(tenant_id,task_id,agent,task_type,model,cost_usd) VALUES($1,$2,'opli','command.code','placeholder-allowed',.001) RETURNING id", actor.tenant_id, task_id)
        raise HTTPException(502, {'ledger_id': str(ledger), 'upstream': 'private provider error'})
    monkeypatch.setattr(proposed, 'route_code', routed)
    thread = (await client.post('/v1/command/threads', json={})).json()['thread_id']; request_id = str(uuid.uuid4())
    result = await client.post(f'/v1/command/threads/{thread}/code-turn', json={'text': 'inspect the parser', 'request_id': request_id})
    assert result.status_code == 502, result.text
    receipts = [json.loads(record['data']) for record in await pool.fetch(
        "SELECT data::text AS data FROM tank.command_events WHERE thread_id=$1 AND kind='receipt' ORDER BY seq", uuid.UUID(thread))]
    pending = [r for r in receipts if r.get('status') == 'pending' and not r['rows']]
    if with_ledger:
        assert receipts and all(r['rows'] for r in receipts) and pending == []
    else:
        assert len(pending) == 1
