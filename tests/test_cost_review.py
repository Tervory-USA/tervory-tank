"""The automatic review of model runs with no cost (founder, 29 Nov 2026), on real Tank SQL.

Each not_set case is created by Tank's own code (run_route and the off-peak worker), with
only the paid gateway stubbed. The review then ends each run with its cost and source, or
with the recorded reason why the cost can never be known. Nothing is invented, no zero
stands in for an unknown cost, another tenant's run is never touched, and a second pass
changes nothing. The RLS part runs on the disposable row-security database.
"""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

import cost_review
import priority_queue as queue
import test_tank_priority_offpeak as offpeak
import test_tenant_rls as rls
from tenant_db import TenantPool, tenant_scope

boundary = offpeak.boundary
ladder = offpeak.ladder
database = rls.database
UTC = timezone.utc
OPEN = datetime(2026, 10, 28, 4, tzinfo=UTC)


def gateway(b, monkeypatch, *, headers=None, usage=None):
    """The paid gateway's answer; everything else is Tank's own code."""
    class Gateway:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            b.sent.append(kwargs['json'])
            return httpx.Response(200, headers={'content-type': 'application/json', **(headers or {})},
                json={'choices': [{'message': {'content': json.dumps({'text': 'Offline answer', 'actions': []})}}],
                      'usage': usage or {'prompt_tokens': 100, 'completion_tokens': 50, 'prompt_cache_hit_tokens': 20}},
                request=httpx.Request('POST', url))
    monkeypatch.setattr(b.tank.httpx, 'AsyncClient', Gateway)


async def queued(b, tenant):
    return await b.tank.run_route(offpeak.request(b, tenant, text='Offline input', priority='offpeak'))


async def ledger(b, tenant):
    async with b.pool.acquire() as conn:
        rows = await conn.fetch('SELECT * FROM tank.ledger WHERE tenant_id=$1 ORDER BY ts,id', tenant)
        reviews = await conn.fetch('SELECT * FROM tank.cost_reviews WHERE tenant_id=$1 ORDER BY ledger_id', tenant)
    return [dict(r) for r in rows], {r['ledger_id']: dict(r) for r in reviews}


async def offpeak_cases(b, monkeypatch, tenant):
    """Every off-peak not_set case, made by the off-peak worker. Returns job ids by case."""
    clock, _ = await offpeak.prepare(b, monkeypatch)
    jobs = {}
    # Never dispatched: the policy changed while the job waited.
    jobs['not_dispatched'] = (await queued(b, tenant)).id
    async with b.pool.acquire() as conn:
        await conn.execute('UPDATE tank.policy SET updated_at=now() WHERE tenant_id=$1', tenant)
    clock[0] = OPEN
    await queue.process_once(b.tank)
    # The gateway never answered.
    clock[0] = datetime(2026, 10, 28, 2, tzinfo=UTC)
    jobs['offpeak_failed'] = (await queued(b, tenant)).id
    monkeypatch.setattr(b.tank.httpx.AsyncClient, 'post', AsyncMock(side_effect=httpx.ReadTimeout('offline failure')))
    clock[0] = OPEN
    await queue.process_once(b.tank)
    # Answered by another model than the one booked.
    clock[0] = datetime(2026, 10, 28, 2, tzinfo=UTC)
    jobs['other_model'] = (await queued(b, tenant)).id
    gateway(b, monkeypatch, headers={'x-litellm-model-group': 'deepseek-pro'})
    clock[0] = OPEN
    await queue.process_once(b.tank)
    # Returned with no cost figure (no cache-hit count, so the off-peak rate cannot apply).
    clock[0] = datetime(2026, 10, 28, 2, tzinfo=UTC)
    jobs['no_cost_figure'] = (await queued(b, tenant)).id
    gateway(b, monkeypatch, usage={'prompt_tokens': 100, 'completion_tokens': 50})
    clock[0] = OPEN
    await queue.process_once(b.tank)
    # Interrupted mid-dispatch: never repeated, outcome unknown.
    clock[0] = datetime(2026, 10, 28, 2, tzinfo=UTC)
    jobs['interrupted'] = (await queued(b, tenant)).id
    async with b.pool.acquire() as conn:
        await conn.execute("UPDATE tank.offpeak_jobs SET status='dispatching' WHERE id=$1", jobs['interrupted'])
    await queue.process_once(b.tank)
    # Still waiting for its window: under way, so never reviewed yet.
    jobs['still_queued'] = (await queued(b, tenant)).id
    return clock, jobs


EXPECTED = {
    'not_dispatched': ('settled', 'not_dispatched', 'offpeak_job:policy_changed', Decimal(0)),
    'offpeak_failed': ('unknowable', 'gateway_did_not_answer', None, None),
    'other_model': ('unknowable', 'answered_by_other_model', None, None),
    'no_cost_figure': ('unknowable', 'no_cost_reported', None, None),
    'interrupted': ('unknowable', 'dispatch_interrupted', None, None),
}


