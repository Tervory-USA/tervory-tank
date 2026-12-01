"""OPLI cloud sessions: window jobs of kind ``session`` that their owner steers from any surface.

The worker clones the repository in its rootless container and runs the CLI's agent loop,
but nothing applies or runs by itself: each proposed edit (per hunk) and each command is an
*ask* awaiting the owner; each new request is an *input*; publish opens a ready PR. Model
calls stay on the job's code-turn (Command's gate). Ask payloads are masked like code history
and cleared once decided. Every read and write is scoped by tenant and owning user.
"""
from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_validator

import command
import window_agents as agents
from tenant_db import activate_tenant

SCHEMA = """
CREATE TABLE IF NOT EXISTS tank.window_agent_asks (
 tenant_id uuid NOT NULL, job_id uuid NOT NULL, ask_id uuid NOT NULL,
 kind text NOT NULL CHECK (kind IN ('edit','command')), payload jsonb NOT NULL,
 decision jsonb, created_at timestamptz NOT NULL DEFAULT now(), decided_at timestamptz,
 PRIMARY KEY (tenant_id, ask_id));
CREATE INDEX IF NOT EXISTS window_agent_asks_job ON tank.window_agent_asks(tenant_id, job_id, created_at);
CREATE TABLE IF NOT EXISTS tank.window_agent_inputs (
 tenant_id uuid NOT NULL, job_id uuid NOT NULL, input_id uuid NOT NULL,
 kind text NOT NULL CHECK (kind IN ('message','publish','end')), text text NOT NULL DEFAULT '',
 taken boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (tenant_id, input_id));
CREATE INDEX IF NOT EXISTS window_agent_inputs_job ON tank.window_agent_inputs(tenant_id, job_id, taken, created_at);
DO $$ DECLARE tab text; BEGIN
 IF EXISTS(SELECT 1 FROM pg_class WHERE oid='tank.command_threads'::regclass AND relrowsecurity) THEN
  FOREACH tab IN ARRAY ARRAY['window_agent_asks','window_agent_inputs'] LOOP
   EXECUTE format('ALTER TABLE tank.%I ENABLE ROW LEVEL SECURITY',tab);
   EXECUTE format('ALTER TABLE tank.%I FORCE ROW LEVEL SECURITY',tab);
   IF NOT EXISTS(SELECT 1 FROM pg_policy WHERE polrelid=('tank.'||tab)::regclass AND polname='tenant_access') THEN
    EXECUTE format($policy$CREATE POLICY tenant_access ON tank.%I FOR ALL TO PUBLIC USING(tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid) WITH CHECK(tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)$policy$,tab);
   END IF;
   IF NOT EXISTS(SELECT 1 FROM pg_policy WHERE polrelid=('tank.'||tab)::regclass AND polname='tenant_boundary') THEN
    EXECUTE format($policy$CREATE POLICY tenant_boundary ON tank.%I AS RESTRICTIVE FOR ALL TO PUBLIC USING(tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid) WITH CHECK(tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)$policy$,tab);
   END IF;
  END LOOP;
 END IF;
END $$;
"""
router = APIRouter(prefix='/v1/window-agents', tags=['window agents'])

# The CLI's own edit bounds (cli README, "Code mode"): 20 files, 200,000 UTF-8 bytes.
MAX_FILES = 20
MAX_EDIT_BYTES = 200_000
MAX_HUNKS = 400
MAX_COMMAND = 4_000


class Hunk(command.Body):
    index: int = Field(ge=0, lt=MAX_HUNKS)
    label: str = Field(max_length=300)
    diff: str = Field(max_length=MAX_EDIT_BYTES)


class EditFile(command.Body):
    name: str = Field(min_length=1, max_length=1000)
    hunks: list[Hunk] = Field(min_length=1, max_length=MAX_HUNKS)


class Ask(agents.Lease):
    kind: Literal['edit', 'command']
    files: list[EditFile] | None = Field(default=None, max_length=MAX_FILES)
    command_text: str | None = Field(default=None, alias='command', max_length=MAX_COMMAND)

    @model_validator(mode='after')
    def shape(self):
        if self.kind == 'edit':
            if not self.files or self.command_text is not None:
                raise ValueError('An edit ask carries files only.')
            indexes = [hunk.index for file in self.files for hunk in file.hunks]
            if len(indexes) != len(set(indexes)) or len(indexes) > MAX_HUNKS:
                raise ValueError('Hunk indexes must be unique.')
            if sum(len(hunk.diff.encode()) for file in self.files for hunk in file.hunks) > MAX_EDIT_BYTES:
                raise ValueError('The edit is larger than one code-mode diff.')
        elif self.files is not None or not (self.command_text or '').strip():
            raise ValueError('A command ask carries the command only.')
        return self


