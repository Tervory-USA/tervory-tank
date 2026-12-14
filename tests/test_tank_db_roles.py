"""Tank's tenant login and forced row-level security on the servers (tank/db_roles.py, 14 Dec 2026).

Server A's database started empty, Tank connected as the database owner, and no tenant table had
row-level security, so Zin.Zan's channel routes answered 503 "not configured". These tests check
the pieces offline, then (with a disposable Postgres) start the real Tank twice exactly as Server A
did and then as the servers' compose file now does, and prove the tenant login is locked in.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tank"))
sys.path.insert(0, str(ROOT / "agents/_chassis"))
sys.path.insert(0, str(ROOT / "ops/servers"))

import db_roles  # noqa: E402
from chassis import roles as chassis_roles  # noqa: E402

PRODUCTION = ROOT / "ops/servers/docker-compose.production.yml"
MIGRATIONS = ROOT / "db/migrations/tenant_rls"
PASSWORD = "t" * 40


def _body(path: Path) -> str:
    return "".join(line for line in path.read_text().splitlines(keepends=True) if not line.startswith("--"))


@pytest.mark.parametrize("schema", db_roles.TENANT_SCHEMAS)
def test_tank_applies_exactly_the_reviewed_migration(schema):
    assert db_roles.rls_sql(schema) == _body(MIGRATIONS / f"{schema}.sql")


def test_only_tanks_own_schemas():
    with pytest.raises(ValueError):
        db_roles.rls_sql("agent_rig")


@pytest.mark.parametrize("url", [
    "postgresql://tank_app@postgres:5432/tervory",                  # no password
    "postgresql://tank_app:short@postgres:5432/tervory",            # too short
    "postgresql://Tank-App:" + PASSWORD + "@postgres:5432/tervory",  # not a plain role name
])
def test_tenant_login_refuses_unusable_urls(url):
    with pytest.raises(RuntimeError) as error:
        db_roles.tenant_login(url)
    assert PASSWORD not in str(error.value) and "short" not in str(error.value)


def test_enabled_only_when_switched_on():
    assert db_roles.enabled({"TANK_DB_ROLES": "on"})
    assert not db_roles.enabled({"TANK_DB_ROLES": "off"})
    assert not db_roles.enabled({})


def _services():
    return yaml.safe_load(PRODUCTION.read_text().replace("!override", "").replace("!reset", ""))["services"]


def test_servers_compose_uses_two_logins():
    services = _services()
    tank = services["tank"]["environment"]
    assert tank["DATABASE_URL"].startswith("postgresql://tank_app:${TANK_DB_PASSWORD:?")
    assert tank["TANK_ADMIN_DATABASE_URL"].startswith("postgresql://${POSTGRES_USER:-tervory}:${POSTGRES_PASSWORD}@")
    assert tank["TANK_RLS_ADMIN_ROLE"] == "${POSTGRES_USER:-tervory}"
    assert tank["TANK_DB_ROLES"] == "on"
    za = services["za-tank"]["environment"]
    assert za["TANK_DB_ROLES"] == "off" and za["TANK_ADMIN_DATABASE_URL"] == ""
    rig = services["agent-rig"]["environment"]
    assert rig["CHASSIS_ADMIN_DATABASE_URL"].startswith("postgresql://agent_rig_admin:${AGENT_DB_ADMIN_PASSWORD_RIG:?")
    assert services["agent-roles"]["environment"]["AGENT_DB_ADMIN_PASSWORD_RIG"] == "${AGENT_DB_ADMIN_PASSWORD_RIG:-}"


def test_release_derives_the_login_passwords_and_keeps_set_values(monkeypatch):
    import release

    assert {"TANK_DB_PASSWORD", "AGENT_DB_ADMIN_PASSWORD_RIG"} <= set(release.DERIVED_SHARED_KEYS)
    monkeypatch.setenv("SERVER_SETTINGS", "TRIGGER_SIGNIN_MASTERKEY=" + "m" * 32 + "\nAGENT_DB_ADMIN_PASSWORD_RIG=kept-as-set")
    values = release._environment_values()
    assert re.fullmatch(r"[0-9a-f]{64}", values["TANK_DB_PASSWORD"])
    assert values["AGENT_DB_ADMIN_PASSWORD_RIG"] == "kept-as-set"
    assert release._environment_values()["TANK_DB_PASSWORD"] == values["TANK_DB_PASSWORD"]


def test_room_admin_login_statements():
    statements = chassis_roles.admin_statements_for("rig", "secret-'pw")
    text = "\n".join(statements)
    assert "CREATE ROLE agent_rig_admin LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS" in text
    assert "'secret-''pw'" in text
    assert "GRANT agent_rig TO agent_rig_admin" in statements
    assert chassis_roles.admin_passwords_from_env(
        {"AGENT_DB_ADMIN_PASSWORD_RIG": "x", "AGENT_DB_PASSWORD_RIG": "y"}) == [("rig", "x")]


def test_room_admin_needs_its_room_role():
    class Conn:
        async def execute(self, statement):
            return None

    with pytest.raises(chassis_roles.RoleProvisionError):
        asyncio.run(chassis_roles.apply_roles(Conn(), {"AGENT_DB_ADMIN_PASSWORD_RIG": "x" * 30}))


# ------------------------------------------------------------------ against a real Postgres

def _admin_url() -> str:
    for name in ("RLS_TEST_DATABASE_URL", "POOL_SCHEMA_DATABASE_URL"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    pytest.skip("RLS_TEST_DATABASE_URL explicitly opts into disposable Postgres tests")
    return ""


def _url(base: str, database: str, user: str | None = None, password: str | None = None) -> str:
    parts = urlsplit(base)
    netloc = parts.netloc.rsplit("@", 1)[-1]
    if user:
        netloc = f"{user}:{password}@{netloc}" if password else f"{user}@{netloc}"
    else:
        netloc = parts.netloc
    return urlunsplit((parts.scheme, netloc, "/" + database, "", ""))


async def _run(base: str, statement: str) -> None:
    conn = await asyncpg.connect(base)
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


def test_real_tank_locks_in_a_server_a_database():
    """Server A as it was (owner login, no RLS), then Tank with TANK_DB_ROLES on, twice."""
    import test_tank_boots as boots

    base = _admin_url()
    name = "tank_roles_" + uuid4().hex[:12]
    role = "tank_app_" + uuid4().hex[:8]
    owner = asyncio.run(_owner(base))
    asyncio.run(_run(base, f'CREATE DATABASE "{name}"'))
    try:
        owner_url = _url(base, name)
        boots._boot(owner_url)  # Server A until now: one owner login, no row-level security
        assert asyncio.run(_forced(owner_url, "tank.zinzan_channels")) is False
        tenant_url = _url(base, name, role, PASSWORD)
        env = {"TANK_DB_ROLES": "on", "TANK_ADMIN_DATABASE_URL": owner_url, "TANK_RLS_ADMIN_ROLE": owner}
        for _ in range(2):  # the release, then any later restart
            out = _boot_with(boots, tenant_url, env)
            assert PASSWORD not in out
        asyncio.run(_prove(owner_url, tenant_url, role))
    finally:
        asyncio.run(_run(base, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        asyncio.run(_run(base, f'DROP ROLE IF EXISTS "{role}"'))


def test_real_tank_locks_in_a_fresh_database():
    import test_tank_boots as boots

    base = _admin_url()
    name = "tank_fresh_" + uuid4().hex[:12]
    role = "tank_app_" + uuid4().hex[:8]
    owner = asyncio.run(_owner(base))
    asyncio.run(_run(base, f'CREATE DATABASE "{name}"'))
    try:
        owner_url = _url(base, name)
        tenant_url = _url(base, name, role, PASSWORD)
        env = {"TANK_DB_ROLES": "on", "TANK_ADMIN_DATABASE_URL": owner_url, "TANK_RLS_ADMIN_ROLE": owner}
        _boot_with(boots, tenant_url, env)
        # Product hooks add a few tables after startup (window_capture's, forced with their own
        # tenant policy); the next start adds the restrictive boundary to those as well.
        _boot_with(boots, tenant_url, env)
        asyncio.run(_prove(owner_url, tenant_url, role))
    finally:
        asyncio.run(_run(base, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        asyncio.run(_run(base, f'DROP ROLE IF EXISTS "{role}"'))


def test_tank_refuses_roles_without_an_admin_login():
    import test_tank_boots as boots

    base = _admin_url()
    with pytest.raises(pytest.fail.Exception) as failed:
        _boot_with(boots, base, {"TANK_DB_ROLES": "on", "TANK_ADMIN_DATABASE_URL": ""})
    assert "TANK_DB_ROLES needs TANK_ADMIN_DATABASE_URL" in str(failed.value)


def _boot_with(boots, url: str, env: dict[str, str]) -> str:
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        return boots._boot(url)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


async def _owner(base: str) -> str:
    conn = await asyncpg.connect(base)
    try:
        return await conn.fetchval("SELECT current_user")
    finally:
        await conn.close()


async def _forced(url: str, table: str) -> bool:
    conn = await asyncpg.connect(url)
    try:
        return await conn.fetchval("SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid=$1::regclass", table)
    finally:
        await conn.close()


async def _prove(owner_url: str, tenant_url: str, role: str) -> None:
    from tenant_db import TenantPool, tenant_scope
    from command_tools._user_assertion import PostgresNonces

    owner = await asyncpg.connect(owner_url)
    try:
        assert await db_roles.unprotected(owner) == []
        assert await _forced(owner_url, "tank.zinzan_channels") is True
        facts = await owner.fetchrow("SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname=$1", role)
        assert facts["rolcanlogin"] and not facts["rolsuper"] and not facts["rolbypassrls"]
        a, b = uuid4(), uuid4()
        for tenant in (a, b):
            await owner.execute("INSERT INTO tank.zinzan_channels(tenant_id,binding_id,channel_id,slug,approved_by,approved_at) VALUES ($1,$2,$3,$4,'ci',now())",
                                tenant, uuid4(), "ch-" + tenant.hex, "s" + tenant.hex[:8])
    finally:
        await owner.close()
    raw = await asyncpg.create_pool(tenant_url, min_size=1, max_size=2)
    try:
        assert await raw.fetchval("SELECT current_user") == role
        pool = TenantPool(raw)
        with tenant_scope(a):
            async with pool.acquire() as conn:
                seen = {r["tenant_id"] for r in await conn.fetch("SELECT tenant_id FROM tank.zinzan_channels")}
        assert seen == {a}
        with tenant_scope(None):
            async with pool.acquire() as conn:
                assert await conn.fetchval("SELECT count(*) FROM tank.zinzan_channels") == 0
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute("ALTER TABLE tank.zinzan_channels NO FORCE ROW LEVEL SECURITY")
        with tenant_scope(a):
            async with pool.acquire() as conn:
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute("INSERT INTO tank.zinzan_channels(tenant_id,binding_id,channel_id,slug,approved_by,approved_at) "
                                       "VALUES ($1,$2,'x','y','ci',now())", b, uuid4())
        # Zin.Zan's console replay wall runs its setup through the tenant login.
        nonces = PostgresNonces(pool, "tank")
        with tenant_scope(a):
            assert await nonces.claim(str(a), "n-" + uuid4().hex, 4102444800) is True
    finally:
        await raw.close()


def test_room_admin_login_passes_the_chassis_check():
    base = _admin_url()
    name = "room_admin_" + uuid4().hex[:12]
    asyncio.run(_run(base, f'CREATE DATABASE "{name}"'))
    room_pw, admin_pw = "r" * 32, "a" * 32

    async def scenario():
        owner = await asyncpg.connect(_url(base, name))
        try:
            await owner.execute((ROOT / "tank/schema.sql").read_text())
            await chassis_roles.apply_roles(owner, {"AGENT_DB_PASSWORD_RIG": room_pw,
                                                    "AGENT_DB_ADMIN_PASSWORD_RIG": admin_pw})
            await chassis_roles.apply_roles(owner, {"AGENT_DB_PASSWORD_RIG": room_pw,
                                                    "AGENT_DB_ADMIN_PASSWORD_RIG": admin_pw})
        finally:
            await owner.close()
        admin = await asyncpg.connect(_url(base, name, "agent_rig_admin", admin_pw))
        room = await asyncpg.connect(_url(base, name, "agent_rig", room_pw))
        try:
            await chassis_roles.check_room_login(admin, "rig", admin=True)
            await chassis_roles.check_room_login(room, "rig", admin=False)
            await admin.execute("CREATE TABLE IF NOT EXISTS agent_rig.probe(tenant_id uuid)")
            assert await admin.fetchval("SELECT rolbypassrls FROM pg_roles WHERE rolname=current_user") is False
        finally:
            await admin.close()
            await room.close()

    try:
        asyncio.run(scenario())
    finally:
        # agent_rig and agent_rig_admin are cluster roles other disposable databases share.
        asyncio.run(_run(base, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
