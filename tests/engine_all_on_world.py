"""Loopback Tank HTTP server, disposable PostgreSQL and synthetic service boundaries."""
import asyncio
from contextlib import asynccontextmanager
from importlib.util import spec_from_file_location, module_from_spec
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import uuid

import asyncpg
import httpx
import pgserver
import uvicorn

import code_admission
import command
import embedding_cache
import engine_learning_world as learning
import engine_memory
import paid_steps
import request_router
import routellm_shadow
import savings_ledger
import shared_work
import trigger_signin_config
from trigger_signin_guard import TriggerSigninMiddleware
from qdrant_client import QdrantClient
from trigger_signin_fakes import set_founders

ROOT = Path(__file__).resolve().parents[1]
CLIENT = httpx.AsyncClient
# All values below belong to the disposable instance. Three switches use the older '1' spelling.
ORDER = tuple('ENGINE_' + name + '_ENABLED' for name in (
    'LEDGER', 'STATUS_NUMBERS', 'C1', 'C4', 'C5_ALL_PROVIDERS', 'SHARED_WORK', 'IDEMPOTENCY',
    'CODE_GATE', 'CODE_PROGRESS', 'CODE_TOOL_LIMITS', 'CODE_PREFLIGHT', 'CODE_SPIN',
    'CODE_SLICING', 'CODE_OUTPUT_CAPS', 'CODE_TENANT_CAPS', 'CODE_FIX_MEMORY',
    'CODE_ROLLBACK', 'CODE_DIFFS', 'CODE_ADMISSION', 'ROUTER_LATENCY', 'ROUTER',
    'SHADOW_COVERAGE', 'LEARNING_REPLAY', 'ROLLBACK', 'I8', 'SEMANTIC_CALIBRATION', 'STRIPE_METERING'))
ONE = {'ENGINE_C1_ENABLED', 'ENGINE_C4_ENABLED', 'ENGINE_I8_ENABLED'}
OPTIONS = {
    'ENGINE_LOCAL_URL': 'http://127.0.0.1:1', 'ENGINE_LARGE_URL': 'http://127.0.0.1:1',
    # Room for the full catalogue at the dispatch gate's UTF-8 upper bound.
    'ENGINE_CODE_BUDGET_TOKENS': '1000000', 'ENGINE_CODE_BUDGET_USD': '5',
    'ENGINE_CODE_SPIN_SLOTS': '2', 'ENGINE_CODE_ADMISSION_CONCURRENT': '2',
    'ENGINE_CODE_ADMISSION_PER_MINUTE': '20', 'ENGINE_ROUTER_SERVE_TASK_TYPES': 'engine.classify',
    'ENGINE_LEDGER_FEE_PLAN': 'base_plus_share', 'ENGINE_LEDGER_FEE_FLAT_USD': '1',
    'ENGINE_LEDGER_FEE_SHARE': '0.1', 'ENGINE_STRIPE_METER_EVENT': 'fixture.savings', 'ENGINE_STRIPE_METER_KEY': '',
    'ENGINE_IDEMPOTENCY_TTL_HOURS': '72', 'ENGINE_SEMANTIC_LIVE_TENANT': '',
}


def database(path):
    return pgserver.get_server(path, cleanup_mode='delete')


def configure(patch, enabled):
    for name in ORDER:
        if name in enabled:
            patch.setenv(name, '1' if name in ONE else 'true')
        else:
            patch.delenv(name, raising=False)
    for name, value in OPTIONS.items():
        patch.setenv(name, value)


@asynccontextmanager
async def serve(app):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan='off', access_log=False, log_level='error'))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if serving.done():
                        await serving
                        raise RuntimeError('Tank exited before accepting requests')
                    await asyncio.sleep(.01)
            async with CLIENT(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=120) as client:
                yield client
        finally:
            server.should_exit = True
            await serving


def load_tank(patch, pool):
    spec = spec_from_file_location('main', ROOT / 'tank/main.py')
    tank = module_from_spec(spec)
    patch.setitem(sys.modules, 'main', tank)
    spec.loader.exec_module(tank)  # startup-only router registration must see this prefix
    tank._pool = pool
    tank._http = object()  # use the file roster; every inference transport below is fake
    tank.app.dependency_overrides[tank.require_key] = lambda: None
    tank.app.dependency_overrides[command.identity] = command.signed_in_actor
    return tank


