"""ops/restore_target.py and ops/hyperdrive_target.py without a database or network.

The end-to-end dry run (real backup code, real Postgres 16 and 17, real Qdrant) is
ops/restore_target_proof.py in .github/workflows/restore-to-managed-proof.yml.
"""
import io
import json
from pathlib import Path
import subprocess

import httpx
import pytest
import yaml

from ops import hyperdrive_target as hd
from ops import restore_target as rt

ROOT = Path(__file__).resolve().parents[1]
PREFIX = 'us-east/00000000-0000-0000-0000-000000000001/backups/'


def _rows(*names, size=10):
    rows = []
    for name in names:
        rows.append({'key': PREFIX + name + '/part-000000', 'size_bytes': size})
        rows.append({'key': PREFIX + name + '/manifest.json', 'size_bytes': 1})
    return rows


def RUN(c):
    return c * 32


def test_target_url_maps_to_libpq_environment_without_argv():
    env = rt.target_environment('postgresql://owner:p%40ss@ep-x.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require')
    assert env['PGHOST'] == 'ep-x.us-east-2.aws.neon.tech' and env['PGPORT'] == '5432'
    assert env['PGUSER'] == 'owner' and env['PGPASSWORD'] == 'p@ss' and env['PGDATABASE'] == 'neondb'
    assert env['PGSSLMODE'] == 'require' and env['PGCHANNELBINDING'] == 'require'
    remote = rt.target_environment('postgres://u:x@db.example.net:6432/tank')
    assert remote['PGSSLMODE'] == 'verify-full' and remote['PGSSLROOTCERT'] == 'system' and remote['PGPORT'] == '6432'
    assert rt.target_environment('postgresql://postgres@127.0.0.1:5432/postgres')['PGSSLMODE'] == 'prefer'


@pytest.mark.parametrize('url', [
    '', 'mysql://u:p@h/db', 'postgresql://h/db', 'postgresql://u:p@h/', 'postgresql://u:p@h/db?sslmode=disable',
    'postgresql://u:p@h/db?sslmode=prefer', 'postgresql://u:p@h/db?host=/tmp', 'postgresql://u:p@h/db#x'])
def test_target_url_refusals_never_echo_the_url(url):
    with pytest.raises(rt.RestoreError) as error:
        rt.target_environment(url)
    assert 'u:p' not in str(error.value) and 'h/db' not in str(error.value)


def test_qdrant_target_requires_https_off_loopback():
    assert rt.qdrant_target('https://q.example.cloud:6333', 'k') == ('https://q.example.cloud:6333', {'api-key': 'k'})
    assert rt.qdrant_target('http://127.0.0.1:6399', '') == ('http://127.0.0.1:6399', {})
    for url in ('http://q.example.cloud', 'https://u:p@q.example', 'https://q.example/path', 'ftp://q'):
        with pytest.raises(rt.RestoreError):
            rt.qdrant_target(url, 'k')


def test_catalogue_and_choose_latest_and_by_date():
    rows = _rows(f'2026-11-07/020000-{RUN("a")}/database.dump.age',
                 f'2026-11-07/020101-{RUN("b")}/qdrant/memory.snapshot.age',
                 f'2026-11-08/020000-{RUN("c")}/database.dump.age',
                 f'2026-11-08/020101-{RUN("d")}/qdrant/memory.snapshot.age',
                 f'2026-11-08/020102-{RUN("e")}/qdrant/skills.snapshot.age',
                 f'2026-11-09/020000-{RUN("f")}/qdrant/memory.snapshot.age')
    rows.append({'key': PREFIX + f'2026-11-09/030000-{RUN("9")}/database.dump.age/part-000000', 'size_bytes': 5})
    entries = rt.catalogue(rows, PREFIX)
    assert [e['date'] for e in entries if e['label'] == 'database.dump.age'] == ['2026-11-07', '2026-11-08']
    assert all(e['size_bytes'] == 10 for e in entries)
    latest = rt.choose(entries, 'latest')
    # Unfinished 9 Nov dump (no manifest) is ignored; snapshots come from the dump's own date.
    assert latest['database.dump.age']['date'] == '2026-11-08'
    assert set(latest) == {'database.dump.age', 'qdrant/memory.snapshot.age', 'qdrant/skills.snapshot.age'}
    assert latest['qdrant/memory.snapshot.age']['name'].startswith('2026-11-08/020101-')
    older = rt.choose(entries, '2026-11-07')
    assert set(older) == {'database.dump.age', 'qdrant/memory.snapshot.age'}
    for bad in ('2026-11-10', 'yesterday', '2026-11-08; drop'):
        with pytest.raises(rt.RestoreError):
            rt.choose(entries, bad)
    with pytest.raises(rt.RestoreError, match='regional prefix'):
        rt.catalogue([{'key': 'za/x', 'size_bytes': 1}], PREFIX)


