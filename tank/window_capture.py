"""OPLI session decisions as Tervor Code training rows: opt-in per client tenant; always on for
Tervory's own work (platform tenant, OPLI_CAPTURE_OWN_TENANTS, the founder's sessions).

When a tenant's admin switches capture on (with the licence the rows carry), each decided
edit in an OPLI cloud session (tank/window_sessions.py) becomes one ``tank.training_pairs``
row before its patch is cleared:

* every hunk accepted  -> source ``opli.session.accepted_diff`` (positive)
* some hunks accepted  -> source ``opli.session.correction`` (positive: the owner's subset)
* no hunk accepted     -> source ``opli.session.rejected_diff`` (negative, inactive: never a
                          positive completion, kept as the owner's rejection)

Every row is tagged with its source, its licence and the model that proposed it (from the
session's receipts; ``unknown`` when none is recorded, which Tervor's engine rule 3 then
excludes). The existing secret engine (skill ``scan.secrets``: gitleaks when the image has
it, its in-process rules otherwise) runs over every candidate, as does the code-history
mask; any hit drops the row and is counted. With capture off nothing is written at all.
Held-out gold never enters through here: Tervor's dataset builder refuses gold inputs.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import tempfile
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_validator

import command
import window_agents as agents

SCHEMA = """
CREATE TABLE IF NOT EXISTS tank.window_agent_capture (
 tenant_id uuid PRIMARY KEY, enabled boolean NOT NULL DEFAULT false, licence text NOT NULL DEFAULT '',
 changed_by text NOT NULL, changed_at timestamptz NOT NULL DEFAULT now(),
 captured integer NOT NULL DEFAULT 0, dropped_secrets integer NOT NULL DEFAULT 0);
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM pg_class WHERE oid='tank.command_threads'::regclass AND relrowsecurity) THEN
  ALTER TABLE tank.window_agent_capture ENABLE ROW LEVEL SECURITY;
  ALTER TABLE tank.window_agent_capture FORCE ROW LEVEL SECURITY;
  IF NOT EXISTS(SELECT 1 FROM pg_policy WHERE polrelid='tank.window_agent_capture'::regclass AND polname='tenant_access') THEN
   CREATE POLICY tenant_access ON tank.window_agent_capture FOR ALL TO PUBLIC USING(tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid) WITH CHECK(tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid);
  END IF;
 END IF;
END $$;
"""
router = APIRouter(prefix='/v1/window-agents', tags=['window agents'])
SOURCES = {'all': 'opli.session.accepted_diff', 'some': 'opli.session.correction', 'none': 'opli.session.rejected_diff'}
TASK = 'opli.session_edit'


class Capture(command.Body):
    enabled: bool
    licence: str = Field(default='', max_length=500)

    @model_validator(mode='after')
    def licence_when_on(self):
        if self.enabled and not self.licence.strip():
            raise ValueError('Name the licence the captured rows carry.')
        return self


def admin(actor: command.Actor = Depends(agents.actor_identity)) -> command.Actor:
    if not (actor.tenant_admin or actor.founder):
        raise HTTPException(403, 'Only a tenant admin changes training capture.')
    return actor


@router.get('/training-capture')
async def read_capture(actor: command.Actor = Depends(admin)):
    async with command.db().acquire() as conn:
        row = await conn.fetchrow('SELECT enabled,licence,changed_by,changed_at,captured,dropped_secrets FROM tank.window_agent_capture WHERE tenant_id=$1', actor.tenant_id)
    if row is None:
        return {'enabled': False, 'licence': '', 'captured': 0, 'dropped_secrets': 0}
    return {**dict(row), 'changed_at': row['changed_at'].isoformat()}


@router.put('/training-capture')
async def set_capture(body: Capture, actor: command.Actor = Depends(admin)):
    async with command.db().acquire() as conn:
        await conn.execute("""INSERT INTO tank.window_agent_capture(tenant_id,enabled,licence,changed_by) VALUES($1,$2,$3,$4)
            ON CONFLICT(tenant_id) DO UPDATE SET enabled=$2,licence=$3,changed_by=$4,changed_at=now()""",
                           actor.tenant_id, body.enabled, body.licence.strip(), actor.user_id)
    return {'enabled': body.enabled, 'licence': body.licence.strip()}


@lru_cache(maxsize=1)
def secret_engine():
    path = Path(__file__).resolve().parent / 'skills/scan.secrets/1.1.0/engine.py'
    spec = importlib.util.spec_from_file_location('window_capture_scan_secrets', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def has_secret(texts: list[str]) -> bool:
    """The secret engine over the candidate's text, plus the code-history mask."""
    from code_sessions import code_text
    if any(code_text(text) != text or '[redacted]' in text for text in texts):
        return True
    with tempfile.TemporaryDirectory(prefix='opli-capture-') as scratch:
        for number, text in enumerate(texts):
            (Path(scratch) / f'candidate-{number}.txt').write_text(text)
        findings, _ = secret_engine().scan_tree(Path(scratch))
    return bool(findings)


