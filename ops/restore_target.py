"""Restore one encrypted backup into any PostgreSQL 16/17 URL and prove it.

Provider-neutral: Neon, a Hetzner-hosted Postgres or any other server reached by
TARGET_DATABASE_URL. The restoring login must be superuser or BYPASSRLS with
CREATEROLE (the account Tank uses as TANK_ADMIN_DATABASE_URL), because row
counts and the tenant checks must see every row under forced row-level security.

Order: preflight (nothing written) -> download and verify the manifest -> decrypt
with age -> count rows inside the dump -> pg_restore in one transaction -> row
counts equal the dump -> tank/schema.sql -> tenant RLS migrations -> tank/schema.sql
again (Tank's own start order) must change nothing -> RLS forced on every tenant
table -> tenant role grants -> tests/tenant_rls/test_restored_copy.py against the
target -> Qdrant snapshots, verified against a disposable local Qdrant.

Never printed: URLs, passwords, keys, SQL errors, row values or tenant identifiers.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, quote, unquote, urlsplit
import uuid

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'jobs/train'))
from r2_archive import PLATFORM_TENANT, Storage, restore_archive

SAFE_ENV = {k: os.environ[k] for k in ('PATH', 'LANG', 'LC_ALL') if k in os.environ}
SCHEMA_SQL = ROOT / 'tank/schema.sql'
RLS_DIR = ROOT / 'db/migrations/tenant_rls'
AUDIT_SCHEMA = 'restore_audit'
SYSTEM_SCHEMAS = "('pg_catalog','information_schema','pg_toast')"
MIN_SERVER = 160000
DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
TARGET_NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
ROLE = re.compile(r'^[a-z_][a-z0-9_]{0,62}$')
MANIFEST = re.compile(
    r'^(?P<date>\d{4}-\d{2}-\d{2})/(?P<time>\d{6})-(?P<run>[a-f0-9]{32})/'
    r'(?P<label>database\.dump\.age|qdrant/(?P<collection>[A-Za-z0-9][A-Za-z0-9_.-]*)\.snapshot\.age)'
    r'/manifest\.json$')
IDENT = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)'
COPY_LINE = re.compile(rf'^COPY ({IDENT}\.{IDENT}) (?:\(.*\) )?FROM stdin;$')
TENANT_TABLES = f"""SELECT coalesce(json_agg(x ORDER BY x), '[]') FROM (
  SELECT DISTINCT quote_ident(n.nspname)||'.'||quote_ident(c.relname) AS x
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  JOIN pg_attribute a ON a.attrelid=c.oid
  WHERE a.attname='tenant_id' AND NOT a.attisdropped AND c.relkind IN ('r','p')
  AND n.nspname NOT IN {SYSTEM_SCHEMAS}) t"""


class RestoreError(RuntimeError):
    """Safe to show: never carries a URL, credential, SQL text or row value."""


# ---------- configuration (names only reach logs) ----------

def _loopback(host: str) -> bool:
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def target_environment(url: str) -> dict[str, str]:
    """libpq settings from TARGET_DATABASE_URL. Passwords travel by environment, not argv."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {'postgres', 'postgresql'} or not parsed.hostname or not parsed.username:
            raise ValueError
        database = unquote(parsed.path[1:]) if parsed.path.startswith('/') else ''
        if not database or '/' in database or parsed.fragment:
            raise ValueError
        port = parsed.port or 5432
        options = dict(parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=bool(parsed.query)))
    except ValueError:
        raise RestoreError('TARGET_DATABASE_URL is missing or not a PostgreSQL URL') from None
    allowed = {'sslmode', 'channel_binding', 'options', 'sslrootcert'}
    if set(options) - allowed:
        raise RestoreError('TARGET_DATABASE_URL has unsupported options; allowed: ' + ', '.join(sorted(allowed)))
    local = _loopback(parsed.hostname)
    mode = options.get('sslmode', 'prefer' if local else 'verify-full')
    if not local and mode not in {'require', 'verify-ca', 'verify-full'}:
        raise RestoreError('A remote target needs sslmode require, verify-ca or verify-full')
    env = {**SAFE_ENV, 'PGHOST': parsed.hostname, 'PGPORT': str(port),
           'PGUSER': unquote(parsed.username), 'PGPASSWORD': unquote(parsed.password or ''),
           'PGDATABASE': database, 'PGSSLMODE': mode, 'PGCONNECT_TIMEOUT': '30',
           'PGAPPNAME': 'tervory-restore'}
    if mode == 'verify-full' and 'sslrootcert' not in options and not local:
        env['PGSSLROOTCERT'] = 'system'
    for key, name in (('channel_binding', 'PGCHANNELBINDING'), ('options', 'PGOPTIONS'), ('sslrootcert', 'PGSSLROOTCERT')):
        if key in options:
            env[name] = options[key]
    return env


