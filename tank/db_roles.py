"""Tank's two database logins and tenant row-level security, set up by Tank itself.

14 Dec 2026: Server A's database started empty and nobody ran the opt-in steps of
db/migrations/tenant_rls, so Tank connected as the database owner and no tenant table had
row-level security. Zin.Zan's channel routes refuse to run without it (503 "not configured").

With TANK_DB_ROLES=on (the servers' compose file sets it) Tank, on every start:
  1. through TANK_ADMIN_DATABASE_URL (the BYPASSRLS admin login, TANK_RLS_ADMIN_ROLE), creates
     or updates the tenant login named in DATABASE_URL: LOGIN, never superuser or BYPASSRLS,
     member of no role that is;
  2. applies tank/schema.sql through the admin login (as before);
  3. switches row-level security on and forces it on every table with a tenant_id in Tank's
     own schemas (the same SQL as db/migrations/tenant_rls/<schema>.sql; a test keeps the two
     equal), including on a fresh database, and grants the tenant login what Tank uses.
Every step is idempotent. Passwords are never logged.
"""
from __future__ import annotations

import os
import re
from urllib.parse import unquote, urlsplit

# Tank's own schemas (tank/schema.sql creates all three). Room schemas belong to their rooms.
TENANT_SCHEMAS = ("tank", "base", "agent_tank")
ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
MIN_PASSWORD = 24

_RLS_TEMPLATE = """BEGIN;
DO $rls$
DECLARE
    target record;
    policy_name text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = '{schema}') THEN
        RAISE EXCEPTION 'Required schema {schema} does not exist';
    END IF;
    FOR target IN
        SELECT c.oid, c.relname, a.atttypid
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = '{schema}' AND c.relkind IN ('r', 'p')
          AND a.attname = 'tenant_id' AND NOT a.attisdropped
    LOOP
        IF target.atttypid <> 'uuid'::regtype THEN
            RAISE EXCEPTION 'Unsupported tenant_id type on {schema}.%', target.relname;
        END IF;
        EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', '{schema}', target.relname);
        EXECUTE format('ALTER TABLE %I.%I FORCE ROW LEVEL SECURITY', '{schema}', target.relname);
        -- Restrictive boundary prevents another permissive policy widening access.
        FOREACH policy_name IN ARRAY ARRAY['tenant_access', 'tenant_boundary'] LOOP
            IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = target.oid AND polname = policy_name) THEN
                EXECUTE format($policy$CREATE POLICY %I ON %I.%I AS %s FOR ALL TO PUBLIC
                    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
                    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)$policy$,
                    policy_name, '{schema}', target.relname,
                    CASE WHEN policy_name = 'tenant_boundary' THEN 'RESTRICTIVE' ELSE 'PERMISSIVE' END);
            ELSE
                EXECUTE format($policy$ALTER POLICY %I ON %I.%I
                    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
                    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)$policy$,
                    policy_name, '{schema}', target.relname);
            END IF;
        END LOOP;
    END LOOP;
{extra}END
$rls$;
COMMIT;
"""
_TANK_EXTRA = """    IF to_regprocedure('tank.install_exchange_tables()') IS NOT NULL THEN
        PERFORM tank.install_exchange_tables();
    END IF;
"""

# Tank's replay wall for signed user assertions (command_tools/_user_assertion.PostgresNonces
# with product "tank"). It runs its DDL through the tenant login, so the table is made here,
# owned by that login, and the login may create in agent_tank (Tank's own memory schema).
_NONCES = """CREATE TABLE IF NOT EXISTS agent_tank.user_assertion_nonces (
    tenant_id uuid NOT NULL, nonce_hash text NOT NULL, expires_at timestamptz NOT NULL,
    PRIMARY KEY(nonce_hash))"""


def enabled(env=os.environ) -> bool:
    return env.get("TANK_DB_ROLES", "").strip().lower() in ("on", "true", "1")


def rls_sql(schema: str) -> str:
    """The tenant RLS migration of one of Tank's schemas (db/migrations/tenant_rls, no header)."""
    if schema not in TENANT_SCHEMAS:
        raise ValueError("not one of Tank's schemas")
    return _RLS_TEMPLATE.format(schema=schema, extra=_TANK_EXTRA if schema == "tank" else "")


def tenant_login(database_url: str) -> tuple[str, str]:
    """(role, password) of DATABASE_URL. Raises without echoing either."""
    parts = urlsplit(database_url)
    role = unquote(parts.username or "")
    credential = unquote(parts.password or "")
    if ROLE.fullmatch(role) is None:
        raise RuntimeError("DATABASE_URL must name a plain lowercase tenant login")
    if len(credential) < MIN_PASSWORD or "\x00" in credential:
        raise RuntimeError("DATABASE_URL's tenant login has no usable password")
    return role, credential