@pytest.mark.asyncio
async def test_offpeak_runs_are_reviewed_to_a_cost_or_a_reason_and_a_second_pass_changes_nothing(ladder, monkeypatch):
    b = ladder
    tenant, other = b.tenants
    clock, jobs = await offpeak_cases(b, monkeypatch, tenant)
    await offpeak.policy(b, other, model='deepseek-flash', rung=1, max_cost_usd=1)
    gateway(b, monkeypatch, usage={'prompt_tokens': 100, 'completion_tokens': 50})
    others = (await queued(b, other)).id
    clock[0] = OPEN
    await queue.process_once(b.tank, job_id=others)
    rows, _ = await ledger(b, tenant)
    by_id = {row['id']: row for row in rows}
    assert all(by_id[job]['cost_status'] == 'not_set' for job in jobs.values())
    before_other = (await ledger(b, other))[0]
    assert before_other[0]['id'] == others and before_other[0]['cost_status'] == 'not_set'

    counts = await cost_review.review(b.tank, tenant)
    assert counts == {'settled': 1, 'unknowable': 4, 'waiting': 0}
    rows, reviews = await ledger(b, tenant)
    by_id = {row['id']: row for row in rows}
    for case, (outcome, reason, source, cost) in EXPECTED.items():
        review = reviews[jobs[case]]
        assert (review['outcome'], review['reason'], review['source'], review['cost_usd']) == (outcome, reason, source, cost), case
        if outcome == 'settled':
            assert by_id[jobs[case]]['cost_status'] == 'set' and by_id[jobs[case]]['cost_usd'] == cost
        else:
            # Never a zero stand-in: the run stays a run with no cost.
            assert by_id[jobs[case]]['cost_status'] == 'not_set'
    assert jobs['still_queued'] not in reviews and by_id[jobs['still_queued']]['cost_status'] == 'not_set'
    # The other tenant's run is not touched by this tenant's review.
    assert await ledger(b, other) == (before_other, {})

    snapshot = await ledger(b, tenant)
    assert await cost_review.review(b.tank, tenant) == {'settled': 0, 'unknowable': 0, 'waiting': 0}
    assert await ledger(b, tenant) == snapshot

    # The platform pass finds each tenant and reviews it on its own.
    total = await cost_review.review_once(b.tank)
    assert total == {'settled': 0, 'unknowable': 1, 'waiting': 0}
    _, reviews = await ledger(b, other)
    assert reviews[others]['tenant_id'] == other and reviews[others]['reason'] == 'no_cost_reported'
    assert await ledger(b, tenant) == snapshot


@pytest.mark.asyncio
async def test_a_stream_that_broke_off_is_recorded_as_never_knowable(boundary, monkeypatch):
    b = boundary
    from test_tank_ladder import selected_policy_protocol
    selected_policy_protocol(monkeypatch)

    async def broken(base_url, api_key, body, on_token):
        await on_token('A partial answer')
        raise b.tank.StreamFailure(body['model'], {'prompt_tokens': 12, 'completion_tokens': 3})
    monkeypatch.setattr(b.tank, 'stream_completion', broken)
    tenant = b.tenants[0]
    headers = b.native_headers('founder-fixture', tenant=tenant)
    thread = (await b.client.post('/v1/command/threads', json={}, headers=headers)).json()['thread_id']
    await b.client.post(f'/v1/command/threads/{thread}/turn', json={'text': 'What is the purpose of this task?'},
                        headers=headers)
    rows, _ = await ledger(b, tenant)
    # The turn's model ladder may try more than one model; each broke off with no cost.
    broke = {row['id'] for row in rows if row['error'] == 'incomplete stream'}
    assert broke and all(row['cost_status'] == 'not_set' for row in rows if row['id'] in broke)
    unpriced = {row['id'] for row in rows if row['cost_status'] == 'not_set'}
    assert unpriced == broke
    assert await cost_review.review(b.tank, tenant) == {'settled': 0, 'unknowable': len(broke), 'waiting': 0}
    rows, reviews = await ledger(b, tenant)
    assert set(reviews) == broke
    for review in reviews.values():
        assert review['reason'] == 'stream_ended_without_cost'
        assert review['cost_usd'] is None and review['source'] is None
    assert all(row['cost_status'] == 'not_set' for row in rows if row['id'] in broke)
    snapshot = await ledger(b, tenant)
    assert await cost_review.review(b.tank, tenant) == {'settled': 0, 'unknowable': 0, 'waiting': 0}
    assert await ledger(b, tenant) == snapshot