def qdrant_target(url: str, api_key: str) -> tuple[str, dict[str, str]]:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise RestoreError('Qdrant URL is invalid') from None
    if (not parsed.hostname or parsed.path not in ('', '/') or parsed.query or parsed.fragment
            or parsed.username or parsed.password):
        raise RestoreError('Qdrant URL is invalid')
    if parsed.scheme != 'https' and not (parsed.scheme == 'http' and _loopback(parsed.hostname)):
        raise RestoreError('Qdrant URL must be https (http only on loopback)')
    host = f'[{parsed.hostname}]' if ':' in parsed.hostname else parsed.hostname
    base = f'{parsed.scheme}://{host}' + (f':{port}' if port else '')
    if api_key and any(ord(c) < 33 or ord(c) > 126 for c in api_key):
        raise RestoreError('Qdrant API key is invalid')
    return base, ({'api-key': api_key} if api_key else {})


# ---------- backup catalogue ----------

def catalogue(rows: list[dict], prefix: str, pattern: re.Pattern = MANIFEST) -> list[dict]:
    """Completed archives (manifest present) with the size of their encrypted parts."""
    sizes: dict[str, int] = {}
    manifests = []
    for row in rows:
        key = row['key']
        if not key.startswith(prefix):
            raise RestoreError('Archive listing crossed the regional prefix')
        name = key[len(prefix):]
        match = pattern.fullmatch(name)
        if match:
            manifests.append((name, match))
        folder, _, leaf = name.rpartition('/')
        if leaf.startswith('part-'):
            sizes[folder + '/'] = sizes.get(folder + '/', 0) + int(row.get('size_bytes', 0))
    entries = []
    for name, match in manifests:
        folder = name.removesuffix('manifest.json')
        entries.append({'name': name, 'date': match['date'], 'stamp': f"{match['date']}/{match['time']}",
                        'label': match['label'], 'collection': match.groupdict().get('collection'),
                        'size_bytes': sizes.get(folder, 0)})
    return sorted(entries, key=lambda e: (e['stamp'], e['name']))


def choose(entries: list[dict], backup: str) -> dict[str, dict]:
    """Newest database dump on the date (or overall), plus that date's newest snapshot per collection."""
    if backup != 'latest' and not DATE.fullmatch(backup):
        raise RestoreError('backup must be "latest" or a date like 2026-11-08')
    databases = [e for e in entries if e['label'] == 'database.dump.age' and backup in ('latest', e['date'])]
    if not databases:
        raise RestoreError('No completed encrypted Postgres backup for ' + backup)
    database = databases[-1]
    selected = {'database.dump.age': database}
    for entry in entries:
        if entry['collection'] and entry['date'] == database['date']:
            selected[entry['label']] = entry  # sorted ascending, so the newest wins
    return selected


# ---------- target database ----------

def _run(args: list[str], env: dict[str, str], *, data: bytes | None = None, what: str,
         timeout: int = 6 * 3600) -> bytes:
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env, timeout=timeout)
    if result.returncode:
        # Only file:line locations from psql; never message text, which can quote row values.
        where = sorted(set(re.findall(rb'psql:([A-Za-z0-9_./<>-]+:\d+): ERROR', result.stderr)))
        suffix = (' at ' + ', '.join(w.decode() for w in where[:3])) if where else ''
        raise RestoreError(f'{what} failed (exit {result.returncode}){suffix}')
    return result.stdout


class Target:
    """psql against the target. Same .sql() shape as the restore drill's Sandbox."""
    def __init__(self, env: dict[str, str]):
        self.env = env

    def sql(self, sql: str, database: str | None = None) -> str:
        return _run(['psql', '-XAt', '-v', 'ON_ERROR_STOP=1', '-f', '-'], self.env,
                    data=sql.encode(), what='Target query').decode().strip()

    def file(self, path: Path, what: str, *, single: bool = True) -> None:
        # Same as Tank's start: the whole file commits or nothing does. Files with their
        # own BEGIN/COMMIT (the RLS migrations) run as written.
        _run(['psql', '-Xq', '-v', 'ON_ERROR_STOP=1', *(['--single-transaction'] if single else []),
              '-f', str(path)], self.env, what=what)


def match_client(env: dict[str, str], major: int) -> dict[str, str]:
    """Use pg_restore/psql of the server's own major when installed: a newer pg_restore
    sends settings an older server rejects (17 sends transaction_timeout to 16)."""
    bindir = Path(f'/usr/lib/postgresql/{major}/bin')
    if (bindir / 'pg_restore').is_file():
        return {**env, 'PATH': f"{bindir}:{env.get('PATH', '')}"}
    return env


def server_facts(target: Target) -> dict:
    row = json.loads(target.sql("""SELECT json_build_object(
        'version', current_setting('server_version_num')::int,
        'superuser', r.rolsuper, 'bypassrls', r.rolbypassrls, 'createrole', r.rolcreaterole)
        FROM pg_roles r WHERE r.rolname = current_user"""))
    return row