async def ensure_tenant_login(admin, database_url: str) -> str:
    """Create or update Tank's tenant login through the admin connection. Returns its name."""
    role, credential = tenant_login(database_url)
    admin_role = await admin.fetchval("SELECT current_user")
    if role == admin_role:
        raise RuntimeError("DATABASE_URL and TANK_ADMIN_DATABASE_URL must be different logins")
    exists = await admin.fetchval("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=$1)", role)
    statement = await admin.fetchval(
        "SELECT format('%s ROLE %I WITH LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE "
        "NOREPLICATION PASSWORD %L', $1::text, $2::text, $3::text)",
        "ALTER" if exists else "CREATE", role, credential)
    try:
        await admin.execute(statement)
    except Exception:
        raise RuntimeError("could not create or update Tank's tenant database login") from None
    # A login that may become a bypassing role would make the row-level security decorative.
    escalates = await admin.fetchval("""SELECT EXISTS (SELECT 1 FROM pg_roles r
        WHERE pg_has_role($1, r.oid, 'MEMBER') AND r.rolname <> $1
          AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole))""", role)
    if escalates:
        raise RuntimeError("Tank's tenant database login is a member of a bypassing role")
    await admin.execute(await admin.fetchval(
        "SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), $1::text)", role))
    return role


async def apply_tenant_rls(admin, tenant_role: str) -> list[str]:
    """Force row-level security on Tank's tenant tables and grant the tenant login. Idempotent."""
    if ROLE.fullmatch(tenant_role) is None:
        raise RuntimeError("tenant role name refused")
    admin_role = await admin.fetchval("SELECT current_user")
    present = [s for s in TENANT_SCHEMAS
               if await admin.fetchval("SELECT EXISTS(SELECT 1 FROM pg_namespace WHERE nspname=$1)", s)]
    if "agent_tank" in present:
        await admin.execute(_NONCES)
    # Twice, as the restore drill does: the first pass of tank's migration installs the data
    # exchange tables (tank.install_exchange_tables), which the second pass then covers.
    for _ in range(2):
        for schema in present:
            await admin.execute(rls_sql(schema))
    if "agent_tank" in present:
        # The policy command_tools/_user_assertion.py would add, so its setup has nothing to do.
        await admin.execute("""DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='agent_tank'
                AND tablename='user_assertion_nonces' AND policyname='user_assertion_tenant') THEN
                CREATE POLICY user_assertion_tenant ON agent_tank.user_assertion_nonces
                    USING (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)
                    WITH CHECK (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid);
            END IF; END $$""")
    grants = (
        "GRANT USAGE ON SCHEMA %1$I TO %2$I",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %1$I TO %2$I",
        "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %1$I TO %2$I",
        "GRANT EXECUTE ON ALL ROUTINES IN SCHEMA %1$I TO %2$I",
        # Tables a later schema.sql run adds (made by the admin login) are granted too.
        "ALTER DEFAULT PRIVILEGES FOR ROLE %3$I IN SCHEMA %1$I GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %2$I",
        "ALTER DEFAULT PRIVILEGES FOR ROLE %3$I IN SCHEMA %1$I GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO %2$I",
    )
    for schema in present:
        for template in grants:
            await admin.execute(await admin.fetchval("SELECT format($1::text, $2::text, $3::text, $4::text)",
                                                     template, schema, tenant_role, admin_role))
    if "agent_tank" in present:
        await admin.execute(await admin.fetchval(
            "SELECT format('GRANT CREATE ON SCHEMA agent_tank TO %1$I; "
            "ALTER TABLE agent_tank.user_assertion_nonces OWNER TO %1$I', $1::text)", tenant_role))
    return present


async def unprotected(admin) -> list[str]:
    """Tenant tables of Tank's schemas without forced RLS and a restrictive policy (names only)."""
    rows = await admin.fetch("""SELECT DISTINCT n.nspname||'.'||c.relname AS name
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_attribute a ON a.attrelid=c.oid
        WHERE n.nspname = ANY($1::text[]) AND c.relkind IN ('r','p')
          AND a.attname='tenant_id' AND NOT a.attisdropped
          AND NOT (c.relrowsecurity AND c.relforcerowsecurity
                   AND EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid AND NOT p.polpermissive))
        ORDER BY 1""", list(TENANT_SCHEMAS))
    return [r["name"] for r in rows]
