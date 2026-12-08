"""Store-room onboarding on Tervory's servers, through Tank's rooms door (rooms_door.py)."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel


class Empty(BaseModel):
    model_config = {'extra': 'forbid'}


def host(tenant):
    return 'http://rig-room-' + str(UUID(str(tenant)))


async def record(pool, tenant):
    async with pool.acquire() as conn:
        return await conn.fetchrow('SELECT state FROM tank.rig_rooms WHERE tenant_id=$1', tenant)


def rooms_on():
    """Store rooms are switched on: the servers' rooms door."""
    from rooms_door import on
    return on()


async def endpoint(pool, actor):
    if not rooms_on():
        return 'http://agent-rig:8003'
    row = await record(pool, actor.tenant_id)
    if row is None:
        return 'http://agent-rig:8003'  # Previously issued stores retain their existing runtime.
    if row['state'] != 'created':
        raise HTTPException(409, 'This store room is not available. Check its lifecycle receipt.')
    return host(actor.tenant_id) + ':8003'


async def public_endpoint(pool, tenant):
    row = await record(pool, tenant)
    if row is None:
        return 'http://agent-rig:8000'
    if row['state'] != 'created':
        raise HTTPException(409, 'This store room is not available.')
    return host(tenant) + ':8000'


async def catalogue_tenants(pool, legacy):
    # Existing Tiger-only platform discovery exposes identifiers, never store data.
    from tenant_db import tenant_scope
    with tenant_scope(UUID('00000000-0000-0000-0000-000000000001'), administrative=True):
        async with pool.acquire() as conn:
            rows = await conn.fetch('SELECT tenant_id,state FROM tank.rig_rooms')
    registered = {str(row['tenant_id']) for row in rows}
    active = {str(row['tenant_id']) for row in rows if row['state'] == 'created'}
    return sorted((set(legacy) - registered) | active)


async def place_order(conn, tenant, action):
    from rooms_door import place
    return await place(conn, 'rig', tenant, action)


def register(parent, identity, db):
    router = APIRouter(prefix='/rig/rooms')

    @router.post('/{action}')
    async def operation(action: str, body: Empty, request: Request, actor=Depends(identity)):
        from command import require_tool
        from trigger_commands import confirmation
        from trigger_routes import code_receipt
        from access import rig_request
        tools = {'onboard': 'rig.store.onboard', 'list': 'rig.rooms.list', 'destroy': 'rig.store.destroy'}
        if action not in tools:
            raise HTTPException(404, 'Unknown room operation.')
        tool = tools[action]
        require_tool(actor, tool)
        if action != 'list':
            confirmation(actor, tool, {})
        if not rooms_on():
            raise HTTPException(503, 'Rig store rooms need the rooms door (ROOMS_DOOR=servers).')
        from main import box_region
        if box_region() != 'us-east':
            raise HTTPException(403, 'Rig store rooms must stay on their configured home box.')
        pool = db()
        if action == 'onboard':
            async with pool.acquire() as conn:
                reserved = await conn.fetchval("INSERT INTO tank.rig_rooms(tenant_id,state) VALUES($1,'creating') ON CONFLICT DO NOTHING RETURNING tenant_id", actor.tenant_id)
            if reserved is None:
                raise HTTPException(409, 'This store already has a room record. Check its lifecycle receipt.')
        elif action == 'destroy':
            current = await record(pool, actor.tenant_id)
            if not current or current['state'] != 'created':
                raise HTTPException(409, 'Check the current room state before destroying it.')
            # Refuse DELETE unless its own authenticated data plane confirms bucket retention.
            saved = await rig_request(actor, 'room-archive', {})
            if saved.get('archived') is not True or saved.get('tenant_id') != str(actor.tenant_id):
                raise HTTPException(409, 'The store did not confirm its retained snapshot.')
            async with pool.acquire() as conn:
                claimed = await conn.fetchval("UPDATE tank.rig_rooms SET state='destroying',updated_at=now() WHERE tenant_id=$1 AND state='created' RETURNING tenant_id", actor.tenant_id)
            if claimed is None:
                raise HTTPException(409, 'Another room operation is in progress.')
        if action != 'list':
            # The room server starts or stops the room within a minute or two and reports back.
            try:
                async with pool.acquire() as conn:
                    order = await place_order(conn, actor.tenant_id, 'create' if action == 'onboard' else 'destroy')
            except Exception:
                async with pool.acquire() as conn:
                    await conn.execute("UPDATE tank.rig_rooms SET state='unknown',updated_at=now() WHERE tenant_id=$1 AND state IN ('creating','destroying')", actor.tenant_id)
                raise
            status = 'creating' if action == 'onboard' else 'destroying'
            return {'name': 'Rig room', 'status': status, 'order': order,
                    'ledger_id': str(await code_receipt(actor.tenant_id, tool, agent='rig')), 'cost_usd': 0}
        async with pool.acquire() as conn:
            rows = await conn.fetch('SELECT tenant_id,state,updated_at FROM tank.rig_rooms WHERE tenant_id=$1', actor.tenant_id)
        return {'name': 'Rig room', 'status': 'listed', 'cost_usd': 0,
                'rooms': [{'tenant_id': str(r['tenant_id']), 'state': r['state'],
                           'updated_at': r['updated_at'].isoformat()} for r in rows],
                'ledger_id': str(await code_receipt(actor.tenant_id, tool, agent='rig'))}

    parent.include_router(router)
