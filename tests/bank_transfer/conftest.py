import base64
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import httpx
import pgserver
import pytest_asyncio
from fastapi import FastAPI

import command
import trigger_bank_transfer as bank
from bank_room import TABLES, WORDING, Room
from tenant_db import TenantPool


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def local_db(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("bank-db"), cleanup_mode="delete")
    try:
        conn = await asyncpg.connect(server.get_uri())
        try:
            await conn.execute((Path(__file__).parents[2] / "tank/schema.sql").read_text())
            assert not await conn.fetchval(
                "SELECT relrowsecurity FROM pg_class WHERE oid='tank.trigger_bank_invoices'::regclass")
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
        await conn.execute(sql)  # idempotent
        if not await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname='bank_test_user'"):
            await conn.execute("CREATE ROLE bank_test_user NOSUPERUSER NOBYPASSRLS")
        await conn.execute("GRANT USAGE ON SCHEMA tank TO bank_test_user")
        for table in TABLES:
            await conn.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON tank.{table} TO bank_test_user")

    async def restricted(conn):
        await conn.execute("SET ROLE bank_test_user")

    limited = await asyncpg.create_pool(local_db, setup=restricted)
    pool = TenantPool(limited)
    actor = command.Actor(uuid4(), uuid4().hex, False, tenant_admin=True)
    current = [actor]

    async def signed_in():
        return current[0]

    async def authorize(value):
        return value

    app = FastAPI()
    app.include_router(bank.router)
    app.dependency_overrides[command.identity] = signed_in
    monkeypatch.setattr(command, "authorized_actor", authorize)
    monkeypatch.setattr(command, "db", lambda: pool)
    for name in ("TANK_VAULT_KEY", "ACCESS_BROWSER_KEY_RIG"):
        monkeypatch.setenv(name, base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("TANK_KEY_RIG", uuid4().hex)
    monkeypatch.setenv("SMTP_HOST", "smtp.invalid")
    monkeypatch.setenv("TRIGGER_BANK_TRANSFER_WORDING", json.dumps(WORDING))
    senders = {}
    monkeypatch.setenv("TRIGGER_BANK_TRANSFER_SENDERS", json.dumps(senders))
    letters = []

    class Mail:
        def __init__(self, tenant):
            self.tenant = tenant

        async def send(self, letter):
            if f.mail_down:
                raise OSError("offline")
            letters.append({**letter, "from": bank.sender(self.tenant)})

    monkeypatch.setattr(bank, "mailer", Mail)
    room = Room()
    monkeypatch.setattr(bank, "room_post", room)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            f = SimpleNamespace(client=client, pool=pool, raw=raw, actor=actor, current=current, letters=letters,
                                room=room, senders=senders, monkeypatch=monkeypatch, mail_down=False)
            yield f
    finally:
        await limited.close()
        await raw.close()