@asynccontextmanager
async def instance(patch, uri, enabled):
    configure(patch, enabled)
    patch.setenv('DATABASE_URL', uri)
    patch.setenv('TANK_API_KEY', 'fixture-placeholder')
    patch.setenv('LITELLM_MASTER_KEY', 'fixture-placeholder')
    patch.setenv('LITELLM_URL', 'http://127.0.0.1:1')
    async with asyncpg.create_pool(uri, min_size=1, max_size=12) as pool:
        await pool.execute((ROOT / 'tank/schema.sql').read_text())
        tank = load_tank(patch, pool)
        actors = {role: uuid.uuid4() for role in ('left', 'right')}
        b = SimpleNamespace(tank=tank, pool=pool, tenants=tuple(actors.values()), code_answer=None, sent=[])

        def headers(user, role='member', tenant=None):
            slot = next(key for key, value in actors.items() if value == (tenant or b.tenants[0]))
            return {'x-test-session': slot, 'x-test-persona': user, 'x-test-role': role}
        b.native_headers = headers
        set_founders(patch, 'founder-fixture')
        async def verified(middleware, scope, receive, send):
            token = trigger_signin_config._issuer.set(trigger_signin_config.ISSUERS['us-east'])
            try:
                await middleware.serve(scope, receive, send)
            finally:
                trigger_signin_config._issuer.reset(token)
        patch.setattr(TriggerSigninMiddleware, 'dispatch', verified)

        # Replace the external identity provider with verified test sessions. Tenant-owned
        # queries, founder/admin checks and the application's actor binding remain real.
        async def session(scope, receive, send):
            source = dict(scope['headers'])
            tenant = actors[source.get(b'x-test-session', b'left').decode()]
            user = source.get(b'x-test-persona', b'founder-fixture').decode()
            admin = source.get(b'x-test-role', b'org_admin') == b'org_admin'
            scope.setdefault('state', {})['trigger_signin'] = dict(tenant_id=tenant, user_id=user, tenant_admin=admin)
            scope['headers'] = [*scope['headers'], (b'x-tervory-tenant', str(tenant).encode()),
                                (b'x-tervory-user', user.encode()), (b'x-tervory-role', b'org:admin' if admin else b'member')]
            await b.tank.app(scope, receive, send)

        await learning.build(b, patch)
        # Use the same test roster and fake gold judge as the established learning proof.
        gateway = learning.Models.__call__
        prefixes = set()

        async def answer(models, request):
            body = json.loads(request.content)
            b.sent.append(body)
            response = await gateway(models, request)
            result = response.json()
            prefix = (body['model'], body.get('prompt_cache_key'), json.dumps(body['messages'][0], sort_keys=True))
            result['usage']['prompt_tokens_details'] = {'cached_tokens': 24 if prefix in prefixes else 0}
            prefixes.add(prefix)
            if b.code_answer is not None and any('You assist with a local code folder' in
                                                   str(m['content']) for m in body['messages']):
                result['choices'][0]['message']['content'] = b.code_answer
            return httpx.Response(200, json=result, headers={k: v for k, v in response.headers.items() if k.startswith('x-')})
        patch.setattr(learning.Models, '__call__', answer)

        async def memory(path, body):
            request = httpx.Request('POST', 'http://hermes.test/' + path, json=body)
            result = (await b.hermes(request)).json()
            if path == 'recall':
                with embedding_cache.measure() as counter:
                    embedding_cache.embed('fixture-vector', body['query'], 2, lambda: [.5, .5])
                result['embedding_cache'] = counter.values
            return result
        patch.setattr(engine_memory, 'send', memory)
        patch.setattr(routellm_shadow, 'score', lambda prompt: .25)
        patch.setattr(shared_work, '_ready', set())
        patch.setitem(shared_work.PUBLIC, 'regulation.summary', shared_work.PublicTask('fixture.public', 'statutes', ('rule',)))
        code_admission.reset()
        vector_db = QdrantClient(location=':memory:')
        patch.setattr(embedding_cache, '_cache', embedding_cache.VectorCache(vector_db))
        await pool.execute("UPDATE tank.policy SET cache_ttl_s=300 WHERE task_type=$1", b.task_type)
        for task in ('command.code', 'fixture.public'):
            await pool.execute("""INSERT INTO tank.policy(task_type,model,max_tokens_out,cache_scope)
                SELECT $1,model,1000,'none' FROM tank.policy WHERE task_type=$2
                ON CONFLICT DO NOTHING""", task, b.task_type)
        await pool.execute("""UPDATE tank.policy SET model=(SELECT model FROM tank.policy WHERE task_type=$1),
            max_tokens_out=2048 WHERE task_type='command.code'""", b.task_type)
        await pool.execute("""INSERT INTO tank.evals(tenant_id,task_type,input,expected)
            SELECT tenant_id,'command.code',input,expected FROM tank.evals WHERE task_type=$1""", b.task_type)
        roster = await tank._roster_models()
        baseline = await pool.fetchval("SELECT model FROM tank.policy WHERE task_type=$1", b.task_type)
        await pool.execute("""INSERT INTO tank.proof_prices(model,family,input_usd,output_usd)
            VALUES($1,'fixture',0.000001,0.000002) ON CONFLICT DO NOTHING""", baseline)
        async with pool.acquire() as conn:
            for task in (b.task_type, 'command.code', 'fixture.public'):
                await savings_ledger.pin_baseline(conn, task, baseline, 'fixture')
                for suffix in ('#engine-eval', '#engine-shadow', '.shadow', ''):
                    target = task + suffix
                    for entry in roster:
                        seat = entry['model_name']
                        owner = paid_steps.product(target, 'orchestrator' if task == 'command.code' else 'tier0')
                        step = paid_steps.model_step(target, seat, agent=owner)
                        await paid_steps.register(conn, step, owner, 'model', 'tank.policy', task=target, model=seat)
                        owners = (tank.PLATFORM_TENANT,) if suffix == '.shadow' else b.tenants
                        await conn.executemany("""INSERT INTO tank.paid_step_settings(tenant_id,step_id,mode,updated_by)
                            VALUES($1,$2,'auto','fixture') ON CONFLICT DO NOTHING""", [(t, step) for t in owners])
        def activate(name):
            patch.setenv(name, '1' if name in ONE else 'true')
            if name in {savings_ledger.SETTING, shared_work.SETTING}:
                # These two routers are built at import. Restart Tank against the
                # same database, retaining only the test service boundaries.
                restarted = load_tank(patch, pool)
                restarted._roster_models = tank._roster_models
                b.tank = restarted
        b.activate = activate
        try:
            async with serve(session) as b.client:
                yield b
        finally:
            await request_router.drain()
            for runtime in (tank, b.tank):
                while runtime._background:
                    await asyncio.gather(*runtime._background.copy())
            code_admission.reset()
            vector_db.close()
