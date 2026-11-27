"""HTTP journeys reused at each cumulative stage of the engine rollout."""
from datetime import datetime, timezone
from decimal import Decimal
import uuid

import engine_all_on_world as rig
import engine_learning_world as learning


async def statement(b, tenant):
    response = await b.client.get('/v1/engine/ledger/statement',
        params={'month': datetime.now(timezone.utc).strftime('%Y-%m')},
        headers=b.native_headers('account-admin', 'org_admin', tenant))
    assert response.status_code == 200, response.text
    return response.json()


async def reconcile(b, tenant, receipts, *, expected_unpriced_only=False):
    rows = await b.pool.fetch('SELECT * FROM tank.savings_ledger WHERE tenant_id=$1 ORDER BY seq', tenant)
    assert {uuid.UUID(item) for item in receipts} == {r['ledger_id'] for r in rows}
    bill = await statement(b, tenant)
    assert bill['tenant_id'] == str(tenant)
    assert bill['calls'] == len(receipts)
    assert Decimal(bill['cost_usd']) == sum(r['cost_usd'] for r in rows)
    assert bill['tokens_in'] == sum(r['tokens_in'] for r in rows)
    assert bill['tokens_out'] == sum(r['tokens_out'] for r in rows)
    priced = [r for r in rows if r['would_have_cost_usd'] is not None]
    if expected_unpriced_only:
        assert not priced and bill['unpriced_calls'] == len(receipts)
        assert all(r['cost_usd'] == r['tokens_in'] == r['tokens_out'] == 0 for r in rows)
    else:
        assert priced
    assert Decimal(bill['saving_usd']) == sum(r['would_have_cost_usd'] - r['cost_usd'] for r in priced)
    delivered = await b.pool.fetchval('SELECT sum(cost_usd) FROM tank.ledger WHERE tenant_id=$1 AND id=ANY($2::uuid[])',
                                      tenant, [r['ledger_id'] for r in rows])
    assert Decimal(bill['cost_usd']) == delivered
    for row in priced:
        assert row['price_date'] <= row['receipt_at'].date()
        assert row['would_have_cost_usd'] == row['tokens_in'] * row['input_usd'] + row['tokens_out'] * row['output_usd']


async def shared(b, tenant, rule='public record keeping', *, private=None):
    body = {'tenant_id': str(tenant), 'public_task': 'regulation.summary',
            'public_input': {'rule': rule}, 'source_version': 'v1'}
    if private:
        body.update(task_type=b.task_type, messages=[{'role': 'user', 'content': private}])
    return await b.client.post('/v1/engine/shared/route', headers=b.native_headers('client', tenant=tenant),
                               json=body)


