"""Publish stored builds through Tank, then wait for their Cloudflare review deploy.

Founder, 7 Dec 2026: tervory-client-sites hosts each site for review and testing; at go-live
the reviewed build is handed over to the client's own hosting (handover.py).
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import hashlib
import json
import os
import tarfile
import uuid
from pathlib import Path, PurePosixPath

import httpx
from fastapi import Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

MAX_BYTES = 24 * 1024 * 1024


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tenant_id: uuid.UUID
    slug: str = Field(pattern=r'^[a-z0-9-]{1,100}$')
    build: int = Field(gt=0, le=2147483647)
    operation_id: uuid.UUID


def stored_build(root: Path, tenant: str, slug: str, number: int) -> dict:
    """Read regular files without extracting any archive paths to disk."""
    folder = root / 'builds' / tenant / slug
    files = {}
    total = 0
    manifest_path, archive_path = folder / f'{number}.json', folder / f'{number}.tar.gz'
    for path in (manifest_path, archive_path):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve() / "builds" / tenant / slug):
            raise ValueError('invalid stored build')
    if manifest_path.stat().st_size > 1024 * 1024 or archive_path.stat().st_size > MAX_BYTES:
        raise ValueError('stored build too large')
    manifest = json.loads(manifest_path.read_text())
    if (manifest.get('ok') is not True or manifest.get('slug') != slug or manifest.get('build') != number
            or not manifest.get('checks') or any(c.get('ok') is not True for c in manifest['checks'])
            or manifest.get('detail')):
        raise ValueError('stored build did not pass')
    try:
        from agents.tisan import repo_scan
    except ModuleNotFoundError:
        import repo_scan
    repo_scan.receipt(manifest, tenant, hashlib.sha256(archive_path.read_bytes()).hexdigest())
    with tarfile.open(archive_path, 'r:gz') as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if (not member.isfile() or path.is_absolute() or '..' in path.parts or '.git' in path.parts
                    or str(path) != member.name or '\\' in member.name or member.name in files
                    or len(files) >= 5000 or member.size > MAX_BYTES):
                raise ValueError('invalid archive member')
            total += member.size
            if total > MAX_BYTES:
                raise ValueError('stored build too large')
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError('missing archive member')
            files[member.name] = {'content': base64.b64encode(stream.read()).decode('ascii'),
                                  'mode': '100755' if member.mode & 0o111 else '100644'}
    if not files or sorted(files) != sorted(manifest['files']):
        raise ValueError('manifest differs from archive')
    return {'manifest': manifest, 'files': files}


class Publisher:
    """One publish = one Git commit on the site branch + one review deploy of exactly that commit."""

    def __init__(self, core, journal, http, root: Path, tank_url: str, key: str, identity_proof=None):
        self.core, self.journal, self.http = core, journal, http
        self.root, self.tank_url, self.key = root, tank_url.rstrip('/'), key
        self.identity_proof = dict(identity_proof or {})

    async def _tank(self, path: str, actor: str, tenant: str, body: dict, timeout: float):
        try:
            from agents.tisan import upstream
        except ModuleNotFoundError:
            import upstream
        return await upstream.post(self.http, self.tank_url + path,
            headers={'X-Tank-Key': self.key, 'X-Tervory-Admin': actor, 'X-Tervory-Tenant': tenant,
                     **self.identity_proof}, json=body, timeout=timeout)

    async def run(self, body: PublishRequest, actor: str) -> dict:
        tenant, site, operation = str(body.tenant_id), body.slug, str(body.operation_id)
        expected = f'build:{body.build}'
        previous = self.journal.get(tenant, site, operation)
        if previous:
            if previous['action'] != 'publish' or previous['actor'] != actor or previous['details']['expected'] != expected:
                raise self.core.Refused('operation identity changed')
            return previous
        self.journal.ensure_site(tenant, site)
        self.journal.reserve(tenant, site, operation, 'publish', actor, expected)
        details = {'expected': expected}
        mutation = False
        try:
            build = stored_build(self.root, tenant, site, body.build)
            # Reserve before Git writes too: an uncertain acknowledgement must not create a second commit.
            self.journal.update(tenant, site, operation, 'committing', details)
            mutation = True
            response = await self._tank('/v1/tisan/publish/git', actor, tenant,
                                        {**build, 'tenant_id': tenant, 'slug': site}, 240)
            if response.status_code != 200:
                raise self.core.Refused('Git commit unavailable')
            sha = self.core.commit(response.json()['commit'])
            details['commit'] = sha
            self.journal.update(tenant, site, operation, 'submitting', details)
            response = await self._tank('/v1/tisan/publish/review', actor, tenant,
                                        {'tenant_id': tenant, 'slug': site, 'commit': sha}, 60)
            if response.status_code != 200:
                raise self.core.Refused('review deploy unavailable')
            run = response.json().get('run')
            if type(run) is not int or run < 1:
                raise self.core.Refused('review deploy acknowledgement mismatch')
            details['deployment'] = run
            self.journal.update(tenant, site, operation, 'pending', details)
        except (ValueError, TypeError, KeyError, AttributeError, OSError, tarfile.TarError, httpx.HTTPError):
            # A review deploy only replaces the review site, so an uncertain outcome releases the
            # site: the founder can publish again (a new commit and a new deploy) after checking it.
            self.journal.update(tenant, site, operation, 'unknown' if mutation else 'refused', details, terminal=True)
        return self.journal.get(tenant, site, operation)

    async def status(self, body: PublishRequest, actor: str) -> dict:
        tenant, site, operation = str(body.tenant_id), body.slug, str(body.operation_id)
        row = self.journal.get(tenant, site, operation)
        if (not row or row['action'] != 'publish' or row['actor'] != actor
                or row['details']['expected'] != f'build:{body.build}'):
            raise self.core.Refused('operation identity differs')
        if row['result'] != 'pending':
            return row
        details = row['details']
        response = await self._tank('/v1/tisan/publish/review/status', actor, tenant,
            {'tenant_id': tenant, 'slug': site, 'commit': details['commit'], 'run': details['deployment']}, 60)
        if response.status_code != 200:
            raise self.core.Refused('review deploy status unavailable')
        result = response.json()
        if result.get('run') != details['deployment'] or result.get('status') not in ('pending', 'failed', 'succeeded'):
            self.journal.update(tenant, site, operation, 'unknown', details, terminal=True)
        elif result['status'] == 'succeeded':
            details['url'] = self.core.origin(result.get('url', ''))
            self.journal.update(tenant, site, operation, 'succeeded', details, terminal=True)
        elif result['status'] == 'failed':
            self.journal.update(tenant, site, operation, 'failed', details, terminal=True)
        return self.journal.get(tenant, site, operation)


def mount(app, core):
    @app.get('/publish/latest')
    async def latest(tenant_id: uuid.UUID, slug: str = Query(pattern=r'^[a-z0-9-]{1,100}$'),
                     x_tank_key: str = Header(default='')):
        expected = os.environ.get('TANK_KEY', '')
        if not expected or not x_tank_key or not hmac.compare_digest(x_tank_key.encode(), expected.encode()):
            raise HTTPException(404, 'not found')
        journal = core.Journal(Path(os.environ.get('DATA_DIR', '/data')) / 'promotion.sqlite3')
        with journal.connect() as db:
            row = db.execute("SELECT details FROM operations WHERE tenant=? AND site=? "
                             "AND action='publish' AND result='succeeded' "
                             "ORDER BY updated_at DESC,rowid DESC LIMIT 1", (str(tenant_id), slug)).fetchone()
        if row is None:
            return {'status': 'unavailable'}
        details = json.loads(row['details'])
        number = details.get('expected', '').removeprefix('build:')
        if not number.isdigit() or int(number) < 1:
            raise HTTPException(503, 'not found')
        return {'status': 'succeeded', 'build': int(number), 'commit': core.commit(details['commit']),
                'url': core.origin(details['url'])}

    async def call(body, key, actor, action, request):
        expected = os.environ.get('TANK_KEY', '')
        founders = {p.strip() for p in os.environ.get('TERVORY_ADMIN_USER_IDS', '').split(',') if p.strip()}
        if not expected or not key or not hmac.compare_digest(key.encode(), expected.encode()) or actor not in founders:
            raise HTTPException(404, 'not found')
        try:
            root = Path(os.environ.get('DATA_DIR', '/data'))
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http:
                service = Publisher(core, core.Journal(root / 'promotion.sqlite3'), http, root, os.environ.get('TANK_URL', 'http://tank:8000'), key,
                    {name: request.headers[name] for name in ('authorization', 'x-trigger-signin-token', 'x-trigger-signin-org', 'x-mobile-session')
                     if name in request.headers})
                if action == 'status':
                    return await service.status(body, actor)
                row = await service.run(body, actor)
                # Wait for this acknowledged review deploy; a timeout stays pending and is polled, never resubmitted.
                deadline = asyncio.get_running_loop().time() + 780
                while row['result'] == 'pending' and asyncio.get_running_loop().time() < deadline:
                    row = await service.status(body, actor)
                    if row['result'] == 'pending':
                        await asyncio.sleep(5)
                return row
        except (ValueError, OSError, httpx.HTTPError):
            raise HTTPException(503, 'Publish could not be confirmed; inspect its operation status.') from None

    @app.post('/publish/build')
    async def publish(body: PublishRequest, request: Request, x_tank_key: str = Header(default=''), x_tervory_admin: str = Header(default='')):
        return await call(body, x_tank_key, x_tervory_admin, 'build', request)

    @app.post('/publish/status')
    async def status(body: PublishRequest, request: Request, x_tank_key: str = Header(default=''), x_tervory_admin: str = Header(default='')):
        return await call(body, x_tank_key, x_tervory_admin, 'status', request)
