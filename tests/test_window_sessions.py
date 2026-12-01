"""OPLI cloud sessions: owner-steered window jobs (tank/window_sessions.py).

Offline: one throwaway PostgreSQL database, fake identities, no GitHub, no model.
Run with PYTHONPATH=.:tank:agents/_chassis and POOL_SCHEMA_DATABASE_URL.
"""
import subprocess
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'github_pat_' + 'test' * 8
EDIT = {'kind': 'edit', 'files': [{'name': 'file.txt', 'hunks': [
    {'index': 0, 'label': 'file.txt:1', 'diff': '-one\n+ONE'},
    {'index': 1, 'label': 'file.txt:5', 'diff': '-five\n+api_key = "' + 'x' * 24 + '"'}]}]}


@pytest_asyncio.fixture
async def agent_db(monkeypatch):
    """A throwaway database with the window-agent and session tables (as tests/test_window_agents.py)."""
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
    database = 'window_sessions_' + uuid.uuid4().hex
    admin = await asyncpg.connect(url)
    await admin.execute(f'CREATE DATABASE "{database}"')
    pool = await asyncpg.create_pool(urlunsplit(urlsplit(url)._replace(path='/' + database)), min_size=1, max_size=4)
    try:
        async with pool.acquire() as conn:
            await conn.execute('CREATE SCHEMA tank; CREATE TABLE tank.command_threads(thread_id uuid PRIMARY KEY,tenant_id uuid,user_id text,title text,state jsonb)')
            issuer_migration = next(line for line in (ROOT / 'tank/schema.sql').read_text().splitlines()
                                    if line.startswith('ALTER TABLE tank.command_threads ADD COLUMN IF NOT EXISTS trigger_signin_issuer '))
            await conn.execute(issuer_migration)
            await conn.execute("CREATE TABLE tank.vault_items(tenant_id uuid,vault text,kind text,name text,metadata jsonb,sealed text, PRIMARY KEY(tenant_id,vault,kind,name))")
            await conn.execute(SCHEMA)
            await conn.execute(REVIEW_SCHEMA)
            await conn.execute(SESSION_SCHEMA)
            await conn.execute(SESSION_SCHEMA)  # Every Tank restart is safe.
            await conn.execute(CAPTURE_SCHEMA)  # capture stays off: no training_pairs table is needed
        monkeypatch.setattr(command, 'db', lambda: pool)
        monkeypatch.setenv('TANK_VAULT_KEY', base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
        yield pool
    finally:
        await pool.close()
        await admin.execute(f'DROP DATABASE "{database}"')
        await admin.close()


def app(actor):
    import command
    import window_agents as agents
    import window_sessions as sessions
    from fastapi import FastAPI
    application = FastAPI()
    application.include_router(agents.router)
    application.include_router(sessions.router)
    application.dependency_overrides[agents.actor_identity] = lambda: actor[0]
    application.dependency_overrides[command.worker] = lambda: None
    return application


async def start(client, prompt='Fix the counter'):
    job_id = str(uuid.uuid4())
    assert (await client.post('/v1/window-agents/vault/github', json={'name': 'github', 'value': TOKEN})).status_code == 200
    body = {'repo': 'alice/project', 'credential_name': 'github', 'prompt': prompt, 'request_id': job_id}
    response = await client.post('/v1/window-agents/sessions', json=body)
    assert response.status_code == 202, response.text
    return job_id


@pytest.mark.asyncio
async def test_session_asks_answers_and_inputs_for_the_owner_only(agent_db):
    import command
    owner = command.Actor(uuid.uuid4(), 'alice', False)
    actor = [owner]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(actor)), base_url='http://test') as client:
        job_id = await start(client)
        # Tasks never claim a session, and a session claim carries its kind.
        assert (await client.post('/v1/window-agents/worker/next', json={'kind': 'task'})).json() is None
        claimed = (await client.post('/v1/window-agents/worker/next', json={'kind': 'session'})).json()
        assert claimed['job_id'] == job_id and claimed['kind'] == 'session'
        worker = f"/v1/window-agents/worker/{owner.tenant_id}/{job_id}"
        lease = claimed['lease']

        # Wrong lease: nothing is asked or read.
        assert (await client.post(worker + '/ask', json={'lease': 'x' * 40, **EDIT})).status_code == 404
        assert (await client.post(worker + '/input', json={'lease': 'x' * 40})).status_code == 404

        asked = await client.post(worker + '/ask', json={'lease': lease, **EDIT})
        assert asked.status_code == 201, asked.text
        ask_id = asked.json()['ask_id']
        assert (await client.post(worker + '/ask', json={'lease': lease, **EDIT})).status_code == 409  # one question at a time
        assert (await client.post(worker + '/answer', json={'lease': lease, 'ask_id': ask_id})).json() == {'pending': True}

        pending = (await client.get(f'/v1/window-agents/jobs/{job_id}/asks')).json()
        assert [a['ask_id'] for a in pending] == [ask_id]
        hunks = pending[0]['files'][0]['hunks']
        assert hunks[0]['diff'] == '-one\n+ONE'
        assert 'x' * 24 not in hunks[1]['diff'] and '[redacted]' in hunks[1]['diff']  # masked like code history

        # Another user in the same tenant, and another tenant, see and decide nothing.
        for other in (command.Actor(owner.tenant_id, 'bob', False), command.Actor(uuid.uuid4(), 'alice', False)):
            actor[0] = other
            assert (await client.get(f'/v1/window-agents/jobs/{job_id}/asks')).status_code == 404
            assert (await client.post(f'/v1/window-agents/jobs/{job_id}/asks/{ask_id}', json={'accept': [0]})).status_code == 404
            assert (await client.post(f'/v1/window-agents/jobs/{job_id}/messages', json={'text': 'hi', 'request_id': str(uuid.uuid4())})).status_code == 404
            assert (await client.get('/v1/window-agents/jobs')).json() == []
        actor[0] = owner

        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/asks/{ask_id}', json={'accept': [7]})).status_code == 422
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/asks/{ask_id}', json={'approve': True})).status_code == 422
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/asks/{ask_id}', json={'accept': [1, 1]})).status_code == 422
        decided = await client.post(f'/v1/window-agents/jobs/{job_id}/asks/{ask_id}', json={'accept': [1]})
        assert decided.json() == {'ask_id': ask_id, 'accept': [1]}
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/asks/{ask_id}', json={'accept': []})).status_code == 409
        assert (await client.post(worker + '/answer', json={'lease': lease, 'ask_id': ask_id})).json() == {'pending': False, 'accept': [1]}
        assert (await client.get(f'/v1/window-agents/jobs/{job_id}/asks')).json() == []
        async with agent_db.acquire() as conn:
            kept = await conn.fetchval('SELECT payload FROM tank.window_agent_asks WHERE ask_id=$1', uuid.UUID(ask_id))
        assert 'diff' not in kept and 'ONE' not in kept  # the patch is not kept after the decision

        command_ask = (await client.post(worker + '/ask', json={'lease': lease, 'kind': 'command', 'command': 'npm test'})).json()['ask_id']
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/asks/{command_ask}', json={'accept': [0]})).status_code == 422
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/asks/{command_ask}', json={'approve': False})).json()['approve'] is False

        # Inputs arrive once, in order; a repeated request is the same message.
        assert (await client.post(worker + '/input', json={'lease': lease})).json() == {'pending': True}
        first = str(uuid.uuid4())
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/messages', json={'text': 'Now the docs', 'request_id': first})).status_code == 202
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/messages', json={'text': 'Now the docs', 'request_id': first})).status_code == 202
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/messages', json={'text': 'other', 'request_id': first})).status_code == 409
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/messages', json={'kind': 'message', 'text': ' ', 'request_id': str(uuid.uuid4())})).status_code == 422
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/messages', json={'kind': 'publish', 'text': 'Fix the counter', 'request_id': str(uuid.uuid4())})).status_code == 202
        assert (await client.post(worker + '/input', json={'lease': lease})).json() == {'pending': False, 'kind': 'message', 'text': 'Now the docs'}
        assert (await client.post(worker + '/input', json={'lease': lease})).json() == {'pending': False, 'kind': 'publish', 'text': 'Fix the counter'}
        assert (await client.post(worker + '/input', json={'lease': lease})).json() == {'pending': True}

        # A finished session takes no more messages or answers.
        assert (await client.post(worker + '/finish', json={'lease': lease, 'status': 'done', 'pr_number': 9, 'sha': 'a' * 40})).status_code == 200
        assert (await client.post(f'/v1/window-agents/jobs/{job_id}/messages', json={'text': 'late', 'request_id': str(uuid.uuid4())})).status_code == 409
        jobs = (await client.get('/v1/window-agents/jobs')).json()
        assert [(j['kind'], j['status'], j['result']['pr_url']) for j in jobs] == [('session', 'done', 'https://github.com/alice/project/pull/9')]