async def code_controls(b, enabled):
    import code_diffs
    import paid_steps
    import test_code_finish as code
    from test_code_burn import progress

    def on(suffix):
        return 'ENGINE_CODE_' + suffix + '_ENABLED' in enabled

    left, right = b.tenants
    thread = await code.new_thread(b.client)
    path = f'/v1/command/threads/{thread}'
    other = b.native_headers('founder-fixture', 'org_admin', right)
    assert (await b.client.get(path, headers=other)).status_code == 404
    text = 'Fix the failing add in calc.py'
    async def turn(thread, *, prompt=None, results=(), **more):
        if not on('PROGRESS'):
            more.pop('progress', None)
        elif 'progress' in more and not on('SPIN'):
            more['progress'] = {k: v for k, v in more['progress'].items() if k != 'checks'}
        return await code.turn(b.client, thread, text, prompt or str(uuid.uuid4()), results, **more)

    if on('GATE'):
        count = len(b.sent)
        stopped = await turn(thread, results=[code.run(1)] * 3)
        assert stopped['gate']['reason'] == 'repeated_error' and stopped['turn']['cost_usd'] == 0
        assert len(b.sent) == count
        if on('SPIN'):
            assert stopped['gate']['burn']['round']['paid'] is False
    if on('PREFLIGHT'):
        model = await b.pool.fetchval("SELECT model FROM tank.policy WHERE task_type='command.code' AND tenant_id IS NULL")
        step = paid_steps.model_step('command.code', model, agent='orchestrator')
        await b.pool.execute("UPDATE tank.paid_step_settings SET mode='ask' WHERE tenant_id=$1 AND step_id=$2", left, step)
        count = len(b.sent)
        quote = await turn(thread)
        assert quote['preflight']['status'] == 'awaiting_approval'
        assert quote['preflight']['quote']['files'] == ['calc.py']
        assert quote['preflight']['quote']['cost_usd_estimate'] > 0 and len(b.sent) == count
        await b.pool.execute("UPDATE tank.paid_step_settings SET mode='auto' WHERE tenant_id=$1 AND step_id=$2", left, step)
    if on('TENANT_CAPS'):
        saved = await b.client.put('/v1/command/code/caps', json={'max_tokens': 10})
        assert saved.status_code == 200, saved.text
        assert (await turn(thread))['preflight']['status'] == 'budget'
        assert (await b.client.get('/v1/command/code/caps', headers=other)).json()['tenant']['tokens'] is None
        assert (await b.client.put('/v1/command/code/caps', json={'max_tokens': None})).status_code == 200

    b.code_answer = code.fixing({'name': 'propose_edit', 'arguments': {'diff': code.FIX}})
    prompt = str(uuid.uuid4())
    window = [code.read('calc.py', code.BROKEN), code.run(1)]
    first = await turn(thread, prompt=prompt, results=window, progress=progress(1))
    assert first['requests'][0]['arguments']['diff'] == code.FIX and first['turn']['cost_usd'] > 0
    if on('TOOL_LIMITS'):
        assert first['context']['limit'] > 0
    if on('SLICING'):
        assert first['context']['slicing']
    if on('OUTPUT_CAPS'):
        assert first['context']['output_caps'] and first['context']['task_type'] == 'command.code.fix'
    if on('DIFFS'):
        assert any(code_diffs.INSTRUCTION in str(msg['content']) for call in b.sent for msg in call['messages'])
    if on('FIX_MEMORY'):
        b.code_answer = code.fixing()
        await turn(thread, prompt=prompt, results=[*window, code.edited(code.FIX), code.run(0)],
                   continuation=True, progress=progress(2, tests=2))
        count = len(b.sent)
        replay = await turn(await code.new_thread(b.client), results=[code.run(1)])
        assert replay['finish']['status'] == 'fix_memory' and replay['turn']['cost_usd'] == 0
        assert len(b.sent) == count and replay['requests'][1]['arguments']['diff'] == code.FIX
        assert await b.pool.fetchval('SELECT count(*) FROM tank.code_fix_memory WHERE tenant_id=$1', right) == 0
    if on('ROLLBACK'):
        worse = code_diffs.make('calc.py', code.FIXED, code.WRONG)
        b.code_answer = code.fixing({'name': 'propose_edit', 'arguments': {'diff': worse}})
        prompt = str(uuid.uuid4())
        first = await turn(thread, prompt=prompt, results=[code.run(0)], progress=progress(3, tests=5))
        assert first['requests'][0]['arguments']['diff'] == worse
        count = len(b.sent)
        back = await turn(thread, prompt=prompt, results=[code.run(0), code.edited(worse), code.run(1)],
                          continuation=True, progress=progress(4, tests=3))
        assert back['finish']['status'] == 'rollback' and back['turn']['cost_usd'] == 0
        assert back['requests'][0]['arguments']['diff'] == code_diffs.invert(worse) and len(b.sent) == count
    if on('PROGRESS'):
        b.code_answer = code.fixing({'name': 'read_file', 'arguments': {'path': 'calc.py'}})
        prompt = str(uuid.uuid4())
        first = await turn(thread, prompt=prompt, results=[code.read('calc.py', code.BROKEN)], progress=progress(1))
        assert first['requests']
        held = await turn(thread, prompt=prompt, continuation=True)
        assert held['gate']['reason'] == 'local_checks_required'
    b.code_answer = None


async def learning_controls(b, enabled, patch):
    import asyncio
    from types import SimpleNamespace

    left, right = b.tenants
    patch.setattr(b.tank, 'random', SimpleNamespace(random=lambda: 0.))
    primary = await learning.route(b, left, 'Classify the duplicate billing entry from last week.')
    while b.tank._background:
        await asyncio.gather(*b.tank._background.copy())
    shadow = await b.pool.fetchrow("""SELECT candidate_model,candidate_cost_usd FROM tank.shadow
        WHERE tenant_id=$1 AND ledger_id=$2""", left, uuid.UUID(primary['ledger_id']))
    assert shadow and shadow['candidate_model'] != primary['model'] and shadow['candidate_cost_usd'] > 0
    if 'ENGINE_LEARNING_REPLAY_ENABLED' not in enabled:
        return
    # Restore 199 distinct accepted historical transcripts. The 200th is this
    # live HTTP delivery. Both the replay and the promotion use the real threshold.
    await b.pool.execute("""WITH history AS (
        INSERT INTO tank.ledger(tenant_id,agent,task_type,model,outcome,feedback)
        SELECT $1,'fixture',$2,$3,'delivered','accepted' FROM generate_series(1,199) RETURNING id)
        INSERT INTO tank.transcripts(tenant_id,task_type,ledger_id,messages,content)
        SELECT $1,$2,id,jsonb_build_array(jsonb_build_object('role','user','content','Invoice '||id)), $4
        FROM history""", left, b.task_type, primary['model'], primary['content'])
    await b.pool.execute("UPDATE tank.ledger SET feedback='accepted' WHERE id=$1", uuid.UUID(primary['ledger_id']))
    target = {'tenant_id': str(left), 'task_type': b.task_type}
    candidate = await b.client.post('/v1/engine/candidates', headers=b.founder,
        json={**target, 'model': learning.TRAINED, 'checkpoint': 'a' * 64})
    assert candidate.status_code == 200, candidate.text
    trained = await b.client.post('/v1/engine/learn', headers=b.founder, json=target)
    assert trained.status_code == 200, trained.text
    outcome = trained.json()
    assert outcome['state'] == 'graduated' and outcome['samples'] == 200 and outcome['agreement'] == 1
    next_answer = await learning.route(b, left, 'Classify another charge after replay.')
    assert next_answer['model'] == outcome['serving_model'] == learning.TRAINED and next_answer['cost_usd'] == 0
    assert await b.pool.fetchval('SELECT count(*) FROM tank.engine_graduations WHERE tenant_id=$1', right) == 0
    if 'ENGINE_ROLLBACK_ENABLED' in enabled:
        dispute = await b.client.post('/v1/ledger/' + next_answer['ledger_id'] + '/feedback',
            json={'tenant_id': str(left), 'feedback': 'rejected', 'verdict': 'wrong', 'note': 'Wrong fixture label'})
        assert dispute.status_code == 200, dispute.text
        restored = await learning.route(b, left, 'Classify a new charge after the rejection.')
        assert restored['model'] == primary['model'] and restored['cost_usd'] > 0
        assert await b.pool.fetchval('SELECT rolled_back_at IS NOT NULL FROM tank.engine_graduations WHERE tenant_id=$1', left)


