"""Exercise Tank's controls together, over TCP, in the founder's activation order."""
from datetime import datetime, timezone
from decimal import Decimal
import re
import uuid

import pytest

import engine_all_on_world as rig
import engine_learning_world as learning


@pytest.fixture
def postgres(tmp_path):
    server = rig.database(tmp_path / 'postgres')
    try:
        yield server.get_uri()
    finally:
        server.cleanup()


def test_rollout_inventories_every_engine_setting():
    names = {name for path in (rig.ROOT / 'tank').rglob('*.py')
             for name in re.findall(r'\bENGINE_[A-Z0-9_]+\b', path.read_text())}
    assert set(rig.ORDER) | rig.OPTIONS.keys() == names
    assert len(set(rig.ORDER)) == len(rig.ORDER)


async def statement(b, tenant):
    response = await b.client.get('/v1/engine/ledger/statement',
        params={'month': datetime.now(timezone.utc).strftime('%Y-%m')},
        headers=b.native_headers('account-admin', 'org_admin', tenant))
    assert response.status_code == 200, response.text
    return response.json()


async def reconcile(b, tenant, receipts):
    rows = await b.pool.fetch('SELECT * FROM tank.savings_ledger WHERE tenant_id=$1 ORDER BY seq', tenant)
    assert {uuid.UUID(item) for item in receipts} == {r['ledger_id'] for r in rows}
    bill = await statement(b, tenant)
    assert bill['tenant_id'] == str(tenant)
    assert bill['calls'] == len(receipts)
    assert Decimal(bill['cost_usd']) == sum(r['cost_usd'] for r in rows)
    assert bill['tokens_in'] == sum(r['tokens_in'] for r in rows)
    assert bill['tokens_out'] == sum(r['tokens_out'] for r in rows)
    priced = [r for r in rows if r['would_have_cost_usd'] is not None]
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


@pytest.mark.asyncio
async def test_shared_hit_has_its_own_savings_row(postgres, monkeypatch):
    async with rig.instance(monkeypatch, postgres, rig.ORDER) as b:
        left, right = b.tenants
        first = await shared(b, left)
        assert first.status_code == 200, first.text
        assert first.json()['public']['stored'] and not first.json()['public']['served_from_store']
        sent = len(b.sent)
        hit = await shared(b, right)
        assert hit.status_code == 200, hit.text
        first, hit = first.json()['public'], hit.json()['public']
        assert hit['served_from_store'] and hit['content'] == first['content'] and hit['cost_usd'] == 0
        assert len(b.sent) == sent and hit['ledger_id'] != first['ledger_id']
        await reconcile(b, left, [first['ledger_id']])
        await reconcile(b, right, [hit['ledger_id']])
        for tenant, other, marker in ((left, right, 'private invoice cedar'), (right, left, 'private invoice juniper')):
            mixed = await shared(b, tenant, private=marker)
            assert mixed.status_code == 200, mixed.text
            parts = mixed.json()
            assert parts['public']['served_from_store'] and parts['client']['cost_usd'] > 0
            ledger_id = parts['client']['ledger_id']
            transcript = await b.pool.fetchval('SELECT messages FROM tank.transcripts WHERE tenant_id=$1 AND ledger_id=$2',
                                               tenant, uuid.UUID(ledger_id))
            assert marker in transcript
            assert not await b.pool.fetchval('SELECT EXISTS (SELECT FROM tank.transcripts WHERE tenant_id=$1 AND messages::text LIKE $2)',
                                             other, '%' + marker + '%')
            assert not await b.pool.fetchval('SELECT EXISTS (SELECT FROM tank.engine_shared_work s WHERE to_jsonb(s)::text LIKE $1)',
                                             '%' + marker + '%')
            denied = await b.client.post('/v1/ledger/' + ledger_id + '/feedback', headers=b.native_headers('client', tenant=other),
                                         json={'tenant_id': str(other), 'feedback': 'rejected', 'verdict': 'wrong'})
            assert denied.status_code == 404