def user_objects(target: Target) -> int:
    return int(target.sql(f"""SELECT
      (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname NOT IN {SYSTEM_SCHEMAS} AND n.nspname NOT LIKE 'pg_temp%'
        AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname <> '{AUDIT_SCHEMA}'
        AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=c.oid AND d.deptype='e'))
      + (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname NOT IN {SYSTEM_SCHEMAS} AND n.nspname <> '{AUDIT_SCHEMA}'
        AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=p.oid AND d.deptype='e'))
      + (SELECT count(*) FROM pg_namespace n WHERE n.nspname NOT IN {SYSTEM_SCHEMAS}
        AND n.nspname NOT LIKE 'pg_%' AND n.nspname NOT IN ('public','{AUDIT_SCHEMA}'))"""))


def clear_target(target: Target) -> None:
    """Explicit replace only: drop every user schema (except the audit trail) and public's objects."""
    target.sql(f"""DO $clear$
DECLARE s record; o record;
BEGIN
  FOR s IN SELECT nspname FROM pg_namespace WHERE nspname NOT IN {SYSTEM_SCHEMAS}
      AND nspname NOT LIKE 'pg_%' AND nspname NOT IN ('public','{AUDIT_SCHEMA}') LOOP
    EXECUTE format('DROP SCHEMA %I CASCADE', s.nspname);
  END LOOP;
  FOR o IN SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','S','f')
      AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=c.oid AND d.deptype IN ('e','a','i')) LOOP
    EXECUTE format(CASE o.relkind WHEN 'v' THEN 'DROP VIEW IF EXISTS public.%I CASCADE'
      WHEN 'm' THEN 'DROP MATERIALIZED VIEW IF EXISTS public.%I CASCADE'
      WHEN 'S' THEN 'DROP SEQUENCE IF EXISTS public.%I CASCADE'
      WHEN 'f' THEN 'DROP FOREIGN TABLE IF EXISTS public.%I CASCADE'
      ELSE 'DROP TABLE IF EXISTS public.%I CASCADE' END, o.relname);
  END LOOP;
  FOR o IN SELECT p.oid::regprocedure AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
      WHERE n.nspname='public' AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=p.oid AND d.deptype='e') LOOP
    EXECUTE format('DROP ROUTINE IF EXISTS %s CASCADE', o.sig);
  END LOOP;
  FOR o IN SELECT t.typname, t.typtype FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
      LEFT JOIN pg_class r ON r.oid=t.typrelid
      WHERE n.nspname='public' AND (t.typtype IN ('e','d','r') OR (t.typtype='c' AND r.relkind='c'))
      AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=t.oid AND d.deptype='e') LOOP
    EXECUTE format(CASE o.typtype WHEN 'd' THEN 'DROP DOMAIN IF EXISTS public.%I CASCADE'
      ELSE 'DROP TYPE IF EXISTS public.%I CASCADE' END, o.typname);
  END LOOP;
END
$clear$;""")


def dump_counts(dump: Path, env: dict[str, str] | None = None) -> dict[str, int]:
    """Rows per table read from the dump's own COPY sections. Lines are counted, never kept."""
    tools = {k: v for k, v in (env or SAFE_ENV).items() if k in SAFE_ENV or k == 'PATH'}
    process = subprocess.Popen(['pg_restore', '--data-only', '--file=-', str(dump)],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=tools)
    counts: dict[str, int] = {}
    current = None
    assert process.stdout is not None
    for line in process.stdout:
        if current is None:
            if line.startswith(b'COPY '):
                match = COPY_LINE.fullmatch(line.rstrip(b'\n').decode('utf-8', 'replace'))
                if match is None:
                    process.kill()
                    raise RestoreError('Unrecognised COPY section in the dump')
                current = match[1]
                counts[current] = counts.get(current, 0)
        elif line == b'\\.\n':
            current = None
        else:
            counts[current] += 1
    if process.wait() or current is not None:
        raise RestoreError('Reading table rows from the dump failed')
    return counts