@pytest.mark.asyncio
async def test_session_routes_refuse_ordinary_jobs_and_malformed_asks(agent_db):
    import command
    owner = command.Actor(uuid.uuid4(), 'alice', False)
    actor = [owner]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(actor)), base_url='http://test') as client:
        await client.post('/v1/window-agents/vault/github', json={'name': 'github', 'value': TOKEN})
        task_id = str(uuid.uuid4())
        assert (await client.post('/v1/window-agents/jobs', json={'repo': 'alice/project', 'credential_name': 'github', 'prompt': 'Fix', 'request_id': task_id})).status_code == 202
        assert (await client.get(f'/v1/window-agents/jobs/{task_id}/asks')).status_code == 404
        task = (await client.post('/v1/window-agents/worker/next', json={'kind': 'task'})).json()
        assert (await client.post(f"/v1/window-agents/worker/{owner.tenant_id}/{task_id}/ask", json={'lease': task['lease'], **EDIT})).status_code == 404
        session_id = await start(client)
        session = (await client.post('/v1/window-agents/worker/next', json={'kind': 'session'})).json()
        worker = f"/v1/window-agents/worker/{owner.tenant_id}/{session_id}"
        bad = [
            {'kind': 'edit'},
            {'kind': 'edit', 'files': EDIT['files'], 'command': 'ls'},
            {'kind': 'command', 'command': '  '},
            {'kind': 'command', 'command': 'ls', 'files': EDIT['files']},
            {'kind': 'edit', 'files': [{'name': 'a', 'hunks': [{'index': 0, 'label': 'a', 'diff': '+a'}, {'index': 0, 'label': 'a', 'diff': '+b'}]}]},
            {'kind': 'edit', 'files': [{'name': 'a', 'hunks': [{'index': 0, 'label': 'a', 'diff': 'x' * 120_000}, {'index': 1, 'label': 'a', 'diff': 'x' * 120_000}]}]},
            {'kind': 'edit', 'files': [{'name': f'f{n}', 'hunks': [{'index': n, 'label': 'a', 'diff': '+a'}]} for n in range(21)]},
            {'kind': 'command', 'command': 'x' * 4001},
        ]
        for body in bad:
            assert (await client.post(worker + '/ask', json={'lease': session['lease'], **body})).status_code == 422, body


def test_cloud_session_loop_applies_only_accepted_hunks_with_the_real_cli():
    """The worker's session adapter (workers/window_agent/session.mjs) with the real CLI loop."""
    if not (ROOT / 'cli/node_modules').is_dir():
        pytest.fail('Install the CLI dependencies: npm ci --prefix cli --ignore-scripts')
    result = subprocess.run(['node', '--test', 'workers/window_agent/test/session.test.mjs'], cwd=ROOT,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