@pytest.mark.asyncio
async def test_repeated_question(postgres, monkeypatch):
    import request_router
    import router_scoreboard

    async with rig.instance(monkeypatch, postgres, rig.ORDER) as b:
        left, right = b.tenants
        first = await learning.route(b, left)
        await request_router.drain()
        roster = {row['name'] for row in await b.tank.list_models()}
        await router_scoreboard.refresh(b.pool, left, b.tank.box_region(), b.task_type, roster=roster,
                                        platform_tenant=b.tank.PLATFORM_TENANT)
        second, cached = [await learning.route(b, left) for _ in range(2)]
        router = second['engine']['router']
        assert router['mode'] == 'shadow' and router['reason'] == 'ladder_pick_cheapest_passing'
        assert router['chosen_model'] == second['model'] and router['latency_aware']
        assert first['engine']['memory_hits'] == 0 and second['engine']['memory_hits'] == 1
        assert cached['cache_layer'] == 'C1' and cached['cost_usd'] == 0
        assert second['engine']['cache_layers']['C4']['hits'] == 1
        assert second['engine']['cache_layers']['C5']['cached_tokens'] > 0
        foreign = await learning.route(b, right)
        assert foreign['cost_usd'] > 0 and foreign['engine']['memory_hits'] == 0
        for answer, tenant in [(first, left), (second, left), (cached, left), (foreign, right)]:
            receipt = answer['engine']['router']
            duration = await b.pool.fetchval('SELECT decision_ms FROM tank.router_decisions WHERE tenant_id=$1 AND ledger_id=$2',
                                             tenant, uuid.UUID(answer['ledger_id']))
            assert duration == receipt['decision_ms'] and duration >= 0
        await reconcile(b, left, [r['ledger_id'] for r in (first, second, cached)])
        await reconcile(b, right, [foreign['ledger_id']])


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


@pytest.mark.asyncio
async def test_all_on_code_controls(postgres, monkeypatch):
    async with rig.instance(monkeypatch, postgres, rig.ORDER) as b:
        await code_controls(b, rig.ORDER)


@pytest.mark.asyncio
async def test_preflight_approval_survives_distinct_paid_turns(postgres, monkeypatch):
    """Equal prepared input on separate reservations must never reclaim the earlier receipt."""
    import test_code_finish as code
    from test_code_burn import progress

    async with rig.instance(monkeypatch, postgres, rig.ORDER) as b:
        thread, prompt = await code.new_thread(b.client), str(uuid.uuid4())
        text = 'Fix the failing add in calc.py'
        await b.pool.execute("UPDATE tank.paid_step_settings SET mode='ask' WHERE tenant_id=$1 AND step_id LIKE '%.command.code.model.%'", b.tenants[0])
        b.code_answer = code.fixing({'name': 'propose_edit', 'arguments': {'diff': code.FIX}})
        held = await code.turn(b.client, thread, text, prompt, progress=progress(1))
        approval = held['preflight']['approval_id']
        approved = await b.client.post('/v1/command/paid-steps/approvals/' + approval,
                                       json={'approve': True, 'reason': 'Accept this fixture quote'})
        assert approved.status_code == 200, approved.text
        first = await code.turn(b.client, thread, text, prompt, continuation=True, progress=progress(2, tests=2))
        second = await code.turn(b.client, thread, text, prompt, continuation=True, progress=progress(3, tests=3))
        rows = [answer['receipt']['rows'][0] for answer in (first, second)]
        assert rows[0]['ledger_id'] != rows[1]['ledger_id']
        assert rows[0]['step_id'] != rows[1]['step_id']
        for row in rows:
            reference = await b.pool.fetchrow("SELECT task_id,paid_step_approval_id FROM tank.ledger WHERE id=$1",
                                              uuid.UUID(row['ledger_id']))
            assert str(reference['task_id']) == row['step_id']
            assert str(reference["paid_step_approval_id"]) == approval
        await code.turn(b.client, thread, text, prompt, continuation=True, progress=progress(4, tests=3))
        calls = len(b.sent)
        stopped = await code.turn(b.client, thread, text, prompt, continuation=True, progress=progress(5, tests=3))
        assert stopped['gate']['reason'] == 'no_progress' and stopped['turn']['cost_usd'] == 0
        assert stopped['gate']['burn']['saved']['no_progress']['stops'] == 1 and len(b.sent) == calls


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
    replies = [await b.client.post(path, headers=b.founder, json=target) for _ in range(2)]
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert [r.json()['already_sent'] for r in replies] == [False, True] and len(events) == 1
    assert events[0]['payload[value]'] == [str(int(Decimal(bill['fee']['amount_usd']) * 100))]
    assert replies[0].json()['rows_digest'] == bill['rows_digest']