class AskRef(agents.Lease):
    ask_id: uuid.UUID


class Decide(command.Body):
    accept: list[int] | None = Field(default=None, max_length=MAX_HUNKS)
    approve: bool | None = None

    @model_validator(mode='after')
    def one(self):
        if (self.accept is None) == (self.approve is None):
            raise ValueError('Send accept (hunk indexes) for an edit or approve for a command.')
        return self


class Message(command.Body):
    kind: Literal['message', 'publish', 'end'] = 'message'
    text: str = Field(default='', max_length=18000)
    request_id: uuid.UUID

    @model_validator(mode='after')
    def text_for_messages(self):
        if self.kind == 'message' and not self.text.strip():
            raise ValueError('A message needs text.')
        return self


def masked(body: Ask) -> dict:
    """Mask secret-looking lines exactly as resumable code history does."""
    from code_sessions import code_text
    if body.kind == 'command':
        return {'kind': 'command', 'command': code_text(body.command_text)}
    return {'kind': 'edit', 'files': [{'name': code_text(f.name), 'hunks': [
        {'index': h.index, 'label': code_text(h.label), 'diff': code_text(h.diff)} for h in f.hunks]} for f in body.files]}


async def owned_session(conn, actor, job_id):
    row = await conn.fetchrow('SELECT * FROM tank.window_agent_jobs WHERE tenant_id=$1 AND user_id=$2 AND job_id=$3',
                              actor.tenant_id, actor.user_id, job_id)
    if row is None or row['kind'] != 'session':
        raise HTTPException(404, 'Session not found.')
    return row


@router.post('/sessions', status_code=202)
async def start_session(body: agents.Start, actor: command.Actor = Depends(agents.actor_identity)):
    return await agents.enqueue(body, actor, kind='session')


@router.post('/jobs/{job_id}/messages', status_code=202)
async def send_message(job_id: uuid.UUID, body: Message, actor: command.Actor = Depends(agents.actor_identity)):
    async with command.db().acquire() as conn:
        async with conn.transaction():
            row = await owned_session(conn, actor, job_id)
            if row['status'] not in {'queued', 'running'}:
                raise HTTPException(409, 'This session has finished.')
            previous = await conn.fetchrow('SELECT job_id,kind,text FROM tank.window_agent_inputs WHERE tenant_id=$1 AND input_id=$2',
                                           actor.tenant_id, body.request_id)
            if previous:
                if (previous['job_id'], previous['kind'], previous['text']) != (job_id, body.kind, body.text):
                    raise HTTPException(409, 'Request already used for another message.')
                return {'input_id': str(body.request_id)}
            await conn.execute('INSERT INTO tank.window_agent_inputs(tenant_id,job_id,input_id,kind,text) VALUES($1,$2,$3,$4,$5)',
                               actor.tenant_id, job_id, body.request_id, body.kind, body.text)
    return {'input_id': str(body.request_id)}


@router.get('/jobs/{job_id}/asks')
async def pending_asks(job_id: uuid.UUID, actor: command.Actor = Depends(agents.actor_identity)):
    async with command.db().acquire() as conn:
        await owned_session(conn, actor, job_id)
        rows = await conn.fetch('SELECT ask_id,kind,payload,created_at FROM tank.window_agent_asks WHERE tenant_id=$1 AND job_id=$2 AND decision IS NULL ORDER BY created_at',
                                actor.tenant_id, job_id)
    return [{'ask_id': str(r['ask_id']), 'kind': r['kind'], **command.unpack(r['payload']), 'created_at': r['created_at'].isoformat()} for r in rows]


