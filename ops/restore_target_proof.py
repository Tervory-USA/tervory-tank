"""Dry run of ops/restore_target.py against a disposable PostgreSQL. CI only.

Nothing here touches a real database, bucket or key:
  * the server is a throwaway CI service (loopback only, refused otherwise);
  * the age identity is generated here by age-keygen and deleted at the end;
  * the backup is written by the real jobs/train/backup.py code (pg_dump | age,
    Qdrant snapshot | age, real manifest writer) into an in-memory R2 that speaks
    the S3 calls the real Storage client signs and sends;
  * the target login is a non-superuser BYPASSRLS + CREATEROLE owner, the shape of
    a managed provider's owner role, not the server superuser.

Exit 0 only when every check below passed. Prints counts and timings, no secrets.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'jobs/train'))
import backup as backup_job
from ops import restore_target as rt
from r2_archive import Storage

def escape(text: str) -> str:
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


TENANT_A = '00000000-0000-0000-0000-0000000000aa'
TENANT_B = '00000000-0000-0000-0000-0000000000bb'


class FakeR2:
    """In-memory bucket for the real Storage client: PUT, GET and ListObjectsV2 with paging."""
    def __init__(self, page: int = 7, bucket: str = "tervory-uploads"):
        self.bucket = bucket
        self.objects: dict[str, bytes] = {}
        self.page = page

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers['authorization'].startswith('AWS4-HMAC-SHA256 Credential=')
        path = unquote(request.url.path)
        bucket, _, key = path.lstrip('/').partition('/')
        assert bucket == self.bucket
        if request.method == 'PUT':
            self.objects[key] = request.content
            return httpx.Response(200)
        if request.method == 'GET' and key:
            return httpx.Response(200, content=self.objects[key]) if key in self.objects else httpx.Response(404)
        if request.method == 'GET':
            query = parse_qs(request.url.query.decode())
            keys = sorted(k for k in self.objects if k.startswith(query['prefix'][0]))
            start = int(query.get('continuation-token', ['0'])[0])
            chunk = keys[start:start + self.page]
            more = start + self.page < len(keys)
            body = ''.join(f'<Contents><Key>{escape(k)}</Key><Size>{len(self.objects[k])}</Size></Contents>' for k in chunk)
            token = f'<NextContinuationToken>{start + self.page}</NextContinuationToken>' if more else ''
            xml = ('<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                   f'{body}<IsTruncated>{"true" if more else "false"}</IsTruncated>{token}</ListBucketResult>')
            return httpx.Response(200, content=xml.encode())
        return httpx.Response(405)


def psql(url: str, sql: str) -> str:
    env = rt.target_environment(url)
    return rt._run(['psql', '-XAt', '-v', 'ON_ERROR_STOP=1', '-f', '-'], env, data=sql.encode(), what='proof query').decode().strip()


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit('PROOF FAILED: ' + message)
    print('ok -', message, flush=True)


def expect_error(coro, needle: str, message: str) -> None:
    try:
        asyncio.run(coro)
    except rt.RestoreError as exc:
        check(needle in str(exc), f'{message} ({exc})')
        return
    except Exception as exc:
        check(needle in str(exc), f'{message} ({type(exc).__name__}: {exc})')
        return
    check(False, message + ' (no error raised)')


async def identity_proof(source_url, target_url, tank_url, folder, recipient, identity, environ):
    psql(source_url, "CREATE TABLE signins (id integer PRIMARY KEY); INSERT INTO signins VALUES (7), (11)")
    env = rt.target_environment(source_url)
    env = rt.match_client(env, rt.server_facts(rt.Target(env))['version'] // 10000)
    dump = folder / 'signin.dump'
    rt._run(['pg_dump', '--format=custom', '--file', str(dump)], env, what='identity fixture')
    encrypted = folder / 'signin.age'
    rt._run(['age', '--encrypt', '--recipient', recipient, '--output', str(encrypted), str(dump)],
            rt.SAFE_ENV, what='encrypting fixture')
    bucket = FakeR2(bucket='tervory-zenas')
    settings = {'TANK_REGION': 'us-east', 'R2_ACCOUNT_ID': environ['R2_ACCOUNT_ID'],
                'R2_ACCESS_KEY_ID_ZENAS': 'placeholder', 'R2_SECRET_ACCESS_KEY_ZENAS': 'placeholder'}
    store = Storage('zenas', environ=settings, transport=httpx.MockTransport(bucket))
    try:
        await backup_job.archive_file(store, encrypted, 'backups', tenant_id=rt.PLATFORM_TENANT,
                                      public=True, label='identity/database.dump.age')
        report = await rt.restore_identity(store, 'latest', rt.identity_environment(target_url, tank_url), identity)
        check(report['rows'] == 2 and psql(target_url, 'SELECT sum(id) FROM signins') == '18',
              'identity R2 archive restored into the separate scratch database')
    finally:
        await store.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server-url', required=True, help='Superuser URL of the disposable CI server')
    parser.add_argument('--verify-qdrant', required=True)
    parser.add_argument('--target-qdrant', required=True)
    args = parser.parse_args()
    server = urlsplit(args.server_url)
    if not rt._loopback(server.hostname or ''):
        raise SystemExit('The proof only runs against a loopback server')
    suffix = secrets.token_hex(4)
    owner, owner_password = f'proof_owner_{suffix}', secrets.token_hex(16)
    source_db, target_db = f'proof_source_{suffix}', f'proof_target_{suffix}'
    base = f'{server.scheme}://{server.netloc}'
    admin = args.server_url
    source_url = f'{base}/{source_db}'
    host = server.hostname
    target_url = f'postgresql://{owner}:{owner_password}@{host}:{server.port or 5432}/{target_db}'
    tenant_role = f'proof_tenant_{suffix}'
    r2_secret = secrets.token_hex(20)
    qdrant_key = secrets.token_hex(12)
    fake = FakeR2()
    environ = {'R2_ACCOUNT_ID': secrets.token_hex(16), 'R2_ACCESS_KEY_ID_UPLOADS': secrets.token_hex(10),
               'R2_SECRET_ACCESS_KEY_UPLOADS': r2_secret, 'TANK_REGION': 'us-east'}

    def store():
        return Storage('uploads', environ=environ, transport=httpx.MockTransport(fake))

    backup_job.Storage = lambda owner_name: store()
    with tempfile.TemporaryDirectory(prefix='restore-proof-') as directory:
        folder = Path(directory)
        identity, other = folder / 'identity', folder / 'other-identity'
        rt._run(['age-keygen', '-o', str(identity)], rt.SAFE_ENV, what='age-keygen')
        rt._run(['age-keygen', '-o', str(other)], rt.SAFE_ENV, what='age-keygen')
        recipient = rt._run(['age-keygen', '-y', str(identity)], rt.SAFE_ENV, what='age-keygen').decode().strip()
        try:
            psql(admin, f"CREATE DATABASE {source_db}")
            psql(admin, f"CREATE ROLE {owner} LOGIN PASSWORD '{owner_password}' NOSUPERUSER BYPASSRLS CREATEROLE")
            psql(admin, f"CREATE DATABASE {target_db} OWNER {owner}")
            for db in ('identity_source_', 'identity_target_'):
                psql(admin, f'CREATE DATABASE {db}{suffix} OWNER {owner}')
            asyncio.run(identity_proof(f'{base}/identity_source_{suffix}',
                                       target_url.rsplit('/', 1)[0] + f'/identity_target_{suffix}',
                                       target_url, folder, recipient, identity, environ))
            # Source: the real Tank schema, two tenants, RLS already forced on tank (the harder load path).
            rt._run(['psql', '-Xq', '-v', 'ON_ERROR_STOP=1', '-f', str(rt.SCHEMA_SQL)], rt.target_environment(source_url), what='source schema')
            rt._run(['psql', '-Xq', '-v', 'ON_ERROR_STOP=1', '-f', str(rt.RLS_DIR / 'tank.sql')], rt.target_environment(source_url), what='source RLS')
            psql(source_url, f"""
              INSERT INTO tank.ledger (tenant_id, agent, task_type, model) VALUES
                ('{TENANT_A}','tier0','tier0.answer','m'),('{TENANT_A}','tier0','tier0.answer','m'),
                ('{TENANT_B}','base','base.enrich','m');
              INSERT INTO agent_base.records (tenant_id, raw) VALUES ('{TENANT_A}','{{"a":1}}'),('{TENANT_B}','{{"line":"x\\ny"}}');
              INSERT INTO agent_tank.memory_records (id, tenant_id, claim) VALUES
                (gen_random_uuid(),'{TENANT_B}','multi
              line claim with a tab\there');""")
            source_rows = int(psql(source_url, 'SELECT count(*) FROM tank.ledger'))
            check(source_rows == 3, 'source holds synthetic rows under forced RLS')
            # Qdrant source on http://qdrant:6333, the only address backup.py accepts.
            # Same major for pg_dump and pg_restore as the server, as on the real box.
            major = int(psql(admin, "SELECT current_setting('server_version_num')")) // 10000
            os.environ['PATH'] = rt.match_client({'PATH': os.environ['PATH']}, major)['PATH']
            os.environ.update({'DATABASE_URL': source_url, 'R2_BACKUP_RECIPIENT': recipient,
                               'QDRANT_URL': 'http://qdrant:6333', 'QDRANT_API_KEY': qdrant_key})
            source_qdrant = rt.Qdrant('http://qdrant:6333', {'api-key': qdrant_key})
            source_qdrant.request('PUT', '/collections/proof_vectors', json={'vectors': {'size': 2, 'distance': 'Cosine'}})
            source_qdrant.request('PUT', '/collections/proof_vectors/points?wait=true', json={'points': [
                {'id': i, 'vector': [1.0, float(i)]} for i in range(1, 6)]})
            started = time.monotonic()
            asyncio.run(backup_job.backup_once('uploads'))
            asyncio.run(backup_job.qdrant_backup_once('uploads'))
            check(any(k.endswith('database.dump.age/manifest.json') for k in fake.objects), 'real backup code wrote the database archive')
            check(any(k.endswith('proof_vectors.snapshot.age/manifest.json') for k in fake.objects), 'real backup code wrote the Qdrant archive')
            print(f'backup took {time.monotonic() - started:.2f}s', flush=True)
            for key, value in fake.objects.items():
                if '/part-' in key:
                    check(value.startswith(b'age-encryption.org/v1'), 'every stored part is age ciphertext')
                    break

            async def run(backup='latest', replace=False, key=identity, target=target_url):
                s = store()
                try:
                    return await rt.restore(store=s, backup=backup, target_name='proof', target_url=target,
                                            identity=key, tenant_role=tenant_role, replace=replace,
                                            qdrant_url=args.target_qdrant, qdrant_key='',
                                            qdrant_verify_url=args.verify_qdrant)
                finally:
                    await s.close()

            listing = asyncio.run(rt.list_backups(store()))
            check(len(listing) == 2 and all(e['size_bytes'] > 0 for e in listing), 'list shows both archives with sizes')
            expect_error(run(key=other), 'Decrypting', 'a different age key cannot decrypt the backup')
            check(rt.Target(rt.target_environment(target_url)).sql(
                "SELECT count(*) FROM pg_namespace WHERE nspname='tank'") == '0', 'failed decrypt wrote nothing to the target')
            expect_error(run(backup='2000-01-01'), 'No completed', 'an absent date is refused')
            report = asyncio.run(run())
            text = json.dumps(report) + rt.summary(report)
            print(rt.summary(report), flush=True)
            check(report['ok'], 'restore verified end to end')
            check(report['tables']['mismatched'] == [] and report['tables']['rows'] >= 6, 'row counts equal the dump')
            check(report['migrations']['schema_sql_clean'], 'second tank/schema.sql pass changed nothing')
            check({'tank', 'base', 'agent_base', 'agent_tank'} <= set(report['migrations']['rls_applied']), 'RLS migrations applied')
            check(report['rls']['not_forced'] == [] and report['rls']['tenant_tables'] > 100, 'RLS forced on every tenant table')
            check(report['isolation']['passed'] == report['rls']['tenant_tables'] and not report['isolation']['failures'],
                  'tests/tenant_rls/test_restored_copy.py passed for every tenant table on the target')
            check(report['qdrant']['proof_vectors'] == {'restored': True, 'points_in_snapshot': 5, 'points_in_target': 5},
                  'Qdrant points equal the snapshot')
            check(report['tenant_role']['created'] and not report['tenant_role']['can_login'], 'tenant role created without login')
            target = rt.Target(rt.target_environment(target_url))
            check(target.sql(f"SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname='{tenant_role}'") == 'f',
                  'tenant role cannot bypass RLS')
            check(target.sql("SELECT count(*) FROM pg_roles WHERE rolname LIKE 'restore_reader_%'") == '0', 'no reader role left behind')
            target.sql(f'GRANT {tenant_role} TO CURRENT_USER')  # proof only: lets the owner act as the tenant role
            check(target.sql(f"SET ROLE {tenant_role}; SELECT count(*) FROM tank.ledger").splitlines()[-1] == '0',
                  'tenant role sees no rows without a tenant')
            check(target.sql(f"SET ROLE {tenant_role}; SET app.tenant_id='{TENANT_A}'; SELECT count(*) FROM tank.ledger").splitlines()[-1] == '2',
                  'tenant role sees only its own rows')
            check(target.sql("SELECT claim FROM agent_tank.memory_records") == 'multi\n              line claim with a tab\there',
                  'multi-line text survived the restore')
            for needle in (owner_password, r2_secret, qdrant_key, 'AGE-SECRET-KEY', target_url, environ['R2_ACCESS_KEY_ID_UPLOADS']):
                check(needle not in text, 'report holds no secret or URL')
            expect_error(run(), 'not empty', 'a second restore without replace is refused')
            again = asyncio.run(run(replace=True))
            check(again['ok'] and again['replaced_existing_objects'] > 0, 'explicit replace restores again and verifies')
            part = next(k for k in sorted(fake.objects) if k.endswith('database.dump.age/part-000000'))
            fake.objects[part] = fake.objects[part][:-1] + bytes([fake.objects[part][-1] ^ 1])
            expect_error(run(replace=True), 'integrity', 'a tampered archive is refused before decrypting')
            seconds = report['phases_seconds']
            print(json.dumps({'proof': 'passed', 'server_version': report['postgres_server_version'],
                              'phases_seconds': seconds}), flush=True)
            return 0
        finally:
            for db in ('identity_source_', 'identity_target_'):
                psql(admin, f'DROP DATABASE IF EXISTS {db}{suffix} WITH (FORCE)')
            psql(admin, f'DROP DATABASE IF EXISTS {target_db} WITH (FORCE)')
            psql(admin, f'DROP DATABASE IF EXISTS {source_db} WITH (FORCE)')
            psql(admin, f"""DO $d$ BEGIN
              IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{tenant_role}') THEN EXECUTE 'DROP ROLE {tenant_role}'; END IF;
              IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{owner}') THEN EXECUTE 'DROP ROLE {owner}'; END IF;
            END $d$""")
            for item in ('proof_vectors',):
                for url in (args.verify_qdrant, args.target_qdrant, 'http://qdrant:6333'):
                    rt.Qdrant(url, {'api-key': qdrant_key}).request('DELETE', f'/collections/{item}', allow=(404,))


if __name__ == '__main__':
    raise SystemExit(main())
