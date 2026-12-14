"""OPLI session decisions as Tervor Code rows (tank/window_capture.py): opt-in per tenant.

Offline: one throwaway PostgreSQL database, fake identities, no GitHub, no model.
Run with PYTHONPATH=.:tank:agents/_chassis and POOL_SCHEMA_DATABASE_URL.
"""
import json
import uuid

import httpx
import pytest
import pytest_asyncio

from test_window_sessions import EDIT, TOKEN, ROOT

TRAINING_PAIRS = """CREATE TABLE tank.training_pairs (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL, agent text NOT NULL, task_type text NOT NULL,
 region text NOT NULL, input jsonb NOT NULL, output jsonb NOT NULL, approved_by text NOT NULL, source text NOT NULL,
 source_ref text NOT NULL, holdout boolean NOT NULL DEFAULT false, active boolean NOT NULL DEFAULT true,
 client_matter boolean NOT NULL DEFAULT false, public boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(),
 polarity text NOT NULL DEFAULT 'positive', teacher_model text, UNIQUE (tenant_id, region, source, source_ref))"""
CLEAN = {'kind': 'edit', 'files': [{'name': 'counter.py', 'hunks': [
    {'index': 0, 'label': 'counter.py:1', 'diff': '-count = 0\n+count = 1'},
    {'index': 1, 'label': 'counter.py:9', 'diff': '-return count\n+return count + 1'}]}]}


@pytest_asyncio.fixture
async def capture_db(monkeypatch):
    import base64
    import os
    import secrets
    from urllib.parse import urlsplit, urlunsplit
    import asyncpg
    import command
    from window_agents import SCHEMA
    from window_agent_reviews import SCHEMA as REVIEW_SCHEMA
    from window_sessions import SCHEMA as SESSION_SCHEMA
    from window_capture import SCHEMA as CAPTURE_SCHEMA

    url = os.environ.get('POOL_SCHEMA_DATABASE_URL')
    if not url:
        pytest.fail('POOL_SCHEMA_DATABASE_URL is required for PostgreSQL integration')
    database = 'window_capture_' + uuid.uuid4().hex
    admin = await asyncpg.connect(url)
    await admin.execute(f'CREATE DATABASE "{database}"')
    pool = await asyncpg.create_pool(urlunsplit(urlsplit(url)._replace(path='/' + database)), min_size=1, max_size=4)
    try:
        async with pool.acquire() as conn:
            await conn.execute('CREATE SCHEMA tank; CREATE TABLE tank.command_threads(thread_id uuid PRIMARY KEY,tenant_id uuid,user_id text,title text,state jsonb)')
            issuer = next(line for line in (ROOT / 'tank/schema.sql').read_text().splitlines()
                          if line.startswith('ALTER TABLE tank.command_threads ADD COLUMN IF NOT EXISTS trigger_signin_issuer '))
            await conn.execute(issuer)
            await conn.execute("CREATE TABLE tank.vault_items(tenant_id uuid,vault text,kind text,name text,metadata jsonb,sealed text, PRIMARY KEY(tenant_id,vault,kind,name))")
            await conn.execute(TRAINING_PAIRS)
            # The licence column comes from Tank's own schema, exactly as written there.
            await conn.execute(next(line for line in (ROOT / 'tank/schema.sql').read_text().splitlines()
                                    if line.startswith('ALTER TABLE tank.training_pairs ADD COLUMN IF NOT EXISTS licence ')))
            for sql in (SCHEMA, REVIEW_SCHEMA, SESSION_SCHEMA, CAPTURE_SCHEMA, CAPTURE_SCHEMA):
                await conn.execute(sql)
        monkeypatch.setattr(command, 'db', lambda: pool)
        monkeypatch.setenv('TANK_VAULT_KEY', base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
        monkeypatch.setenv('TANK_REGION', 'us-east')
        yield pool
    finally:
        await pool.close()
        await admin.execute(f'DROP DATABASE "{database}"')
        await admin.close()


def app(actor):
    import command
    import window_agents as agents
    import window_capture as capture
    import window_sessions as sessions
    from fastapi import FastAPI
    application = FastAPI()
    for router in (agents.router, sessions.router, capture.router):
        application.include_router(router)
    application.dependency_overrides[agents.actor_identity] = lambda: actor[0]
    application.dependency_overrides[command.worker] = lambda: None
    return application


async def session_with_ask(client, pool, owner, body, *, model='tervor-code-1'):
    job_id = str(uuid.uuid4())
    await client.post('/v1/window-agents/vault/github', json={'name': 'github', 'value': TOKEN})
    assert (await client.post('/v1/window-agents/sessions', json={'repo': 'alice/project', 'credential_name': 'github',
            'prompt': 'Count from one', 'request_id': job_id})).status_code == 202
    claimed = (await client.post('/v1/window-agents/worker/next', json={'kind': 'session'})).json()
    async with pool.acquire() as conn:
        # The session's receipts name the model that proposed the edit.
        receipts = [{'model': model}] if model else []
        await conn.execute("UPDATE tank.command_threads SET state=jsonb_set(state,'{receipts}',$2::jsonb) WHERE thread_id=$1",
                           uuid.UUID(claimed['thread_id']), json.dumps(receipts))
    asked = await client.post(f"/v1/window-agents/worker/{owner.tenant_id}/{job_id}/ask", json={'lease': claimed['lease'], **body})
    assert asked.status_code == 201, asked.text
    return job_id, asked.json()['ask_id'], claimed['lease']


async def rows(pool, tenant):
    async with pool.acquire() as conn:
        return [dict(r) for r in await conn.fetch('SELECT * FROM tank.training_pairs WHERE tenant_id=$1 ORDER BY created_at,source', tenant)]


async def counters(client):
    body = (await client.get('/v1/window-agents/training-capture')).json()
    return body['captured'], body['dropped_secrets']


@pytest.mark.asyncio
async def test_capture_is_off_by_default_and_writes_nothing(capture_db):
    import command
    owner = command.Actor(uuid.uuid4(), 'alice', False, tenant_admin=True)
    actor = [owner]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(actor)), base_url='http://test') as client:
        assert (await client.get('/v1/window-agents/training-capture')).json() == {'enabled': False, 'licence': '', 'captured': 0, 'dropped_secrets': 0}
        job, ask, _ = await session_with_ask(client, capture_db, owner, CLEAN)
        assert (await client.post(f'/v1/window-agents/jobs/{job}/asks/{ask}', json={'accept': [0, 1]})).status_code == 200
        # Switched on and then off again: still nothing.
        assert (await client.put('/v1/window-agents/training-capture', json={'enabled': True, 'licence': 'Client-owned'})).status_code == 200
        assert (await client.put('/v1/window-agents/training-capture', json={'enabled': False})).status_code == 200
        job, ask, _ = await session_with_ask(client, capture_db, owner, CLEAN)
        assert (await client.post(f'/v1/window-agents/jobs/{job}/asks/{ask}', json={'accept': [0]})).status_code == 200
        assert await rows(capture_db, owner.tenant_id) == []
        assert await counters(client) == (0, 0)


