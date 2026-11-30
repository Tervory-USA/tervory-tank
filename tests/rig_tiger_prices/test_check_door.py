"""Rig's Tiger price check through Tank's front door, booked to the tenant.

Offline safety net only: Rig's panel, Tiger's room and Tank's ledger are in-memory
fakes. Test identities only; no deployment credentials or client data.
"""
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tank'))

import access

A = UUID('11111111-1111-4111-8111-111111111111')
B = UUID('22222222-2222-4222-8222-222222222222')
URL = 'https://shop.example/item'
RIG_KEY = 'offline-rig-room'
ANSWER = {'status': 'available', 'url': URL, 'price': '12.50', 'currency': 'USD',
          'checked_at': '2026-11-29T12:00:00+00:00', 'method': 'json_ld', 'gtin': '00012345678905'}


class Ledger:
    def __init__(self):
        self.rows = []

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield

    async def execute(self, sql, *args):
        assert 'pg_advisory_xact_lock' in sql

    async def fetchval(self, sql, *args):
        if sql.startswith('SELECT id FROM tank.ledger'):
            tenant, task = args
            return next((row['id'] for row in self.rows if row['tenant_id'] == tenant and row['agent'] == 'tiger'
                         and row['task_type'] == 'tiger.check' and row['task_id'] == task), None)
        assert sql.startswith('INSERT INTO tank.ledger')
        tenant, region, task_type, task_id, agent, outcome = args
        row = {'id': uuid4(), 'tenant_id': tenant, 'region': region, 'task_type': task_type,
               'task_id': task_id, 'agent': agent, 'outcome': outcome}
        self.rows.append(row)
        return row['id']


class Tiger:
    """Tiger's existing room routes: GET /watchlist and the idempotent POST /batch/check."""

    def __init__(self):
        self.calls, self.jobs = [], {}
        self.watches = {A: [URL], B: []}
        self.finish_after, self.result, self.foreign = 1, {'status': 'observed', 'answer': ANSWER}, False
        self.unwatched_since = False

    async def __call__(self, method, path, params, body):
        self.calls.append((method, path, params, body))
        if (method, path) == ('GET', '/watchlist'):
            tenant = UUID(dict(params)['tenant_id'])
            rows = [{'id': str(uuid4()), 'tenant_id': str(tenant), 'url': url, 'enabled': True}
                    for url in self.watches[tenant]]
            return SimpleNamespace(status_code=200, json=lambda: {'watches': rows})
        assert (method, path) == ('POST', '/batch/check')
        assert body['on_demand'] is True
        tenant = UUID(body['tenant_id'])
        if self.unwatched_since:
            return SimpleNamespace(status_code=201, json=lambda: {'id': None, 'tenant_id': str(tenant), 'status': 'done',
                'result': {'status': 'skipped', 'answer': {'status': 'unknown', 'reason': 'not_watched', 'url': body['url']}}})
        ident = uuid5(UUID(body['batch_id']), json.dumps([str(tenant), body['record_id'], body['url']]))
        polls = self.jobs[ident] = self.jobs.get(ident, -1) + 1
        done = self.finish_after is not None and polls >= self.finish_after
        job = {'id': str(ident), 'tenant_id': str(B if self.foreign else tenant),
               'status': 'done' if done else 'queued', 'result': self.result if done else None}
        return SimpleNamespace(status_code=201, json=lambda: job)


@pytest_asyncio.fixture
async def door(monkeypatch):
    ledger, tiger, panels = Ledger(), Tiger(), {A: True, B: True}
    asked = []

    async def rig_request(actor, operation, data=None):
        asked.append((actor.tenant_id, operation))
        assert operation == 'panel'
        if panels[actor.tenant_id] is None:
            raise HTTPException(503, 'Rig is unavailable')
        return {'settings': {'locate_enabled': panels[actor.tenant_id]}}

    async def sleep(_):
        return None

    monkeypatch.setitem(sys.modules, 'main', SimpleNamespace(pool=lambda: ledger, box_region=lambda: 'us-east'))
    monkeypatch.setenv('TANK_KEY_RIG', RIG_KEY)
    monkeypatch.setenv('TANK_KEY_TIGER', 'offline-tiger')
    monkeypatch.setenv('TANK_KEY_BASE', 'offline-base')
    monkeypatch.setattr(access, 'rig_request', rig_request)
    monkeypatch.setattr(access, 'tiger_room', tiger)
    monkeypatch.setattr(access.asyncio, 'sleep', sleep)
    app = FastAPI()
    app.include_router(access.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://tank') as client:
        yield SimpleNamespace(client=client, ledger=ledger, tiger=tiger, panels=panels, asked=asked)


def ask(door, tenant=A, url=URL, request_id=None, key=RIG_KEY, header=None):
    return door.client.post('/v1/access/rig/tiger/check',
        json={'tenant_id': str(tenant), 'request_id': str(request_id or uuid4()), 'url': url},
        headers={'x-tank-key': key, 'x-tervory-tenant': str(header or tenant)})


@pytest.mark.asyncio
async def test_allowed_tenant_gets_one_tiger_job_and_its_own_ledger_row(door):
    response = await ask(door)
    assert response.status_code == 200
    data = response.json()
    assert {key: data[key] for key in ANSWER} == ANSWER
    assert data['tenant_id'] == str(A)
    jobs = [call for call in door.tiger.calls if call[1] == '/batch/check']
    assert {call[3]['record_id'] for call in jobs} == {'rig.locate'}
    assert len(door.tiger.jobs) == 1 and data['job_id'] == str(next(iter(door.tiger.jobs)))
    assert door.ledger.rows == [{'id': UUID(data['ledger_id']), 'tenant_id': A, 'region': 'us-east',
                                 'task_type': 'tiger.check', 'task_id': UUID(data['job_id']),
                                 'agent': 'tiger', 'outcome': 'delivered'}]
    assert door.asked == [(A, 'panel')]


@pytest.mark.asyncio
async def test_same_request_is_one_job_and_one_row(door):
    request_id = uuid4()
    first = (await ask(door, request_id=request_id)).json()
    second = (await ask(door, request_id=request_id)).json()
    assert first['job_id'] == second['job_id'] and first['ledger_id'] == second['ledger_id']
    assert len(door.ledger.rows) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('switch', [False, None])
async def test_tenant_without_outside_search_is_refused_before_any_work(door, switch):
    door.panels[A] = switch
    response = await ask(door)
    assert response.status_code == 403
    assert door.tiger.calls == [] and door.ledger.rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['', 'wrong', 'offline-tiger', 'offline-base'])
