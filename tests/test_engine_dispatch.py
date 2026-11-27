"""Cross-worker admission and daily settlement against disposable Postgres."""
import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

import model_admission
import paid_steps
from test_tank_ladder import ladder as ladder_fixture, request
from test_tank_tenant_boundaries import boundary as boundary_fixture

boundary = boundary_fixture
ladder = ladder_fixture


@pytest.mark.asyncio
async def test_concurrent_workers_and_free_calls(boundary, monkeypatch):
    a, b = boundary.tenants
    monkeypatch.setenv('TANK_PAID_MAX_CONCURRENT', '1')
    async with model_admission.slot(a):
        with pytest.raises(model_admission.Busy) as error:
            async with model_admission.slot(a):
                pytest.fail('a second worker entered')
        assert error.value.status_code == 429 and error.value._paid_unspent
        async with model_admission.slot(b), model_admission.slot(a, paid=False):
            assert await boundary.pool.fetchval('SELECT count(*) FROM tank.model_dispatch_leases') == 2
    assert await boundary.pool.fetchval('SELECT count(*) FROM tank.model_dispatch_leases') == 0
    monkeypatch.delenv('TANK_PAID_MAX_CONCURRENT')
    async with model_admission.slot(a), model_admission.slot(a):
        assert await boundary.pool.fetchval('SELECT count(*) FROM tank.model_dispatch_leases') == 0


@pytest.mark.asyncio
async def test_two_task_types_compete_for_one_daily_budget(boundary, monkeypatch):
    monkeypatch.setenv('ENGINE_SHADOW_COVERAGE_ENABLED', 'true')
    results = await asyncio.gather(paid_steps.reserve_shadow('fixture.a', .7, 1),
                                   paid_steps.reserve_shadow('fixture.b', .7, 1), return_exceptions=True)
    reservation, = [r for r in results if isinstance(r, paid_steps.ShadowReservation)]
    refused, = [r for r in results if isinstance(r, HTTPException)]
    assert refused._paid_unspent
    await paid_steps.settle_shadow(reservation, None)
    with pytest.raises(HTTPException, match='exhausted'):
        await paid_steps.reserve_shadow('fixture.c', .300001, 1)
    # Move the fixture reservation back one day; today's row must be untouched.
    from dataclasses import replace
    prior = reservation.day - timedelta(days=1)
    await boundary.pool.execute('INSERT INTO tank.shadow_spend VALUES ($1,$2,$3)', reservation.task, prior, reservation.amount)
    await paid_steps.settle_shadow(replace(reservation, day=prior), .1)
    rows = await boundary.pool.fetch('SELECT spent_usd FROM tank.shadow_spend WHERE task_type=$1 ORDER BY day', reservation.task)
    assert [r['spent_usd'] for r in rows] == [Decimal('.1'), Decimal('.7')]
    await paid_steps.settle_shadow(reservation, .1)
    await paid_steps.reserve_shadow('fixture.c', .9, 1)

@pytest.mark.asyncio
async def test_replay_budget_and_busy_foreground_stop_at_gateway(ladder, monkeypatch):
    b = ladder
    tenant = b.tenants[0]
    model = 'haiku'  # priced by the fixture gateway
    policy = await b.tank.load_policy('base.normalize', tenant)
    policy.update(model=model, rung=1, cache_scope='none', shadow_rate=0, fallbacks=[])
    monkeypatch.setenv('ENGINE_SHADOW_COVERAGE_ENABLED', 'true')
    monkeypatch.setenv('TANK_SHADOW_BUDGET_USD', '0')
    req = request(b, tenant, task='base.normalize#engine-shadow', text='replay')
    with pytest.raises(HTTPException, match='budget is exhausted'):
        await b.tank.run_route(req, _paid_policy=policy)
    assert not b.sent
    monkeypatch.setenv('TANK_PAID_MAX_CONCURRENT', '1')
    foreground = request(b, tenant, text='ordinary client request')
    async with model_admission.slot(tenant):
        with pytest.raises(model_admission.Busy):
            await b.tank.run_route(foreground, _paid_policy=policy)
    assert not b.sent
    answer = await b.tank.run_route(foreground, _paid_policy=policy)
    assert len(b.sent) == 1 and answer.cost_usd > 0



@pytest.mark.asyncio
async def test_shadow_quote_reserves_cache_writes_and_holds_unbounded_prices(monkeypatch):
    import main
    import routing_data
    async def price(model):
        return {'input': 1., 'output': 2., 'cache_write': 4.}
    charges = [{'extra': False}]
    async def catalog(rt):
        return {'charges': {'fixture': charges}}
    monkeypatch.setattr(main, '_batch_price', price)
    monkeypatch.setattr(routing_data, 'catalog', catalog)
    monkeypatch.setenv('ENGINE_SHADOW_COVERAGE_ENABLED', 'true')
    assert await main._shadow_ceiling('fixture', [], 3) == (1024 + 2) * 4 + 6
    for deployments in ([{'extra': True}], [{'extra': False}, {'extra': False}], []):
        charges[:] = deployments
        with pytest.raises(paid_steps.ShadowHold) as held:
            await main._shadow_ceiling('fixture', [], 3)
        assert held.value._paid_unspent
    monkeypatch.setenv('TANK_SHADOW_BUDGET_USD', 'invalid')
    assert main._shadow_budget() == 0
