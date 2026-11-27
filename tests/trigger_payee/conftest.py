import base64
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncpg
import httpx
import pgserver
import pytest_asyncio
from fastapi import FastAPI

import command
import trigger_payee as payee
import trigger_statement_review as review
from fixtures.payee_inputs import address
from tenant_db import TenantPool


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def local_db(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("payee-db"), cleanup_mode="delete")
    try:
        conn = await asyncpg.connect(server.get_uri())
        try:
            await conn.execute((Path(__file__).parents[2] / "tank/schema.sql").read_text())
            assert not await conn.fetchval(
                "SELECT relrowsecurity FROM pg_class WHERE oid='tank.trigger_payee_changes'::regclass"
            )
            await conn.execute("ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY")
        finally:
            await conn.close()
        yield server.get_uri()
    finally:
        server.cleanup()


@pytest_asyncio.fixture
async def clients(local_db, monkeypatch):
    raw = await asyncpg.create_pool(local_db)
    sql = (Path(__file__).parents[2] / "tank/schema.sql").read_text().split(
        "-- BEGIN trigger (new blocks for trigger go here)")[1].split("-- END trigger")[0]
    async with raw.acquire() as conn:
        await conn.execute(sql)
        await conn.execute(sql)
        assert await conn.fetchval(
            "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
            "WHERE oid='tank.trigger_payee_changes'::regclass"
        )
        if not await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname='payee_test_user'"):
            await conn.execute("CREATE ROLE payee_test_user NOSUPERUSER NOBYPASSRLS")
        await conn.execute("GRANT USAGE ON SCHEMA tank TO payee_test_user")
        await conn.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON tank.trigger_payee_changes TO payee_test_user")

    async def restricted(conn):
        await conn.execute("SET ROLE payee_test_user")

    limited = await asyncpg.create_pool(local_db, setup=restricted)
    pool = TenantPool(limited)
    actor = command.Actor(uuid4(), uuid4().hex, False, tenant_admin=True)
    other_admin = uuid4().hex
    addresses = {actor.user_id: address(), other_admin: address()}
    current = [actor]

    async def signed_in():
        return current[0]

    async def authorize(value):
        return value

    app = FastAPI()
    app.include_router(payee.router)
    app.include_router(review.router)
    app.dependency_overrides[command.identity] = signed_in
    monkeypatch.setattr(command, "authorized_actor", authorize)
    monkeypatch.setattr(command, "db", lambda: pool)
    monkeypatch.setattr(payee, "admin_addresses", AsyncMock(return_value=addresses))
    monkeypatch.setenv("TANK_VAULT_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    letters = []

    async def send(recipient, purpose, change_id, code=None):
        letters.append((recipient, purpose, change_id, code))

    monkeypatch.setattr(payee, "notify", send)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            yield SimpleNamespace(client=client, pool=pool, actor=actor, current=current, addresses=addresses,
                                  letters=letters, raw=raw)
    finally:
        await limited.close()
        await raw.close()
