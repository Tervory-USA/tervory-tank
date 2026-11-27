"""Tenant concurrency at the actual gateway dispatch, shared by Tank workers."""
import asyncio
from contextlib import asynccontextmanager
import os
import re
import uuid

from fastapi import HTTPException

import paid_steps


class Busy(HTTPException):
    _paid_unspent = True


@asynccontextmanager
async def slot(tenant_id, paid=True):
    limit = os.environ.get('TANK_PAID_MAX_CONCURRENT', '')
    if not paid or not limit:
        yield
        return
    if not re.fullmatch(r'[1-9][0-9]{0,3}', limit):
        raise Busy(503, 'Invalid paid dispatch concurrency setting')
    lease = uuid.uuid4()
    async with paid_steps.connection(tenant_id) as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))', f'dispatch:{tenant_id}')
        await conn.execute('DELETE FROM tank.model_dispatch_leases WHERE tenant_id=$1 AND expires_at<=now()', tenant_id)
        active = await conn.fetchval('SELECT count(*) FROM tank.model_dispatch_leases WHERE tenant_id=$1', tenant_id)
        if active >= int(limit):
            raise Busy(429, 'Paid dispatch capacity is in use', headers={'Retry-After': '5'})
        await conn.execute("""INSERT INTO tank.model_dispatch_leases(tenant_id,id,expires_at)
            VALUES($1,$2,clock_timestamp()+interval '180 seconds')""", tenant_id, lease)
    # No connection is held over the network call. If a worker dies after
    # dispatch, its slot survives until the bounded request could have finished.
    try:
        async with asyncio.timeout(150):
            yield
    finally:
        async with paid_steps.connection(tenant_id) as conn:
            await conn.execute('DELETE FROM tank.model_dispatch_leases WHERE tenant_id=$1 AND id=$2', tenant_id, lease)