def proposing_model(state: dict) -> str:
    receipts = state.get('receipts') or []
    model = receipts[-1].get('model') if receipts and isinstance(receipts[-1], dict) else None
    return model if isinstance(model, str) and model.strip() else 'unknown'


OWN_LICENCE = 'Tervory-owned source'
PLATFORM_TENANT = '00000000-0000-0000-0000-000000000001'


def own_work(job: dict) -> bool:
    """Tervory's own build (founder, 14 Dec 2026): the platform tenant, the tenants named in
    OPLI_CAPTURE_OWN_TENANTS, and every session the founder runs. On unless OPLI_CAPTURE_OWN=off.
    A client tenant's capture stays its admin's opt-in."""
    import os
    if os.environ.get('OPLI_CAPTURE_OWN', 'on').strip().lower() in {'off', 'false', '0'}:
        return False
    own = {PLATFORM_TENANT, *(t.strip() for t in os.environ.get('OPLI_CAPTURE_OWN_TENANTS', '').split(',') if t.strip())}
    if str(job.get('tenant_id')) in own:
        return True
    try:
        founders = __import__('trigger_signin_config').founders()
    except Exception:
        founders = set()
    return str(job.get('user_id')) in founders


async def capture(conn, job: dict, ask_id, payload: dict, accept: list[int]) -> str | None:
    """Write one row for a decided edit when this tenant opted in, or it is Tervory's own work."""
    setting = await conn.fetchrow('SELECT enabled,licence,changed_by FROM tank.window_agent_capture WHERE tenant_id=$1', job['tenant_id'])
    own = own_work(job)
    if not own and setting is not None and setting['changed_by'] == 'system:own-work':
        setting = None  # switched on only as our own work; OPLI_CAPTURE_OWN=off stops it
    if own:
        await conn.execute("""INSERT INTO tank.window_agent_capture(tenant_id,enabled,licence,changed_by) VALUES($1,true,$2,'system:own-work')
            ON CONFLICT(tenant_id) DO NOTHING""", job['tenant_id'], OWN_LICENCE)
        setting = {'enabled': True, 'licence': (setting['licence'] if setting and setting['enabled'] else '') or OWN_LICENCE}
    if setting is None or not setting['enabled']:
        return None
    files = payload['files']
    total = sum(len(file['hunks']) for file in files)
    kept = set(accept)
    share = 'all' if len(kept) == total else 'none' if not kept else 'some'
    texts = [job['prompt']] + [part for file in files for hunk in file['hunks'] for part in (file['name'], hunk['label'], hunk['diff'])]
    if await asyncio.to_thread(has_secret, texts):
        await conn.execute('UPDATE tank.window_agent_capture SET dropped_secrets=dropped_secrets+1 WHERE tenant_id=$1', job['tenant_id'])
        return 'dropped'
    thread = await conn.fetchval('SELECT state FROM tank.command_threads WHERE thread_id=$1 AND tenant_id=$2', job['thread_id'], job['tenant_id'])
    from main import box_region
    region = box_region()
    accepted = [{'name': file['name'], 'hunks': [h for h in file['hunks'] if h['index'] in kept]} for file in files]
    await conn.execute("""INSERT INTO tank.training_pairs(tenant_id,region,agent,task_type,input,output,approved_by,source,source_ref,
        client_matter,public,active,polarity,teacher_model,licence) VALUES($1,$2,'opli',$3,$4::jsonb,$5::jsonb,$6,$7,$8,$13,false,$9,$10,$11,$12)
        ON CONFLICT(tenant_id,region,source,source_ref) DO NOTHING""",
                       job['tenant_id'], region, TASK, json.dumps({'instruction': job['prompt'], 'repository': job['repo'], 'proposed': files}),
                       json.dumps({'accepted': [f for f in accepted if f['hunks']]}), job['user_id'], SOURCES[share], str(ask_id),
                       share != 'none', 'negative' if share == 'none' else 'positive',
                       proposing_model(command.unpack(thread) if thread else {}), setting['licence'], not own)
    await conn.execute('UPDATE tank.window_agent_capture SET captured=captured+1 WHERE tenant_id=$1', job['tenant_id'])
    return SOURCES[share]


def install(app, tank):
    from contextlib import asynccontextmanager
    app.include_router(router)
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            await agents.migrate(tank, SCHEMA, ['window_agent_capture'])
            yield
    app.router.lifespan_context = lifespan