async def test_wrong_or_other_rooms_key_is_refused(door, key):
    response = await ask(door, key=key)
    assert response.status_code == 401
    assert door.asked == [] and door.tiger.calls == [] and door.ledger.rows == []


@pytest.mark.asyncio
async def test_room_must_name_the_same_tenant_it_asks_for(door):
    response = await ask(door, tenant=A, header=B)
    assert response.status_code == 403
    assert door.asked == [] and door.tiger.calls == [] and door.ledger.rows == []


@pytest.mark.asyncio
async def test_one_tenant_cannot_create_or_read_anothers_check(door):
    request_id = uuid4()
    own = (await ask(door, tenant=A, request_id=request_id)).json()
    # B names A's watched page and A's request: B has no watch, so no job and no row.
    other = (await ask(door, tenant=B, request_id=request_id)).json()
    assert other == {'status': 'unknown', 'reason': 'not_watched', 'url': URL}
    assert [row['tenant_id'] for row in door.ledger.rows] == [A]
    assert all(call[3]['tenant_id'] == str(A) for call in door.tiger.calls if call[3])
    assert own['tenant_id'] == str(A)
    # A Tiger answer naming another tenant is never passed on or booked.
    door.tiger.foreign = True
    response = await ask(door, tenant=A)
    assert response.status_code == 503 and 'price' not in response.text
    assert len(door.ledger.rows) == 1


@pytest.mark.asyncio
async def test_unwatched_page_starts_no_job(door):
    response = await ask(door, url='https://shop.example/other')
    assert response.json() == {'status': 'unknown', 'reason': 'not_watched', 'url': 'https://shop.example/other'}
    assert [call[1] for call in door.tiger.calls] == ['/watchlist'] and door.ledger.rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize('result', [
    {'status': 'observed'},
    {'status': 'observed', 'answer': {'status': 'in stock'}},
    {'status': 'observed', 'answer': {**ANSWER, 'price': None}},
    {'status': 'observed', 'answer': {**ANSWER, 'currency': 'usd'}},
    {'status': 'observed', 'answer': {**ANSWER, 'url': 'https://elsewhere.example/item'}},
])
async def test_anything_not_explicit_is_unknown_never_a_guessed_price(door, result):
    door.tiger.result = result
    data = (await ask(door)).json()
    assert data['status'] == 'unknown' and 'price' not in data
    assert len(door.ledger.rows) == 1  # The check ran and is booked either way.


@pytest.mark.asyncio
async def test_unavailable_reading_carries_no_price(door):
    door.tiger.result = {'status': 'observed', 'answer': {'status': 'unavailable', 'url': URL, 'price': '9.00', 'currency': 'USD'}}
    data = (await ask(door)).json()
    assert data['status'] == 'unavailable' and 'price' not in data and 'currency' not in data


@pytest.mark.asyncio
async def test_slow_check_is_unknown_and_still_booked(door, monkeypatch):
    door.tiger.finish_after = None
    monkeypatch.setattr(access, 'RIG_TIGER_CHECK_BUDGET_S', 0)
    data = (await ask(door)).json()
    assert data['status'] == 'unknown' and data['reason'] == 'timeout'
    assert len(door.ledger.rows) == 1 and door.ledger.rows[0]['task_id'] == UUID(data['job_id'])


@pytest.mark.asyncio
async def test_page_address_must_be_public_https(door):
    response = await ask(door, url='http://127.0.0.1/item')
    assert response.status_code == 422
    assert door.asked == [] and door.tiger.calls == []


@pytest.mark.asyncio
async def test_page_unwatched_by_the_time_tiger_answers_is_not_booked(door):
    # Tiger enforces on_demand itself: no watch, no job. Tank then books nothing.
    door.tiger.unwatched_since = True
    data = (await ask(door)).json()
    assert data == {'status': 'unknown', 'reason': 'not_watched', 'url': URL}
    assert door.ledger.rows == [] and door.tiger.jobs == {}