@pytest.mark.asyncio
async def test_only_a_tenant_admin_switches_capture_and_names_the_licence(capture_db):
    import command
    tenant = uuid.uuid4()
    actor = [command.Actor(tenant, 'bob', False)]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(actor)), base_url='http://test') as client:
        assert (await client.put('/v1/window-agents/training-capture', json={'enabled': True, 'licence': 'x'})).status_code == 403
        assert (await client.get('/v1/window-agents/training-capture')).status_code == 403
        actor[0] = command.Actor(tenant, 'alice', False, tenant_admin=True)
        assert (await client.put('/v1/window-agents/training-capture', json={'enabled': True, 'licence': '  '})).status_code == 422
        assert (await client.put('/v1/window-agents/training-capture', json={'enabled': True, 'licence': 'Client-owned'})).json() == {'enabled': True, 'licence': 'Client-owned'}
        actor[0] = command.Actor(uuid.uuid4(), 'carol', False, tenant_admin=True)
        assert (await client.get('/v1/window-agents/training-capture')).json()['enabled'] is False  # another tenant


@pytest.mark.asyncio
async def test_accepted_rejected_and_corrected_diffs_become_tagged_rows_for_that_tenant_only(capture_db):
    import command
    owner = command.Actor(uuid.uuid4(), 'alice', False, tenant_admin=True)
    other = command.Actor(uuid.uuid4(), 'alice', False, tenant_admin=True)
    actor = [owner]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(actor)), base_url='http://test') as client:
        await client.put('/v1/window-agents/training-capture', json={'enabled': True, 'licence': 'Client-owned; shared for Tervor Code'})
        decided = {}
        for accept, model in (([0, 1], 'tervor-code-1'), ([1], 'tervor-code-1'), ([], None)):
            job, ask, _ = await session_with_ask(client, capture_db, owner, CLEAN, model=model)
            assert (await client.post(f'/v1/window-agents/jobs/{job}/asks/{ask}', json={'accept': accept})).status_code == 200
            decided[ask] = accept
        found = {r['source_ref']: r for r in await rows(capture_db, owner.tenant_id)}
        assert set(found) == set(decided)
        for ask, accept in decided.items():
            row = found[ask]
            source = {2: 'opli.session.accepted_diff', 1: 'opli.session.correction', 0: 'opli.session.rejected_diff'}[len(accept)]
            assert (row['agent'], row['task_type'], row['region'], row['source']) == ('opli', 'opli.session_edit', 'us-east', source)
            assert row['licence'] == 'Client-owned; shared for Tervor Code' and row['client_matter'] is True and row['holdout'] is False
            assert row['approved_by'] == 'alice'
            assert (row['polarity'], row['active']) == (('negative', False) if not accept else ('positive', True))
            assert row['teacher_model'] == ('unknown' if not accept else 'tervor-code-1')  # unknown fails closed in Tervor
            value, output = json.loads(row['input']), json.loads(row['output'])
            assert value == {'instruction': 'Count from one', 'repository': 'alice/project', 'proposed': CLEAN['files']}
            assert [h['index'] for f in output['accepted'] for h in f['hunks']] == accept
        assert await counters(client) == (3, 0)
        # Another tenant, capture off, decides the same kind of edit: nothing for it, nothing more here.
        actor[0] = other
        job, ask, _ = await session_with_ask(client, capture_db, other, CLEAN)
        assert (await client.post(f'/v1/window-agents/jobs/{job}/asks/{ask}', json={'accept': [0, 1]})).status_code == 200
        assert await rows(capture_db, other.tenant_id) == []
        assert len(await rows(capture_db, owner.tenant_id)) == 3


