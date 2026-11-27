"""Exercise Tank's controls together, over TCP, in the founder's activation order."""
from decimal import Decimal
import re
import uuid

import pytest

from engine_all_on_scenarios import code_controls, deferred, learning_controls, metering, reconcile, shared, statement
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
        await reconcile(b, right, [hit['ledger_id']], expected_unpriced_only=True)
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