@pytest.mark.parametrize('switch', rig.ORDER, ids=lambda name: name.removeprefix('ENGINE_').removesuffix('_ENABLED'))
@pytest.mark.asyncio
async def test_founder_rollout(postgres, monkeypatch, switch):
    index = rig.ORDER.index(switch)
    before, enabled = rig.ORDER[:index], rig.ORDER[:index + 1]
    async with rig.instance(monkeypatch, postgres, before) as b:
        left, right = b.tenants
        old = await learning.route(b, left, 'Classify a charge before rollout.', user='earlier-user')
        earlier = [] if not before else [old['ledger_id']]
        # Enable exactly one additional setting on a database containing genuine earlier traffic.
        b.activate(switch)
        first, second, cached = [await learning.route(b, left) for _ in range(3)]
        foreign = await learning.route(b, right)
        assert first['cost_usd'] > 0 and second['engine']['memory_hits'] == 1
        assert cached['cost_usd'] == 0 and cached['rung'] == 4
        assert foreign['cost_usd'] > 0 and foreign['engine']['memory_hits'] == 0
        if 'ENGINE_C1_ENABLED' in enabled:
            assert cached['cache_layer'] == 'C1' and cached['engine']['cache_layers']['C1']['hits'] == 1
        if 'ENGINE_C4_ENABLED' in enabled:
            assert second['engine']['cache_layers']['C4']['hits'] == 1
        if 'ENGINE_C5_ALL_PROVIDERS_ENABLED' in enabled:
            assert second['engine']['reuse']['prompt_cache']['cached_tokens'] > 0
        if 'ENGINE_ROUTER_ENABLED' in enabled:
            decision = first['engine']['router']
            assert decision['latency_aware'] and decision['served_model'] == first['model']
            time = await b.pool.fetchval('SELECT decision_ms FROM tank.router_decisions WHERE tenant_id=$1 AND ledger_id=$2',
                                         left, uuid.UUID(first['ledger_id']))
            assert time == decision['decision_ms'] and time >= 0
        if 'ENGINE_ROUTER_LATENCY_ENABLED' in enabled and 'ENGINE_ROUTER_ENABLED' not in enabled:
            import request_router
            assert request_router.latency_enabled() and 'router' not in first['engine']
        mine = earlier + [r['ledger_id'] for r in (first, second, cached)]
        theirs = [foreign['ledger_id']]
        if 'ENGINE_SHARED_WORK_ENABLED' in enabled:
            source, hit = await shared(b, left), await shared(b, right)
            assert source.status_code == hit.status_code == 200
            source, hit = source.json()['public'], hit.json()['public']
            assert source['stored'] and not source['served_from_store'] and hit['served_from_store']
            assert source['content'] == hit['content'] and hit['cost_usd'] == 0
            assert (await shared(b, right, rule=str(left))).status_code == 422
            mine.append(source['ledger_id'])
            theirs.append(hit['ledger_id'])
        await reconcile(b, left, mine)
        await reconcile(b, right, theirs)
        if 'ENGINE_STATUS_NUMBERS_ENABLED' in enabled:
            from test_engine_learning_proof import status
            status_row = await status(b, left)
            assert status_row['learning']['cache_hits_by_layer']['C2'] > 0
        if 'ENGINE_CODE_GATE_ENABLED' in enabled:
            await code_controls(b, enabled)
        if 'ENGINE_CODE_ADMISSION_ENABLED' in enabled:
            import code_admission
            import test_code_finish as code
            monkeypatch.setenv(code_admission.PER_MINUTE, '1')
            thread = await code.new_thread(b.client)
            count = len(b.sent)
            hold = await code.turn(b.client, thread, 'Fix calc.py', str(uuid.uuid4()))
            assert hold['finish']['admission']['reason'] == 'per_minute'
            assert hold['turn']['cost_usd'] == 0 and len(b.sent) == count
        if 'ENGINE_SHADOW_COVERAGE_ENABLED' in enabled:
            await learning_controls(b, enabled, monkeypatch)
        if 'ENGINE_I8_ENABLED' in enabled:
            await deferred(b)
        if 'ENGINE_STRIPE_METERING_ENABLED' in enabled:
            await metering(b, monkeypatch)


@pytest.mark.asyncio
async def test_rejected_graduation_is_recorded_across_policy_revision(postgres, monkeypatch):
    async with rig.instance(monkeypatch, postgres, rig.ORDER) as b:
        await learning_controls(b, rig.ORDER, monkeypatch)


@pytest.mark.asyncio
async def test_first_statement_survives_the_entire_rollout(postgres, monkeypatch):
    async with rig.instance(monkeypatch, postgres, ()) as b:
        left, right = b.tenants
        assert (await b.client.get('/v1/engine/ledger/statement', params={'month': '2026-01'})).status_code == 404
        b.activate(rig.ORDER[0])
        delivered = await learning.route(b, left)
        initial = await statement(b, left)
        assert initial['calls'] == 1 and Decimal(initial['cost_usd']) == Decimal(str(delivered['cost_usd']))
        for switch in rig.ORDER[1:]:
            b.activate(switch)
            assert await statement(b, left) == initial, switch
            assert (await statement(b, right))['calls'] == 0, switch