@pytest.mark.asyncio
async def test_a_secret_in_a_candidate_drops_the_row_and_is_counted(capture_db):
    import command
    import window_capture
    owner = command.Actor(uuid.uuid4(), 'alice', False, tenant_admin=True)
    actor = [owner]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(actor)), base_url='http://test') as client:
        await client.put('/v1/window-agents/training-capture', json={'enabled': True, 'licence': 'Client-owned'})
        job, ask, _ = await session_with_ask(client, capture_db, owner, EDIT)  # its second hunk holds an api_key line
        assert (await client.post(f'/v1/window-agents/jobs/{job}/asks/{ask}', json={'accept': [0, 1]})).status_code == 200
        assert await rows(capture_db, owner.tenant_id) == []
        assert await counters(client) == (0, 1)
    # The engine itself (skill scan.secrets) catches what the mask does not name.
    key = 'AKIA' + 'Q' * 16
    assert window_capture.has_secret(['+aws = "' + key + '"']) is True
    assert window_capture.has_secret(['+count = 1', 'counter.py']) is False


@pytest.mark.asyncio
async def test_tervorys_own_work_is_captured_without_an_opt_in(capture_db, monkeypatch):
    """Founder, 14 Dec 2026: our own build is the training data. The platform tenant, the tenants
    named in OPLI_CAPTURE_OWN_TENANTS and the founder's sessions are captured as Tervory-owned
    rows (not client matters); OPLI_CAPTURE_OWN=off stops it; client tenants stay opt-in."""
    import command
    import trigger_signin_config
    own = command.Actor(uuid.uuid4(), 'tervory', False, tenant_admin=True)
    founder = command.Actor(uuid.uuid4(), 'founder-user', False)
    client_tenant = command.Actor(uuid.uuid4(), 'alice', False, tenant_admin=True)
    monkeypatch.setenv('OPLI_CAPTURE_OWN_TENANTS', f' {own.tenant_id} ,')
    monkeypatch.setattr(trigger_signin_config, 'founders', lambda: {'founder-user'})
    actor = [own]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(actor)), base_url='http://test') as client:
        for who in (own, founder, client_tenant):
            actor[0] = who
            job, ask, _ = await session_with_ask(client, capture_db, who, CLEAN)
            assert (await client.post(f'/v1/window-agents/jobs/{job}/asks/{ask}', json={'accept': [0, 1]})).status_code == 200
        for who in (own, founder):
            found = await rows(capture_db, who.tenant_id)
            assert len(found) == 1
            assert (found[0]['licence'], found[0]['client_matter'], found[0]['public']) == ('Tervory-owned source', False, False)
        assert await rows(capture_db, client_tenant.tenant_id) == []
        monkeypatch.setenv('OPLI_CAPTURE_OWN', 'off')
        actor[0] = own
        job, ask, _ = await session_with_ask(client, capture_db, own, CLEAN)
        assert (await client.post(f'/v1/window-agents/jobs/{job}/asks/{ask}', json={'accept': [0]})).status_code == 200
        assert len(await rows(capture_db, own.tenant_id)) == 1
