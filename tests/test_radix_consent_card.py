"""The active-check permission card carries Radix's own wording, word for word."""
import json
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

import radix_passive_routes
from test_command import TENANT, runtime as runtime, command_pool as command_pool, api as api

DOMAIN = 'placeholder.example'
WORDING = {'version': '2026-12-07', 'title': f'Allow active checks on {DOMAIN}',
           'text': f'I confirm that I own {DOMAIN}.\nRadix checks only {DOMAIN}.',
           'confirm': 'Allow active checks', 'cancel': 'Cancel'}


@pytest.mark.asyncio
async def test_consent_card_shows_and_records_radix_wording(api, runtime, monkeypatch):
    client, pool = api
    runtime.app = FastAPI()
    runtime.pool = lambda: pool
    runtime.app.include_router(radix_passive_routes.build_router(runtime))
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO tank.tenant_squad(tenant_id,agent,enabled_by) VALUES($1,'radix','placeholder-founder')", TENANT)
    calls = []

    async def room(request):
        calls.append(request)
        if request.method == 'GET':
            assert request.url.path == '/passive/consent-wording'
            assert request.url.params['domain'] == DOMAIN and request.url.params['tenant_id'] == str(TENANT)
            return httpx.Response(200, json=WORDING)
        assert request.headers['x-tervory-user'] == 'placeholder-admin'
        return httpx.Response(200, json={'domain': DOMAIN, 'id': '33333333-3333-4333-8333-333333333333'})

    monkeypatch.setenv('TANK_KEY_RADIX', 'placeholder-room-key')
    headers = {'x-tervory-user': 'placeholder-admin', 'x-tervory-role': 'org:admin'}
    async with httpx.AsyncClient(transport=httpx.MockTransport(room)) as http:
        runtime._http = http
        thread = (await client.post('/v1/command/threads', json={}, headers=headers)).json()['thread_id']
        # Whatever the planner wrote, the card holds Radix's current wording.
        response = await client.post(f'/v1/command/threads/{thread}/actions', headers=headers,
                                     json={'tool': 'radix.active.consent',
                                           'arguments': {'domain': DOMAIN, 'consent_text': 'placeholder planner text'}})
        assert response.status_code == 200, response.text
        card = response.json()
        assert card['summary'] == WORDING['title']
        assert card['arguments'] == {'domain': DOMAIN, 'consent_text': WORDING['text']}
        assert [call.method for call in calls] == ['GET']
        result = (await client.post('/v1/command/cards/' + card['card_id'], json={'action': 'confirm'}, headers=headers)).json()
        assert result['status'] == 'confirmed', result
        assert json.loads(calls[-1].content) == {'tenant_id': str(TENANT), 'domain': DOMAIN, 'consent_text': WORDING['text']}
        async with pool.acquire() as conn:
            row = await conn.fetchrow('SELECT cost_usd FROM tank.ledger WHERE tenant_id=$1 AND id=$2',
                                      TENANT, UUID(result['result']['ledger_id']))
        assert row['cost_usd'] == 0


@pytest.mark.asyncio
async def test_no_card_when_radix_cannot_show_wording(api, runtime, monkeypatch):
    client, pool = api
    runtime.app = FastAPI()
    runtime.pool = lambda: pool
    runtime.app.include_router(radix_passive_routes.build_router(runtime))
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO tank.tenant_squad(tenant_id,agent,enabled_by) VALUES($1,'radix','placeholder-founder')", TENANT)

    async def room(request):
        return httpx.Response(500, json={'detail': 'placeholder'})

    monkeypatch.setenv('TANK_KEY_RADIX', 'placeholder-room-key')
    headers = {'x-tervory-user': 'placeholder-admin', 'x-tervory-role': 'org:admin'}
    async with httpx.AsyncClient(transport=httpx.MockTransport(room)) as http:
        runtime._http = http
        thread = (await client.post('/v1/command/threads', json={}, headers=headers)).json()['thread_id']
        response = await client.post(f'/v1/command/threads/{thread}/actions', headers=headers,
                                     json={'tool': 'radix.active.consent',
                                           'arguments': {'domain': DOMAIN, 'consent_text': 'placeholder planner text'}})
        assert response.status_code == 503
        assert (await client.get(f'/v1/command/threads/{thread}', headers=headers)).json()['cards'] == []
