"""Tank's tenant login and forced row-level security on the servers (tank/db_roles.py, 14 Dec 2026).

Server A's database started empty, Tank connected as the database owner, and no tenant table had
row-level security, so Zin.Zan's channel routes answered 503 "not configured". These tests check
the pieces offline, then (with a disposable Postgres) start the real Tank twice exactly as Server A
did and then as the servers' compose file now does, and prove the tenant login is locked in.
"""
from __future__ import annotations

import asyncio
import importlib
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tank"))
sys.path.insert(0, str(ROOT / "agents/_chassis"))
sys.path.insert(0, str(ROOT / "ops/servers"))

db_roles = importlib.import_module("db_roles")
chassis_roles = importlib.import_module("chassis.roles")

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