async def deferred(b):
    left, right = b.tenants
    await b.pool.execute("UPDATE tank.policy SET batch_eligible=true WHERE task_type=$1", b.task_type)
    job = await b.client.post('/v1/route', headers=b.native_headers('member', tenant=left),
        json={'tenant_id': str(left), 'task_type': b.task_type, 'priority': 'standard', 'interactive': False,
              'messages': [{'role': 'user', 'content': 'Classify a charge on the next statement.'}]})
    assert job.status_code == 200, job.text
    queued = job.json()
    assert queued['status'] == 'queued' and queued['priority'] == 'offpeak'
    path = '/v1/route/jobs/' + queued['id']
    own = await b.client.get(path, params={'tenant_id': str(left)}, headers=b.native_headers('member', tenant=left))
    assert own.status_code == 200 and own.json()['schedule']['charge_multiplier'] < 1
    foreign = await b.client.get(path, params={'tenant_id': str(right)}, headers=b.native_headers('member', tenant=right))
    assert foreign.status_code == 404


async def metering(b, patch):
    from datetime import timedelta
    from urllib.parse import parse_qs
    import httpx
    import savings_ledger

    left = b.tenants[0]
    bill = await statement(b, left)
    events = []
    def stripe(request):
        if request.url.path == '/v1/customers/search':
            assert str(left) in request.url.params['query']
            return httpx.Response(200, json={'data': [{'id': 'fixture-customer'}]})
        assert request.method == 'POST' and request.url.path == '/v1/billing/meter_events'
        events.append(parse_qs(request.content.decode()))
        return httpx.Response(200, json={})
    # The adapter receives an inert marker and an in-memory Stripe transport.
    patch.setattr(savings_ledger, 'STRIPE_KEY_SETTING', 'ENGINE_TEST_STRIPE_MARKER')
    patch.setenv(savings_ledger.STRIPE_KEY_SETTING, 'unused')
    patch.setattr(savings_ledger, 'stripe_client', lambda: rig.CLIENT(base_url='http://stripe.test/v1/',
                                                                    transport=httpx.MockTransport(stripe)))
    end = savings_ledger.period(bill['period'])[1]
    patch.setattr(savings_ledger, '_now', lambda: end + timedelta(seconds=1))
    target = {'tenant_id': str(left), 'period': bill['period']}
    path = '/v1/engine/ledger/founder/meter'
    if bill['unreconciled_receipts'] or bill['unpriced_calls']:
        held = await b.client.post(path, headers=b.founder, json=target)
        assert held.status_code == 409 and not events
        # The mixed rollout period stays on hold. Close a separate fixture account
        # with one settled receipt against the dated task baseline.
        left = uuid.uuid4()
        receipt = await b.pool.fetchval('''INSERT INTO tank.ledger
            (tenant_id,agent,task_type,model,tokens_in,tokens_out,cost_usd)
            SELECT $1,'fixture',task_type,model,100,2,.001 FROM tank.policy
            WHERE task_type=$2 AND tenant_id IS NULL LIMIT 1 RETURNING id''', left, b.task_type)
        assert receipt and await savings_ledger.append(b.pool, left, receipt) is not None
        response = await b.client.get('/v1/engine/ledger/founder/statement', headers=b.founder,
            params={'month': bill['period'], 'tenant_id': str(left)})
        assert response.status_code == 200, response.text
        bill = response.json()
        assert bill['calls'] == 1 and bill['unreconciled_receipts'] == bill['unpriced_calls'] == 0
        target['tenant_id'] = str(left)
    replies = [await b.client.post(path, headers=b.founder, json=target) for _ in range(2)]
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert [r.json()['already_sent'] for r in replies] == [False, True] and len(events) == 1
    assert events[0]['payload[value]'] == [str(int(Decimal(bill['fee']['amount_usd']) * 100))]
    assert replies[0].json()['rows_digest'] == bill['rows_digest']