def table_counts(target: Target, relations: list[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for start in range(0, len(relations), 200):
        chunk = relations[start:start + 200]
        for relation in chunk:
            if re.fullmatch(rf'{IDENT}\.{IDENT}', relation) is None:
                raise RestoreError('Unsafe relation name')
        query = ' UNION ALL '.join(f'SELECT {i}, count(*) FROM ONLY {r}' for i, r in enumerate(chunk))
        for line in target.sql(query).splitlines():
            index, count = line.split('|')
            result[chunk[int(index)]] = int(count)
    return result


def tenant_tables(target: Target) -> list[str]:
    return json.loads(target.sql(TENANT_TABLES))


def all_tables(target: Target) -> list[str]:
    return json.loads(target.sql(f"""SELECT coalesce(json_agg(quote_ident(n.nspname)||'.'||quote_ident(c.relname)
        ORDER BY 1), '[]') FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind='r' AND n.nspname NOT IN {SYSTEM_SCHEMAS} AND n.nspname <> '{AUDIT_SCHEMA}'
        AND n.nspname NOT LIKE 'pg_%'"""))


def fingerprint(target: Target) -> str:
    return target.sql(f"""SELECT md5(coalesce(string_agg(x, E'\\n' ORDER BY x), '')) FROM (
      SELECT format('col %s.%s.%s %s %s %s', table_schema, table_name, column_name, data_type,
             is_nullable, coalesce(column_default, '')) AS x
        FROM information_schema.columns WHERE table_schema NOT IN {SYSTEM_SCHEMAS}
      UNION ALL SELECT format('idx %s.%s %s', schemaname, indexname, indexdef)
        FROM pg_indexes WHERE schemaname NOT IN {SYSTEM_SCHEMAS}
      UNION ALL SELECT format('con %s %s %s', conrelid::regclass, conname, pg_get_constraintdef(c.oid))
        FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace WHERE n.nspname NOT IN {SYSTEM_SCHEMAS}
      UNION ALL SELECT format('pol %s %s %s %s', polrelid::regclass, polname, polpermissive,
             coalesce(pg_get_expr(polqual, polrelid), '')) FROM pg_policy
      UNION ALL SELECT format('rls %s %s %s', c.oid::regclass, c.relrowsecurity, c.relforcerowsecurity)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN ('r','p') AND n.nspname NOT IN {SYSTEM_SCHEMAS}
      UNION ALL SELECT format('fn %s %s', p.oid::regprocedure, md5(p.prosrc))
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname NOT IN {SYSTEM_SCHEMAS}
      UNION ALL SELECT format('trg %s %s %s', tgrelid::regclass, tgname, tgenabled)
        FROM pg_trigger WHERE NOT tgisinternal) s""")


def apply_rls(target: Target) -> tuple[list[str], list[str]]:
    """Each migration guards its own schema; a schema the restored database lacks has no tables to protect."""
    schemas = set(json.loads(target.sql("SELECT coalesce(json_agg(nspname), '[]') FROM pg_namespace")))
    applied, absent = [], []
    for path in sorted(RLS_DIR.glob('*.sql')):
        if path.stem not in schemas:
            absent.append(path.stem)
            continue
        target.file(path, f'RLS migration {path.name}', single=False)
        applied.append(path.stem)
    return applied, absent


def rls_gaps(target: Target) -> list[str]:
    return json.loads(target.sql(f"""SELECT coalesce(json_agg(x ORDER BY x), '[]') FROM (
      SELECT DISTINCT quote_ident(n.nspname)||'.'||quote_ident(c.relname) AS x
      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      JOIN pg_attribute a ON a.attrelid=c.oid
      WHERE a.attname='tenant_id' AND NOT a.attisdropped AND c.relkind IN ('r','p')
      AND n.nspname NOT IN {SYSTEM_SCHEMAS}
      AND NOT (c.relrowsecurity AND c.relforcerowsecurity
               AND EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid AND NOT p.polpermissive))) t"""))


def ensure_tenant_role(target: Target, role: str) -> dict:
    """Tank's DATABASE_URL login: never superuser or BYPASSRLS. Created NOLOGIN when missing."""
    if ROLE.fullmatch(role) is None:
        raise RestoreError('tenant role name is invalid')
    state = target.sql(f"SELECT json_build_object('super', rolsuper, 'bypass', rolbypassrls, 'login', rolcanlogin) "
                       f"FROM pg_roles WHERE rolname='{role}'")
    created = not state
    if created:
        target.sql(f'CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION')
        login = False
    else:
        facts = json.loads(state)
        if facts['super'] or facts['bypass']:
            raise RestoreError(f'Role {role} bypasses row-level security; Tank tenant traffic needs a role without it')
        login = facts['login']
    schemas = json.loads(target.sql(f"""SELECT coalesce(json_agg(nspname ORDER BY nspname), '[]') FROM pg_namespace
        WHERE nspname NOT IN {SYSTEM_SCHEMAS} AND nspname NOT LIKE 'pg_%' AND nspname <> '{AUDIT_SCHEMA}'"""))
    statements = []
    for schema in schemas:
        s = '"' + schema.replace('"', '""') + '"'
        statements += [f'GRANT USAGE ON SCHEMA {s} TO {role}',
                       f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {s} TO {role}',
                       f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {s} TO {role}',
                       f'GRANT EXECUTE ON ALL ROUTINES IN SCHEMA {s} TO {role}',
                       f'ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}',
                       f'ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {role}']
    if statements:
        target.sql('BEGIN;\n' + ';\n'.join(statements) + ';\nCOMMIT;')
    return {'name': role, 'created': created, 'can_login': login, 'schemas_granted': len(schemas)}


def mark_run(target: Target, run: str, backup: str, phase: str) -> None:
    if re.fullmatch(r'[a-f0-9]{32}', run) is None or MANIFEST.fullmatch(backup) is None:
        raise RestoreError('Invalid restore marker')
    target.sql(f"""CREATE SCHEMA IF NOT EXISTS {AUDIT_SCHEMA};
      REVOKE ALL ON SCHEMA {AUDIT_SCHEMA} FROM PUBLIC;
      CREATE TABLE IF NOT EXISTS {AUDIT_SCHEMA}.runs (run_id text PRIMARY KEY, backup text NOT NULL,
        phase text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
      INSERT INTO {AUDIT_SCHEMA}.runs (run_id, backup, phase) VALUES ('{run}', '{backup}', '{phase}')
        ON CONFLICT (run_id) DO UPDATE SET phase=excluded.phase, updated_at=now();""")


def junit_failures(report: Path) -> tuple[int, list[str]]:
    if not report.exists():
        return 0, ['tests/tenant_rls (missing test report)']
    text = report.read_text(encoding='utf-8')
    cases = re.findall(r'<testcase\b([^>]*?)(?:/>|>(.*?)</testcase>)', text, re.S)
    failures = []
    for attrs, body in cases:
        if re.search(r'<(failure|error|skipped)\b', body or ''):
            name = re.search(r'\bname="([^"]*)"', attrs)
            failures.append(name.group(1) if name else 'unnamed test')
    if not cases:
        failures.append('tests/tenant_rls (no restored-copy tests executed)')
    return len(cases) - len(failures), failures


def isolation_tests(target: Target, run: str, folder: Path) -> tuple[int, list[str]]:
    report = folder / 'isolation.xml'
    env = {**target.env, 'RESTORE_TARGET_RUN': run, 'PYTHONPATH': str(ROOT)}
    result = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
                             'tests/tenant_rls/test_restored_copy.py', '--tb=no', f'--junitxml={report}'],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=6 * 3600)
    passed, failures = junit_failures(report)
    if result.returncode and not failures:
        failures.append('tests/tenant_rls/test_restored_copy.py (collection or runner failure)')
    return passed, failures