def test_dump_row_counting_reads_copy_sections_only(monkeypatch, tmp_path):
    text = (b'SET x = 1;\nCOPY tank.ledger (id, tenant_id) FROM stdin;\n1\ta\n2\tb\\nstill row 2\n\\.\n'
            b'COPY "Odd ""Schema"""."my table" (id) FROM stdin;\n\\.\n'
            b"SELECT pg_catalog.setval('tank.s', 3, true);\nCOPY base.records FROM stdin;\nx\n\\.\n")

    class Fake:
        def __init__(self, *args, **kwargs):
            self.stdout = io.BytesIO(text)

        def wait(self):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(rt.subprocess, 'Popen', Fake)
    assert rt.dump_counts(tmp_path / 'd') == {'tank.ledger': 2, '"Odd ""Schema"""."my table"': 0, 'base.records': 1}


def test_table_counts_refuses_unquoted_injection():
    class NoTarget:
        def sql(self, sql):
            raise AssertionError('must not run')
    with pytest.raises(rt.RestoreError):
        rt.table_counts(NoTarget(), ['tank.ledger; DROP TABLE x'])


def test_command_failures_keep_only_psql_locations(monkeypatch):
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args, 3, b'', b'psql:/repo/tank/schema.sql:812: ERROR:  duplicate key (tenant_id)=(abc)\n')
    monkeypatch.setattr(rt.subprocess, 'run', fake_run)
    with pytest.raises(rt.RestoreError) as error:
        rt._run(['psql'], {}, what='tank/schema.sql')
    assert str(error.value) == 'tank/schema.sql failed (exit 3) at /repo/tank/schema.sql:812'
    assert 'abc' not in str(error.value)


def test_junit_reading(tmp_path):
    report = tmp_path / 'r.xml'
    report.write_text('<testsuite><testcase classname="a" name="t[x]"/><testcase name="t[y]"><failure/></testcase></testsuite>')
    assert rt.junit_failures(report) == (1, ['t[y]'])
    assert rt.junit_failures(tmp_path / 'missing.xml')[1] == ['tests/tenant_rls (missing test report)']
    report.write_text('<testsuite></testsuite>')
    assert rt.junit_failures(report)[1] == ['tests/tenant_rls (no restored-copy tests executed)']


def test_failure_summary_and_exit(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))
    monkeypatch.setenv('TARGET_DATABASE_URL', 'postgresql://owner:hunter2@db.example.net/x')
    for name in ('R2_ACCOUNT_ID', 'AGENT_NAME', 'TANK_REGION', 'R2_BUCKET', 'R2_BUCKET_ZENAS_ZA'):
        monkeypatch.delenv(name, raising=False)
    code = rt.main(['restore', '--backup', 'latest', '--target-name', 'neon-us-east', '--identity-file', str(tmp_path / 'k')])
    out = capsys.readouterr().out
    assert code == 1
    assert json.loads(out)['error'] == 'R2_ACCOUNT_ID is missing or invalid'
    summary = (tmp_path / 'summary.md').read_text()
    assert 'Restore stopped' in summary and 'hunter2' not in summary + out


def _workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / name).read_text(encoding='utf-8'))


