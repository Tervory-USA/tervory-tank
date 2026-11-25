"""Read isolation checks against a restored copy, never a supplied DSN.

Two callers only: the restore drill (its disposable, labelled container) and
ops/restore_target.py, which passes the target it has just restored together with
a run marker that this test finds in that database before reading anything.
"""
import json
import os
import re

import pytest

from ops.restore_drill import Sandbox, command, counts


def restored_target():
    from ops.restore_target import AUDIT_SCHEMA, Target
    run = os.environ['RESTORE_TARGET_RUN']
    assert re.fullmatch(r'[a-f0-9]{32}', run), 'Restore marker is malformed'
    target = Target({k: v for k, v in os.environ.items() if k.startswith('PG') or k in ('PATH', 'LANG', 'LC_ALL')})
    phase = target.sql(f"SELECT phase FROM {AUDIT_SCHEMA}.runs WHERE run_id='{run}'")
    assert phase == 'verifying', 'Target was not just restored by ops/restore_target.py'
    target.reader = 'restore_reader_' + run
    return target


def restored_box():
    if os.environ.get('RESTORE_TARGET_RUN'):
        return restored_target()
    name = os.environ.get('RESTORE_DRILL_PG', '')
    if not re.fullmatch(r'restore-drill-[a-f0-9]{32}-pg', name):
        pytest.skip('Only the restore drill may select this disposable container')
    label = command('docker', 'inspect', '--format', '{{index .Config.Labels "tervory.restore-drill"}}', name).decode().strip()
    assert label == name.removesuffix('-pg'), 'Disposable container ownership label is missing'
    box = Sandbox()
    box.pg = name
    return box


def pytest_generate_tests(metafunc):
    if 'relation' in metafunc.fixturenames:
        name = os.environ.get('RESTORE_DRILL_PG', '') or os.environ.get('RESTORE_TARGET_RUN', '')
        if not name:
            metafunc.parametrize('relation', [None])
        else:
            box = restored_box()
            tables = list(counts(box))
            metafunc.parametrize('relation', tables or [None])


@pytest.fixture(scope='module')
def box():
    box = restored_box()
    reader = getattr(box, 'reader', 'restore_drill_reader')
    # A managed target's login is not superuser: it creates the reader, so it needs SET on it.
    box.sql(f'CREATE ROLE {reader} NOSUPERUSER NOBYPASSRLS;'
            + (f' GRANT {reader} TO CURRENT_USER;' if reader != 'restore_drill_reader' else ''))
    granted = []
    for relation in counts(box):
        literal = relation.replace("'", "''")
        schema = box.sql(f"SELECT quote_ident(n.nspname) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.oid='{literal}'::regclass")
        box.sql(f'GRANT USAGE ON SCHEMA {schema} TO {reader}; '
                f'GRANT SELECT ON {relation} TO {reader};')
        granted.append((schema, relation))
    box.reader = reader
    yield box
    if reader != 'restore_drill_reader':
        # The managed target outlives this test: leave no reader role or grant behind.
        revokes = ''.join(f'REVOKE SELECT ON {relation} FROM {reader}; ' for _, relation in granted)
        revokes += ''.join(f'REVOKE USAGE ON SCHEMA {schema} FROM {reader}; ' for schema in {s for s, _ in granted})
        box.sql(revokes + f'REVOKE {reader} FROM CURRENT_USER; DROP ROLE {reader};')
        assert box.sql(f"SELECT count(*) FROM pg_roles WHERE rolname='{reader}'") == '0'


def test_restored_tenant_boundary(box, relation):
    assert relation is not None, 'No restored tenant tables were tested'
    # Assert FORCE and a restrictive policy as well as behaviour on restored rows.
    literal = relation.replace("'", "''")
    assert box.sql(f"SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid='{literal}'::regclass") == 't'
    assert int(box.sql(f"SELECT count(*) FROM pg_policy WHERE polrelid='{literal}'::regclass AND NOT polpermissive")) > 0
    assert box.sql(f"BEGIN; SET LOCAL ROLE {box.reader}; SELECT count(*) FROM {relation}; ROLLBACK").splitlines()[-2] == '0'
    groups = json.loads(box.sql(f"SELECT coalesce(json_agg(x),'[]') FROM (SELECT tenant_id::text AS tenant,count(*) AS n FROM {relation} WHERE tenant_id IS NOT NULL GROUP BY tenant_id) x"))
    for group in groups:
        # UUID cast verifies values before SQL interpolation; identifiers never enter output.
        from uuid import UUID
        tenant = str(UUID(group['tenant']))
        output = box.sql(f"BEGIN; SET LOCAL ROLE {box.reader}; SET LOCAL app.tenant_id='{tenant}'; SELECT count(*) FROM {relation}; ROLLBACK")
        assert int(output.splitlines()[-2]) == group['n']
    absent = 'ffffffff-ffff-ffff-ffff-ffffffffffff'
    expected = next((g['n'] for g in groups if g['tenant'] == absent), 0)
    output = box.sql(f"BEGIN; SET LOCAL ROLE {box.reader}; SET LOCAL app.tenant_id='{absent}'; SELECT count(*) FROM {relation}; ROLLBACK")
    assert int(output.splitlines()[-2]) == expected