# ---------- Qdrant ----------

class Qdrant:
    def __init__(self, base: str, headers: dict[str, str]):
        self.base, self.headers = base, headers

    def request(self, method: str, path: str, *, allow: tuple[int, ...] = (), **kwargs) -> httpx.Response:
        try:
            with httpx.Client(base_url=self.base, headers=self.headers, trust_env=False,
                              timeout=3600, follow_redirects=False) as client:
                response = client.request(method, path, **kwargs)
        except httpx.HTTPError:
            raise RestoreError('Qdrant is unreachable') from None
        if response.status_code >= 400 and response.status_code not in allow:
            raise RestoreError(f'Qdrant HTTP {response.status_code}')
        return response

    def points(self, collection: str) -> int | None:
        name = quote(collection, safe='')
        if self.request('GET', f'/collections/{name}', allow=(404,)).status_code == 404:
            return None
        body = self.request('POST', f'/collections/{name}/points/count', json={'exact': True}).json()
        return int(body['result']['count'])

    def upload(self, collection: str, snapshot: Path) -> None:
        with snapshot.open('rb') as handle:
            self.request('POST', f'/collections/{quote(collection, safe="")}/snapshots/upload?priority=snapshot&wait=true',
                         files={'snapshot': ('restore.snapshot', handle, 'application/octet-stream')})


# ---------- the restore ----------

def decrypt(source: Path, destination: Path, identity: Path) -> None:
    # age reads the identity file; Python never opens, copies or logs it.
    _run(['age', '--decrypt', '--identity', str(identity), '--output', str(destination), str(source)],
         SAFE_ENV, what='Decrypting with BACKUP_AGE_KEY')
    destination.chmod(0o600)


def za_store(store) -> bool:
    """ZA's own backups (r2-backup-za): the ZA Zenas bucket, under its public platform prefix."""
    return store.region == 'za' and store.owner == 'zenas'


async def list_backups(store) -> list[dict]:
    public = za_store(store)
    prefix = store._prefix(PLATFORM_TENANT, 'backups', public=public)
    return catalogue(await store.objects(PLATFORM_TENANT, 'backups', public=public), prefix)


IDENTITY_MANIFEST = re.compile(
    r'^(?P<date>\d{4}-\d{2}-\d{2})/(?P<time>\d{6})-[a-f0-9]{32}/'
    r'(?P<label>identity/database\.dump\.age)/manifest\.json$')


async def identity_backups(store) -> list[dict]:
    if store.region != 'us-east' or store.owner != 'zenas':
        raise RestoreError('Identity restore requires the us-east identity backup bucket')
    prefix = store._prefix(PLATFORM_TENANT, 'backups', public=True)
    return catalogue(await store.objects(PLATFORM_TENANT, 'backups', public=True), prefix, IDENTITY_MANIFEST)


def identity_environment(identity_url: str, tank_url: str) -> dict[str, str]:
    env = target_environment(identity_url)
    if env['PGDATABASE'] == target_environment(tank_url)['PGDATABASE']:
        raise RestoreError('Identity and Tank require distinct database names')
    return env