@router.post('/jobs/{job_id}/asks/{ask_id}')
async def decide(job_id: uuid.UUID, ask_id: uuid.UUID, body: Decide, actor: command.Actor = Depends(agents.actor_identity)):
    async with command.db().acquire() as conn:
        async with conn.transaction():
            row = await owned_session(conn, actor, job_id)
            if row['status'] != 'running':
                raise HTTPException(409, 'This session is not running.')
            ask = await conn.fetchrow('SELECT kind,payload,decision FROM tank.window_agent_asks WHERE tenant_id=$1 AND job_id=$2 AND ask_id=$3 FOR UPDATE',
                                      actor.tenant_id, job_id, ask_id)
            if ask is None:
                raise HTTPException(404, 'Nothing is waiting for that answer.')
            if ask['decision'] is not None:
                raise HTTPException(409, 'That was already answered.')
            if ask['kind'] == 'edit':
                if body.accept is None:
                    raise HTTPException(422, 'Send the accepted hunk indexes.')
                allowed = {h['index'] for f in command.unpack(ask['payload'])['files'] for h in f['hunks']}
                if len(set(body.accept)) != len(body.accept) or not set(body.accept) <= allowed:
                    raise HTTPException(422, 'Accept only hunks from this edit.')
                decision = {'accept': sorted(body.accept)}
                await __import__('window_capture').capture(conn, row, ask_id, command.unpack(ask['payload']), decision['accept'])  # opt-in; off writes nothing
            else:
                if body.approve is None:
                    raise HTTPException(422, 'Send approve for a command.')
                decision = {'approve': body.approve}
            # The decision is kept; the patch or command text is not.
            await conn.execute("UPDATE tank.window_agent_asks SET decision=$4::jsonb,decided_at=now(),payload=jsonb_build_object('kind',kind) WHERE tenant_id=$1 AND job_id=$2 AND ask_id=$3",
                               actor.tenant_id, job_id, ask_id, json.dumps(decision))
    return {'ask_id': str(ask_id), **decision}


async def session_lease(conn, tenant_id, job_id, lease):
    if (await agents.leased(conn, tenant_id, job_id, lease))['kind'] != 'session':
        raise HTTPException(404, 'Job not found.')


@router.post('/worker/{tenant_id}/{job_id}/ask', status_code=201)
async def worker_ask(tenant_id: uuid.UUID, job_id: uuid.UUID, body: Ask):
    activate_tenant(tenant_id)
    payload = masked(body)
    ask_id = uuid.uuid4()
    async with command.db().acquire() as conn:
        async with conn.transaction():
            await session_lease(conn, tenant_id, job_id, body.lease)
            if await conn.fetchval('SELECT 1 FROM tank.window_agent_asks WHERE tenant_id=$1 AND job_id=$2 AND decision IS NULL', tenant_id, job_id):
                raise HTTPException(409, 'One question at a time.')
            await conn.execute('INSERT INTO tank.window_agent_asks(tenant_id,job_id,ask_id,kind,payload) VALUES($1,$2,$3,$4,$5::jsonb)',
                               tenant_id, job_id, ask_id, body.kind, json.dumps(payload))
    return {'ask_id': str(ask_id)}


@router.post('/worker/{tenant_id}/{job_id}/answer')
async def worker_answer(tenant_id: uuid.UUID, job_id: uuid.UUID, body: AskRef):
    activate_tenant(tenant_id)
    async with command.db().acquire() as conn:
        await session_lease(conn, tenant_id, job_id, body.lease)
        decision = await conn.fetchval('SELECT decision FROM tank.window_agent_asks WHERE tenant_id=$1 AND job_id=$2 AND ask_id=$3',
                                       tenant_id, job_id, body.ask_id)
    return {'pending': True} if decision is None else {'pending': False, **command.unpack(decision)}


@router.post('/worker/{tenant_id}/{job_id}/input')
async def worker_input(tenant_id: uuid.UUID, job_id: uuid.UUID, body: agents.Lease):
    activate_tenant(tenant_id)
    async with command.db().acquire() as conn:
        async with conn.transaction():
            await session_lease(conn, tenant_id, job_id, body.lease)
            row = await conn.fetchrow('SELECT input_id,kind,text FROM tank.window_agent_inputs WHERE tenant_id=$1 AND job_id=$2 AND NOT taken ORDER BY created_at,input_id LIMIT 1 FOR UPDATE SKIP LOCKED',
                                      tenant_id, job_id)
            if row is not None:
                await conn.execute('UPDATE tank.window_agent_inputs SET taken=true WHERE tenant_id=$1 AND input_id=$2', tenant_id, row['input_id'])
    return {'pending': True} if row is None else {'pending': False, 'kind': row['kind'], 'text': row['text']}


def install(app, tank):
    app.include_router(router)
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            await agents.migrate(tank, SCHEMA, ['window_agent_asks', 'window_agent_inputs'])
            yield
    app.router.lifespan_context = lifespan
