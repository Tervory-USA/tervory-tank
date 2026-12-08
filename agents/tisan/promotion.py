"""Tisan's durable site operation journal (publish and handover) and shared helpers.

Founder, 7 Dec 2026: sites are hosted on Cloudflare for review only and handed over to the
client's own hosting at go-live, so the Coolify promotion/rollback flow is gone. The Coolify
client below stays only because Autumbra's Rig lifecycle (agents/ghost/rig_lifecycle.py)
imports it with its own settings; Tisan reads no Coolify setting.
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from collections.abc import Iterator
from typing import Any
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx


class Refused(ValueError):
    pass


def identifier(value: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value):
        raise Refused('invalid identifier')
    return value


def commit(value: str) -> str:
    if not re.fullmatch(r'[0-9a-f]{40}', value):
        raise Refused('full commit required')
    return value


def origin(value: str) -> str:
    p = urlsplit(value)
    if p.scheme != 'https' or not p.hostname or p.username or p.password or p.port not in (None, 443) or p.path not in ('', '/') or p.query or p.fragment:
        raise Refused('HTTPS site origin required')
    return f'https://{p.hostname}/'


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Journal:
    """SQLite on the existing Tisan data volume; short atomic transactions only."""
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sites (
                    tenant TEXT NOT NULL, site TEXT NOT NULL, config TEXT NOT NULL,
                    active TEXT, PRIMARY KEY(tenant,site));
                CREATE TABLE IF NOT EXISTS operations (
                    tenant TEXT NOT NULL, site TEXT NOT NULL, id TEXT NOT NULL,
                    action TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, result TEXT NOT NULL, details TEXT NOT NULL,
                    PRIMARY KEY(tenant,site,id));
            ''')

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=1)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def site(self, tenant: str, site: str) -> dict:
        with self.connect() as db:
            row = db.execute('SELECT config FROM sites WHERE tenant=? AND site=?', (tenant, site)).fetchone()
        if not row:
            raise Refused('site not registered')
        return json.loads(row['config'])

    def ensure_site(self, tenant: str, site: str) -> None:
        """A site is known to the journal from its first publish (Cloudflare review hosting)."""
        tenant, site = str(uuid.UUID(tenant)), identifier(site)
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO sites(tenant,site,config) VALUES(?,?,?)',
                       (tenant, site, json.dumps({'hosting': 'cloudflare-review'})))

    def register(self, tenant: str, site: str, config: dict) -> None:
        if config['staging'] == config['production']:
            raise Refused('separate applications required')
        config = {**config, 'url': origin(config['url'])}
        identifier(config['staging'])
        identifier(config['production'])
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            # Older journals registered a staging/production pair; one may belong to one site only.
            for row in db.execute('SELECT tenant,site,config,active FROM sites'):
                old = json.loads(row['config'])
                if (row['tenant'], row['site']) == (tenant, site):
                    if row['active'] or old != config:
                        raise Refused('registered site configuration is immutable')
                elif {old['staging'], old['production']} & {config['staging'], config['production']}:
                    raise Refused('application already registered')
            db.execute('INSERT OR IGNORE INTO sites(tenant,site,config) VALUES(?,?,?)', (tenant, site, json.dumps(config)))

    def get(self, tenant: str, site: str, operation: str) -> dict | None:
        with self.connect() as db:
            row = db.execute('SELECT * FROM operations WHERE tenant=? AND site=? AND id=?', (tenant, site, operation)).fetchone()
        if row:
            return {**dict(row), 'details': json.loads(row['details'])}
        return None

    def reserve(self, tenant: str, site: str, operation: str, action: str, actor: str, expected: str) -> None:
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT active FROM sites WHERE tenant=? AND site=?', (tenant, site)).fetchone()
            if not row:
                raise Refused('site not registered')
            if row['active']:
                raise Refused('site has an unresolved operation')
            stamp = now()
            db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,?)',
                       (tenant, site, operation, action, actor, stamp, stamp, 'checking', json.dumps({'expected': expected})))
            db.execute('UPDATE sites SET active=? WHERE tenant=? AND site=?', (operation, tenant, site))

    def update(self, tenant: str, site: str, operation: str, result: str, details: dict, *, terminal: bool = False) -> None:
        with self.connect() as db:
            db.execute('UPDATE operations SET result=?,details=?,updated_at=? WHERE tenant=? AND site=? AND id=?',
                       (result, json.dumps(details), now(), tenant, site, operation))
            if terminal:
                db.execute('UPDATE sites SET active=NULL WHERE tenant=? AND site=? AND active=?', (tenant, site, operation))

    def latest_recorded(self, tenant: str, site: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT id FROM operations WHERE tenant=? AND site=? AND result IN ('succeeded','failed') ORDER BY rowid DESC LIMIT 1", (tenant, site)).fetchone()
        return self.get(tenant, site, row['id']) if row else None

    def history(self, tenant: str, site: str) -> list[dict]:
        with self.connect() as db:
            ids = db.execute('SELECT id FROM operations WHERE tenant=? AND site=? ORDER BY rowid DESC LIMIT 100', (tenant, site)).fetchall()
        return [self.get(tenant, site, row['id']) for row in ids]


class CoolifyUnknown(Refused):
    """A mutation may have reached Coolify; callers must never retry it."""


class Coolify:
    def __init__(self, http: httpx.AsyncClient, base: str, token: str, *,
                 url_setting: str = "the Coolify URL setting",
                 token_setting: str = "the Coolify token setting") -> None:
        p = urlsplit(base)
        if p.scheme != 'https' or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ('', '/', '/api/v1', '/api/v1/'):
            raise Refused(f'{url_setting} must be an HTTPS API origin')
        if not token:
            raise Refused(f'{token_setting} is not set')
        self.http, self.base, self._token = http, base.rstrip('/').removesuffix('/api/v1'), token

    async def call(self, method: str, path: str, *, allow_list: bool = False,
                   mutation: bool = False, discard_response: bool = False, **kwargs: Any) -> dict | list:
        try:
            from agents.tisan import upstream
        except ModuleNotFoundError:
            import upstream
        try:
            r = await upstream.request(self.http, method, self.base + '/api/v1' + path,
                headers={'Authorization': 'Bearer ' + self._token}, follow_redirects=False, timeout=30, **kwargs)
            if mutation and r.status_code >= 500:
                raise CoolifyUnknown("Coolify mutation outcome unknown")
            if r.status_code >= 300:
                raise Refused('Coolify request failed')
            if discard_response:
                return {}
            data = r.json()
            if not isinstance(data, (dict, list) if allow_list else dict):
                raise Refused('Coolify response shape unavailable')
            return data
        except CoolifyUnknown:
            raise
        except Refused:
            if mutation:
                raise
            raise Refused("Coolify response unavailable") from None
        except (httpx.HTTPError, ValueError):
            if mutation:
                raise CoolifyUnknown("Coolify mutation outcome unknown") from None
            raise Refused('Coolify response unavailable') from None

    async def current(self, app: str, *, allow_failed: bool = False) -> dict:
        info = await self.call('GET', '/applications/' + identifier(app))
        settings = info.get('settings') or {}
        if info.get('uuid') != app or (not allow_failed and info.get('status') != 'running:healthy') or settings.get('is_auto_deploy_enabled') is not False:
            raise Refused('application must be healthy with automatic deployment disabled')
        history = await self.call('GET', '/deployments/applications/' + app, params={'take': 1, 'skip': 0})
        rows = history.get('deployments', [])
        if len(rows) != 1 or rows[0].get('status') not in (('failed', 'cancelled-by-user', 'cancelled') if allow_failed else ('finished',)) or rows[0].get('pull_request_id') != 0:
            raise Refused('latest application deployment must be finished')
        row = rows[0]
        # A build can fail before Coolify resolves HEAD; recovery is bound to
        # the acknowledged failed UUID and its still-pinned intended SHA.
        sha = commit(info.get('git_commit_sha', '') if allow_failed else row.get('commit', ''))
        # Pinning staging prevents a moving branch from being tested/promoted.
        if info.get('git_commit_sha') != sha:
            raise Refused('application must be pinned to its deployed full commit')
        return {'commit': sha, 'deployment': identifier(row['deployment_uuid']),
                'repository': info.get('git_repository'), 'base_directory': info.get('base_directory'),
                'build_pack': info.get('build_pack'), 'fqdn': info.get('fqdn')}