async def restore_identity(store, backup: str, env: dict[str, str], identity: Path) -> dict:
    if backup != 'latest' and not DATE.fullmatch(backup):
        raise RestoreError('Invalid identity backup date')
    entries = [e for e in await identity_backups(store) if backup in ('latest', e['date'])]
    if not entries:
        raise RestoreError('No completed identity backup for ' + backup)
    entry = entries[-1]
    target = Target(env)
    version = server_facts(target)['version']
    if version < MIN_SERVER or user_objects(target):
        raise RestoreError('Identity restore requires an empty PostgreSQL 16 or newer database')
    env = match_client(env, version // 10000)
    with tempfile.TemporaryDirectory(prefix='restore-identity-') as directory:
        encrypted = Path(directory) / 'identity.age'
        dump = Path(directory) / 'identity.dump'
        await restore_archive(store, entry['name'], encrypted, 'backups', tenant_id=PLATFORM_TENANT, public=True)
        decrypt(encrypted, dump, identity)
        expected = dump_counts(dump, env)
        if not expected:
            raise RestoreError('Identity dump contains no table data sections')
        _run(['pg_restore', '--exit-on-error', '--single-transaction', '--no-owner', '--no-privileges',
              '--dbname', env['PGDATABASE'], str(dump)], env, what='Restoring identity database')
        if table_counts(Target(env), sorted(expected)) != expected:
            raise RestoreError('Identity row counts differ from the backup')
    return {'identity_archive': entry['name'], 'tables': len(expected), 'rows': sum(expected.values())}


async def restore(*, store, backup: str, target_name: str, target_url: str, identity: Path,
                  tenant_role: str, replace: bool = False, qdrant_url: str = '', qdrant_key: str = '',
                  qdrant_verify_url: str = '', skip_qdrant: bool = False) -> dict:
    started = time.monotonic()
    phases: dict[str, float] = {}
    mark = time.monotonic()

    def phase(name: str) -> None:
        nonlocal mark
        phases[name] = round(time.monotonic() - mark, 3)
        mark = time.monotonic()

    if TARGET_NAME.fullmatch(target_name) is None:
        raise RestoreError('target name must be lowercase letters, digits and hyphens')
    if not (store.region == 'us-east' and store.owner == 'uploads') and not za_store(store):
        raise RestoreError('Restore reads the us-east UPLOADS backups or ZA\'s own backups only')
    env = target_environment(target_url)
    target = Target(env)
    entries = await list_backups(store)
    selected = choose(entries, backup)
    snapshots = {label: e for label, e in selected.items() if e['collection']}
    qdrant = verify = None
    if snapshots and not skip_qdrant:
        if not qdrant_url or not qdrant_verify_url:
            raise RestoreError('Backup holds Qdrant snapshots: set RESTORE_QDRANT_URL (or choose qdrant=skip)')
        qdrant = Qdrant(*qdrant_target(qdrant_url, qdrant_key))
        verify_base, _ = qdrant_target(qdrant_verify_url, '')
        if not _loopback(urlsplit(verify_base).hostname or ''):
            raise RestoreError('The verification Qdrant must be a disposable loopback instance')
        verify = Qdrant(verify_base, {})

    # Preflight: nothing is written before every check passes.
    facts = server_facts(target)
    if facts['version'] < MIN_SERVER:
        raise RestoreError('Target must run PostgreSQL 16 or newer')
    env = match_client(env, facts['version'] // 10000)
    target = Target(env)
    if not (facts['superuser'] or (facts['bypassrls'] and facts['createrole'])):
        raise RestoreError('Target login must be superuser, or BYPASSRLS with CREATEROLE (Tank admin login)')
    existing = user_objects(target)
    if existing and not replace:
        raise RestoreError(f'Target database is not empty ({existing} objects); rerun with replace to overwrite')
    for label, entry in snapshots.items():
        if qdrant is not None:
            points = qdrant.points(entry['collection'])
            if points and not replace:
                raise RestoreError(f'Target Qdrant collection {entry["collection"]} is not empty; rerun with replace')
            if verify.points(entry['collection']) is not None:
                raise RestoreError('The verification Qdrant must start empty')
    phase('preflight')

    run = uuid.uuid4().hex
    report = {'target': target_name, 'backup': backup, 'run': run, 'ok': False,
              'postgres_server_version': facts['version'],
              'archives': {label: {'name': e['name'], 'size_bytes': e['size_bytes']} for label, e in selected.items()},
              'replaced_existing_objects': existing if replace else 0}
    with tempfile.TemporaryDirectory(prefix='restore-target-') as directory:
        folder = Path(directory)
        database = selected['database.dump.age']
        await restore_archive(store, database['name'], folder / 'database.age', 'backups',
                              tenant_id=PLATFORM_TENANT, public=za_store(store))
        phase('download_and_verify_manifest')
        plain = folder / 'database.dump'
        try:
            decrypt(folder / 'database.age', plain, identity)
            (folder / 'database.age').unlink()
            phase('decrypt')
            expected = dump_counts(plain, env)
            phase('count_dump_rows')
            if replace and existing:
                clear_target(target)
                if user_objects(target):
                    raise RestoreError('Target still holds objects this login cannot remove')
            _run(['pg_restore', '--exit-on-error', '--single-transaction', '--no-owner', '--no-privileges',
                  '--dbname', env['PGDATABASE'], str(plain)], env, what='pg_restore')
            phase('pg_restore')
        finally:
            plain.unlink(missing_ok=True)
        mark_run(target, run, database['name'], 'restored')
        restored = table_counts(target, sorted(expected))
        mismatched = sorted(r for r in expected if restored.get(r) != expected[r])
        report['tables'] = {'count': len(expected), 'rows': sum(expected.values()),
                            'mismatched': mismatched}
        if mismatched:
            raise RestoreError('Row counts differ from the backup for: ' + ', '.join(mismatched[:20]))
        phase('row_counts')
        target.file(SCHEMA_SQL, 'tank/schema.sql')
        after_schema = table_counts(target, sorted(expected))
        shrunk = sorted(r for r in expected if after_schema[r] < expected[r])
        if shrunk:
            raise RestoreError('tank/schema.sql removed restored rows from: ' + ', '.join(shrunk[:20]))
        report['schema_sql_added_rows'] = {r: after_schema[r] - expected[r]
                                           for r in sorted(expected) if after_schema[r] != expected[r]}
        applied, absent = apply_rls(target)
        before_second = (fingerprint(target), table_counts(target, all_tables(target)))
        target.file(SCHEMA_SQL, 'tank/schema.sql (second pass)')
        after_second = (fingerprint(target), table_counts(target, all_tables(target)))
        report['migrations'] = {'schema_sql_clean': before_second == after_second,
                                'rls_applied': applied, 'rls_schema_absent': absent}
        if before_second != after_second:
            raise RestoreError('tank/schema.sql is not clean: a second pass changed the database')
        phase('schema_and_rls_migrations')
        gaps = rls_gaps(target)
        tenants = tenant_tables(target)
        report['rls'] = {'tenant_tables': len(tenants), 'not_forced': gaps}
        if gaps:
            raise RestoreError('Row-level security is not forced on: ' + ', '.join(gaps[:20]))
        report['tenant_role'] = ensure_tenant_role(target, tenant_role)
        mark_run(target, run, database['name'], 'verifying')
        passed, failures = isolation_tests(target, run, folder)
        report['isolation'] = {'passed': passed, 'failures': failures}
        if failures or passed != len(tenants):
            raise RestoreError('Tenant isolation checks failed on the restored target')
        phase('tenant_isolation')

        collections = {}
        for label, entry in snapshots.items():
            name = entry['collection']
            if qdrant is None:
                collections[name] = {'restored': False, 'reason': 'qdrant=skip'}
                continue
            encrypted, snapshot = folder / 'snapshot.age', folder / 'snapshot'
            await restore_archive(store, entry['name'], encrypted, 'backups', tenant_id=PLATFORM_TENANT, public=za_store(store))
            try:
                decrypt(encrypted, snapshot, identity)
                encrypted.unlink()
                verify.upload(name, snapshot)
                qdrant.upload(name, snapshot)
            finally:
                snapshot.unlink(missing_ok=True)
                encrypted.unlink(missing_ok=True)
            expected_points, restored_points = verify.points(name), qdrant.points(name)
            verify.request('DELETE', f'/collections/{quote(name, safe="")}')
            collections[name] = {'restored': True, 'points_in_snapshot': expected_points,
                                 'points_in_target': restored_points}
            if expected_points != restored_points:
                raise RestoreError(f'Qdrant point count differs for {name}')
        report['qdrant'] = collections
        if snapshots:
            phase('qdrant')
    mark_run(target, run, database['name'], 'verified')
    report['phases_seconds'] = phases
    report['total_seconds'] = round(time.monotonic() - started, 3)
    report['ok'] = True
    return report


# ---------- report ----------

def _size(value: int) -> str:
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if value < 1024 or unit == 'GiB':
            return f'{value:.1f} {unit}' if unit != 'B' else f'{value} B'
        value /= 1024
    return str(value)


def summary(report: dict) -> str:
    if 'error' in report:
        return '\n'.join(['## Restore stopped', '', f"- Target: `{report.get('target', '?')}`",
                          f"- Backup asked for: `{report.get('backup', '?')}`",
                          f"- Reason: {report['error']}", '',
                          'Nothing after the failed step ran. Fix the cause and run the workflow again.', ''])
    if 'identity_archive' in report:
        return f"## Restore verified — Trigger sign-in\n\n{report['tables']} tables and {report['rows']} rows verified."
    if 'backups' in report:
        lines = ['## Backups in R2 (' + report.get('scope', 'us-east UPLOADS') + ')', '', '| Date | Archive | Encrypted size |', '| --- | --- | --- |']
        for entry in report['backups']:
            lines.append(f"| {entry['date']} | {entry['label']} | {_size(entry['size_bytes'])} |")
        return '\n'.join(lines + [''])
    tables, rls, iso, mig = report['tables'], report['rls'], report['isolation'], report['migrations']
    lines = ['## Restore verified' if report['ok'] else '## Restore incomplete', '',
             f"- Target `{report['target']}` (PostgreSQL {report['postgres_server_version'] // 10000})",
             f"- Backup `{report['archives']['database.dump.age']['name'].split('/database.dump.age')[0]}`"
             f" ({_size(report['archives']['database.dump.age']['size_bytes'])} encrypted)",
             f"- Tables: {tables['count']}, rows: {tables['rows']}; every table's count equals the backup",
             f"- tank/schema.sql applied, second pass changed nothing: {mig['schema_sql_clean']}",
             f"- Rows added by tank/schema.sql seeds: {sum(report['schema_sql_added_rows'].values())}"
             f" in {len(report['schema_sql_added_rows'])} tables",
             f"- RLS migrations applied: {', '.join(mig['rls_applied']) or 'none'}"
             + (f"; schemas not in this backup: {', '.join(mig['rls_schema_absent'])}" if mig['rls_schema_absent'] else ''),
             f"- Row-level security forced with a restrictive policy on all {rls['tenant_tables']} tenant tables",
             f"- Tenant isolation checks passed: {iso['passed']} of {rls['tenant_tables']}",
             f"- Tenant role `{report['tenant_role']['name']}`: "
             + ('created NOLOGIN, give it a password before Tank uses it' if report['tenant_role']['created']
                else ('can log in' if report['tenant_role']['can_login'] else 'exists, cannot log in yet'))]
    for name, item in sorted(report.get('qdrant', {}).items()):
        if item['restored']:
            lines.append(f"- Qdrant `{name}`: {item['points_in_target']} points, equal to the snapshot")
        else:
            lines.append(f"- Qdrant `{name}`: not restored ({item['reason']})")
    lines += ['', '| Step | Seconds |', '| --- | --- |']
    lines += [f'| {k} | {v} |' for k, v in report['phases_seconds'].items()]
    lines += [f"| total | {report['total_seconds']} |", '']
    return '\n'.join(lines)


def write_summary(text: str) -> None:
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(text + '\n')


async def _main(args) -> dict:
    identity_command = args.command in ('list-identity', 'restore-identity')
    # TANK_REGION=za: ZA's own dumps in tervory-zenas-za (the servers' day-one move, seed.py).
    store = Storage('zenas' if identity_command or os.environ.get('TANK_REGION') == 'za' else 'uploads')
    try:
        if args.command == 'list-identity':
            return {'backups': await identity_backups(store), 'scope': 'us-east identity'}
        if args.command == 'restore-identity':
            env = identity_environment(os.environ.get('IDENTITY_TARGET_DATABASE_URL', ''),
                                       os.environ.get('TARGET_DATABASE_URL', ''))
            return await restore_identity(store, args.backup, env, args.identity_file)
        if args.command == 'list':
            return {'backups': await list_backups(store)}
        return await restore(store=store, backup=args.backup, target_name=args.target_name,
                             target_url=os.environ.get('TARGET_DATABASE_URL', ''),
                             identity=args.identity_file, tenant_role=args.tenant_role, replace=args.replace,
                             qdrant_url=os.environ.get('RESTORE_QDRANT_URL', ''),
                             qdrant_key=os.environ.get('RESTORE_QDRANT_API_KEY', ''),
                             qdrant_verify_url=args.qdrant_verify_url, skip_qdrant=args.skip_qdrant)
    finally:
        await store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('list')
    sub.add_parser('list-identity')
    identity = sub.add_parser('restore-identity')
    identity.add_argument('--backup', required=True)
    identity.add_argument('--identity-file', required=True, type=Path)
    run = sub.add_parser('restore')
    run.add_argument('--backup', required=True)
    run.add_argument('--target-name', required=True)
    run.add_argument('--identity-file', required=True, type=Path)
    run.add_argument('--tenant-role', default='tank_tenant')
    run.add_argument('--replace', action='store_true')
    run.add_argument('--qdrant-verify-url', default='')
    run.add_argument('--skip-qdrant', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = asyncio.run(_main(args))
    except Exception as exc:
        reason = str(exc) if isinstance(exc, RestoreError) or type(exc).__name__ == 'StorageError' else 'unexpected ' + type(exc).__name__
        report = {'error': reason, 'target': getattr(args, 'target_name', None), 'backup': getattr(args, 'backup', None),
                  'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    write_summary(summary(report))
    print(json.dumps(report, sort_keys=True))
    return 0 if 'error' not in report else 1


if __name__ == '__main__':
    raise SystemExit(main())