def test_restore_workflow_is_manual_founder_gated_and_names_secrets_only():
    workflow = _workflow('restore-to-managed.yml')
    triggers = workflow.get('on', workflow.get(True))
    assert set(triggers) == {'workflow_dispatch'}
    inputs = triggers['workflow_dispatch']['inputs']
    assert inputs['backup']['default'] == 'latest' and inputs['replace_existing']['default'] is False
    assert workflow['permissions'] == {'contents': 'read'}
    jobs = workflow['jobs']
    for name in ('restore', 'hyperdrive'):
        assert jobs[name]['environment'] == 'production'
        assert 'environment-guard' in jobs[name]['needs']
    text = (ROOT / '.github/workflows/restore-to-managed.yml').read_text(encoding='utf-8')
    # Secrets reach steps through env only; inputs are never expanded inside a script.
    for job in jobs.values():
        for step in job['steps']:
            assert '${{ secrets.' not in step.get('run', '') and '${{ inputs.' not in step.get('run', '')
    for secret in ('BACKUP_AGE_KEY', 'TARGET_DATABASE_URL', 'R2_ACCOUNT_ID', 'R2_ACCESS_KEY_ID_UPLOADS',
                   'R2_SECRET_ACCESS_KEY_UPLOADS', 'RESTORE_QDRANT_URL', 'RESTORE_QDRANT_API_KEY',
                   'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID', 'HYPERDRIVE_DATABASE_URL'):
        assert '${{ secrets.' + secret + ' }}' in text
    restore_steps = jobs['restore']['steps']
    python_steps = [s for s in restore_steps if 'ops/restore_target.py' in s.get('run', '')]
    assert python_steps and all('BACKUP_AGE_KEY' not in s.get('env', {}) for s in python_steps)
    assert restore_steps[-1]['if'] == 'always()' and 'rm -f' in restore_steps[-1]['run']


def test_proof_workflow_runs_both_majors_on_pull_requests():
    workflow = _workflow('restore-to-managed-proof.yml')
    triggers = workflow.get('on', workflow.get(True))
    assert set(triggers) == {'pull_request', 'workflow_dispatch'}
    assert 'ops/restore_target.py' in triggers['pull_request']['paths']
    job = workflow['jobs']['proof']
    assert sorted(job['strategy']['matrix']['postgres']) == ['16.15', '17.7']
    assert any('ops/restore_target_proof.py' in s.get('run', '') for s in job['steps'])


def test_hyperdrive_origin_matches_target_and_never_returns_password():
    target = 'postgresql://owner:a@ep-x.us-east-2.aws.neon.tech/neondb?sslmode=require'
    edge = 'postgresql://tank_tenant:b%2Fc@ep-x.us-east-2.aws.neon.tech:5432/neondb?sslmode=require'
    origin = hd.origin(edge, target)
    assert origin == {'scheme': 'postgres', 'host': 'ep-x.us-east-2.aws.neon.tech', 'port': 5432,
                      'database': 'neondb', 'user': 'tank_tenant', 'password': 'b/c'}
    with pytest.raises(hd.HyperdriveError) as error:
        hd.origin('postgresql://tank_tenant:b@other.example/neondb', target)
    assert 'b@other' not in str(error.value)
    with pytest.raises(hd.HyperdriveError):
        hd.origin('postgresql://tank_tenant:b@ep-x.us-east-2.aws.neon.tech/neondb?sslmode=disable', target)


def test_hyperdrive_create_then_update_by_name():
    seen = []
    configs = []

    def handler(request):
        seen.append((request.method, request.url.path))
        assert request.headers['authorization'] == 'Bearer token-value'
        if request.method == 'GET':
            return httpx.Response(200, json={'success': True, 'result': configs})
        body = json.loads(request.content)
        assert body['origin']['password'] == 'pw' and body['caching'] == {'disabled': True}
        config = {'id': 'f' * 32, 'name': body['name']}
        if request.method == 'POST':
            configs.append(config)
        return httpx.Response(200, json={'success': True, 'result': config})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url='https://api.cloudflare.com/client/v4',
                          headers={'Authorization': 'Bearer token-value'})
    origin = {'scheme': 'postgres', 'host': 'h.example', 'port': 5432, 'database': 'd', 'user': 'u', 'password': 'pw'}
    first = hd.upsert(client, 'a' * 32, 'tervory-tank-pg', origin)
    second = hd.upsert(client, 'a' * 32, 'tervory-tank-pg', origin)
    assert first == {'id': 'f' * 32, 'name': 'tervory-tank-pg', 'action': 'created'}
    assert second == {'id': 'f' * 32, 'name': 'tervory-tank-pg', 'action': 'updated'}
    assert [m for m, _ in seen] == ['GET', 'POST', 'GET', 'PUT']
    assert seen[-1][1].endswith('/hyperdrive/configs/' + 'f' * 32)
    snippet = hd.snippet(first['id'])
    assert '"binding": "TANK_DB"' in snippet and 'f' * 32 in snippet and 'pw' not in snippet


def test_list_summary_shows_sizes_only():
    text = rt.summary({'backups': [{'date': '2026-11-08', 'label': 'database.dump.age', 'size_bytes': 3 * 1024 ** 3,
                                    'name': 'x', 'stamp': 's', 'collection': None}]})
    assert '| 2026-11-08 | database.dump.age | 3.0 GiB |' in text