def test_decisions_never_invent_a_cost():
    now = datetime(2026, 11, 29, tzinfo=UTC)
    base = {'outcome': 'failed', 'model': 'luna', 'error': None, 'sent_at': None, 'tokens_in': 0, 'tokens_out': 0,
            'offpeak_job_id': None, 'ts': now - timedelta(hours=1)}
    assert cost_review.decide({**base, 'outcome': 'queued'}, now) is None
    assert cost_review.decide({**base, 'outcome': 'unverified', 'ts': now}, now) is None
    assert cost_review.decide({**base, 'outcome': 'unverified'}, now).reason == 'receipt_unfinished'
    job = {**base, 'offpeak_job_id': uuid4(), 'job_status': 'failed', 'job_error': 'policy_changed', 'job_sent_at': None,
           'batched': False}
    assert cost_review.decide(job, now).outcome == 'settled'
    # Anything that may have reached a provider is never settled at zero.
    for change in ({'batched': True}, {'job_sent_at': now}, {'sent_at': now}, {'tokens_in': 5},
                   {'job_error': 'dispatch_failed'}, {'job_status': 'uncertain'}):
        decision = cost_review.decide({**job, **change}, now)
        assert decision.outcome == 'unknowable' and decision.cost_usd is None, change
    assert cost_review.decide({**job, 'job_status': 'batch'}, now) is None
    for decision in (cost_review.decide({**base, 'error': 'incomplete stream'}, now),
                     cost_review.decide({**base, 'error': 'no answer: ReadTimeout: x'}, now)):
        assert decision.outcome == 'unknowable' and decision.cost_usd is None and decision.source is None


async def seed(owner, tenant, *, skala=False):
    run = uuid4()
    job = uuid4()
    await owner.execute("""INSERT INTO tank.offpeak_jobs(id,tenant_id,region,request,policy,status,error)
        VALUES($1,$2,'us-east','{}'::jsonb,'{"routing":{"model":"luna"}}'::jsonb,'failed','policy_changed')""", job, tenant)
    await owner.execute("""INSERT INTO tank.ledger(id,tenant_id,region,agent,task_type,rung,model,priority,outcome,
        cost_usd,cost_status,offpeak_job_id) VALUES($1,$2,'us-east','base','base.extract',1,'luna','offpeak','failed',0,'not_set',$1)""",
        job, tenant)
    await owner.execute("""INSERT INTO tank.ledger(id,tenant_id,region,agent,task_type,rung,model,outcome,error,cost_usd,cost_status)
        VALUES($1,$2,'us-east','base','command.turn',1,'luna','failed','incomplete stream',0,'not_set')""", run, tenant)
    if skala:
        receipt = {'ledger_id': str(job), 'source_ledger_ids': [str(job)], 'cost': None, 'cost_usd': None}
        await owner.execute("INSERT INTO tank.agent_receipts(ledger_id,tenant_id,room,receipt) VALUES($1,$2,'skala',$3::jsonb)",
                            job, tenant, json.dumps(receipt))
    return job, run


@pytest.mark.asyncio
async def test_review_follows_row_security_and_refreshes_the_run_summary(database, monkeypatch):
    monkeypatch.setenv('TANK_REGION', 'us-east')
    a, b = uuid4(), uuid4()
    job_a, run_a = await seed(database.owner, a, skala=True)
    job_b, run_b = await seed(database.owner, b)
    pool = TenantPool(database.raw, database.founder)
    tank = SimpleNamespace(pool=lambda: pool, box_region=lambda: 'us-east')
    # A tenant connection sees only its own runs, whatever the query asks for.
    assert await cost_review.review(tank, a) == {'settled': 1, 'unknowable': 1, 'waiting': 0}
    with tenant_scope(a):
        assert await pool.fetchval('SELECT count(*) FROM tank.cost_reviews') == 2
    with tenant_scope(b):
        assert await pool.fetchval('SELECT count(*) FROM tank.cost_reviews') == 0
        assert await pool.fetchval("SELECT count(*) FROM tank.ledger WHERE cost_status='not_set'") == 2
    assert await database.founder.fetchval('SELECT count(*) FROM tank.cost_reviews WHERE tenant_id=$1', b) == 0
    # "AI was used" becomes the real cost by itself: Skala's run summary now carries it.
    summary = json.loads(await database.founder.fetchval(
        "SELECT receipt FROM tank.agent_receipts WHERE tenant_id=$1 AND ledger_id=$2", a, job_a))
    assert summary['cost'] == 0 and summary['cost_usd'] == 0
    # The platform pass finds tenant ids only; each tenant is reviewed on its own connection.
    assert await cost_review.review_once(tank) == {'settled': 1, 'unknowable': 1, 'waiting': 0}
    reviewed = await database.founder.fetch('SELECT ledger_id,tenant_id FROM tank.cost_reviews ORDER BY tenant_id')
    assert {(r['ledger_id'], r['tenant_id']) for r in reviewed} == {(job_a, a), (run_a, a), (job_b, b), (run_b, b)}
    assert await cost_review.review_once(tank) == {'settled': 0, 'unknowable': 0, 'waiting': 0}
