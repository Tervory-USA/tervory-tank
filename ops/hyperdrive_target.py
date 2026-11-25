"""Create or update the Hyperdrive config for the restored database. Names only in logs.

Reads, by name: TARGET_DATABASE_URL (the restore target), HYPERDRIVE_DATABASE_URL
(the same host and database, logged in as the tenant role that cannot bypass
row-level security), CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID.

The edge never gets the restore/admin login: HYPERDRIVE_DATABASE_URL must point at
the same host, port and database as TARGET_DATABASE_URL, and its role is checked to
be neither superuser nor BYPASSRLS before Cloudflare is called. Caching is off:
tenant data and writes must never be served from a shared query cache.

Prints the config id and the wrangler.jsonc block for tervory-workspace.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ops.restore_target import RestoreError, target_environment

API = 'https://api.cloudflare.com/client/v4'
NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')


class HyperdriveError(RuntimeError):
    """Safe to show: never carries a URL, password or token."""


def origin(edge_url: str, target_url: str) -> dict:
    try:
        edge, target = target_environment(edge_url), target_environment(target_url)
    except RestoreError as error:
        raise HyperdriveError(str(error).replace('TARGET_DATABASE_URL', 'a database URL')) from None
    if (edge['PGHOST'], edge['PGPORT'], edge['PGDATABASE']) != (target['PGHOST'], target['PGPORT'], target['PGDATABASE']):
        raise HyperdriveError('HYPERDRIVE_DATABASE_URL must use the same host, port and database as TARGET_DATABASE_URL')
    if edge['PGSSLMODE'] not in {'require', 'verify-ca', 'verify-full'}:
        raise HyperdriveError('HYPERDRIVE_DATABASE_URL must use TLS')
    parsed = urlsplit(edge_url)
    return {'scheme': 'postgres', 'host': edge['PGHOST'], 'port': int(edge['PGPORT']),
            'database': edge['PGDATABASE'], 'user': unquote(parsed.username or ''),
            'password': unquote(parsed.password or '')}


def role_cannot_bypass(edge_url: str) -> None:
    env = target_environment(edge_url)
    result = subprocess.run(['psql', '-XAt', '-v', 'ON_ERROR_STOP=1', '-c',
                             'SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user'],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    if result.returncode:
        raise HyperdriveError('Cannot log in with HYPERDRIVE_DATABASE_URL')
    if result.stdout.strip() != b'f':
        raise HyperdriveError('HYPERDRIVE_DATABASE_URL role bypasses row-level security; use the tenant role')


def _result(response: httpx.Response):
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 400 or not body.get('success'):
        raise HyperdriveError(f'Cloudflare API HTTP {response.status_code}')
    return body['result']


def upsert(client: httpx.Client, account: str, name: str, db: dict) -> dict:
    if re.fullmatch(r'[a-f0-9]{32}', account) is None or NAME.fullmatch(name) is None:
        raise HyperdriveError('CLOUDFLARE_ACCOUNT_ID or config name is invalid')
    path = f'/accounts/{account}/hyperdrive/configs'
    payload = {'name': name, 'origin': db, 'caching': {'disabled': True}}
    found = [c for c in _result(client.get(path, params={'per_page': 100})) if c.get('name') == name]
    if len(found) > 1:
        raise HyperdriveError('More than one Hyperdrive config has this name')
    if found:
        result, action = _result(client.put(f'{path}/{found[0]["id"]}', json=payload)), 'updated'
    else:
        result, action = _result(client.post(path, json=payload)), 'created'
    if not re.fullmatch(r'[a-f0-9]{32}', str(result.get('id', ''))):
        raise HyperdriveError('Cloudflare returned no Hyperdrive id')
    return {'id': result['id'], 'name': name, 'action': action}


def snippet(config_id: str) -> str:
    return ('"hyperdrive": [\n'
            f'  {{ "binding": "TANK_DB", "id": "{config_id}" }}\n'
            ']')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', default='tervory-tank-pg')
    args = parser.parse_args(argv)
    try:
        db = origin(os.environ.get('HYPERDRIVE_DATABASE_URL', ''), os.environ.get('TARGET_DATABASE_URL', ''))
        role_cannot_bypass(os.environ['HYPERDRIVE_DATABASE_URL'])
        token = os.environ.get('CLOUDFLARE_API_TOKEN', '')
        if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise HyperdriveError('CLOUDFLARE_API_TOKEN is missing')
        with httpx.Client(base_url=API, headers={'Authorization': 'Bearer ' + token}, timeout=60,
                          trust_env=False, follow_redirects=False) as client:
            result = upsert(client, os.environ.get('CLOUDFLARE_ACCOUNT_ID', ''), args.name, db)
    except (HyperdriveError, httpx.HTTPError) as error:
        message = str(error) if isinstance(error, HyperdriveError) else 'Cloudflare API unreachable'
        print(json.dumps({'error': message}))
        return 1
    text = ('## Hyperdrive\n\n'
            f"Config `{result['name']}` {result['action']}: id `{result['id']}`, caching off, "
            f"origin user `{db['user']}` (no RLS bypass).\n\n"
            'Add to `workspace/wrangler.jsonc` in tervory-workspace, next to `r2_buckets`:\n\n'
            '```jsonc\n' + snippet(result['id']) + '\n```\n')
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as handle:
            handle.write(text)
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
