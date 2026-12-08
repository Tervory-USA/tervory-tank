"""Go-live handover: the reviewed build, packaged for the client's own hosting account.

Founder, 7 Dec 2026: generated sites are hosted on tervory-client-sites for review
and testing. At go-live each site moves to the client's own hosting under their
own account. Managed hosting by Tervory is a later paid add-on; the existing
promotion route stays for that and is not the default go-live path.

A handover packages exactly the stored build the client reviewed: the latest
build whose staging publish succeeded. Nothing is rebuilt, and no Tervory
setting, key or credential is placed in the package.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import tarfile
import uuid
from pathlib import Path

from fastapi import Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

HOSTING_GUIDE = """# Hosting your website

This folder is your complete website. It is yours: put it on any hosting
account you own. Nothing in it connects back to Tervory.

## What it needs

- A Cloudflare account of your own (the free plan is enough to start).
- Node.js 22 or newer on the computer you deploy from.

The site is a Next.js app built for Cloudflare Workers with OpenNext. Contact
enquiries and quote requests are kept in your own Cloudflare D1 database.

## Put it online

1. Put this folder in a Git repository you own, or keep it on your computer.
2. Run `npm ci`, then `npx wrangler login` and sign in to your Cloudflare account.
3. Create the database: `npx wrangler d1 create <name>`, using the name in
   `wrangler.jsonc`. Copy the `database_id` it prints into `wrangler.jsonc`.
4. Create its tables: `npx wrangler d1 migrations apply SITE_DB --remote`.
5. Deploy: `npm run cf:deploy`. Wrangler prints your site's address.
6. Point your domain at it in the Cloudflare dashboard (Workers, your site,
   Settings, Domains and routes).

## Contact and quote requests

They are saved in the D1 database, never emailed or sent to Tervory. Read them
in the Cloudflare dashboard (D1, your database, Console), for example
`SELECT * FROM enquiries ORDER BY received DESC`. Each sender may send ten
requests in ten minutes, and the site a hundred.

## Checking it

`tervory-handover.json` lists every file with its SHA-256 fingerprint. It is the
same build you reviewed on your preview address.
"""


class HandoverRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tenant_id: uuid.UUID
    slug: str = Field(pattern=r'^[a-z0-9-]{1,100}$')
    build: int = Field(gt=0, le=2147483647)


def reviewed(journal, tenant: str, slug: str) -> dict | None:
    """The latest build whose staging publish succeeded, which is what the client reviewed."""
    with journal.connect() as db:
        row = db.execute("SELECT details FROM operations WHERE tenant=? AND site=? "
                         "AND action='publish' AND result='succeeded' "
                         "ORDER BY updated_at DESC,rowid DESC LIMIT 1", (tenant, slug)).fetchone()
    if row is None:
        return None
    details = json.loads(row['details'])
    number = details.get('expected', '').removeprefix('build:')
    if not number.isdigit():
        return None
    return {'build': int(number), 'commit': details.get('commit', ''), 'url': details.get('url', '')}


def _record(journal, row: dict) -> None:
    with journal.connect() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS handovers (
            tenant TEXT NOT NULL, site TEXT NOT NULL, build INTEGER NOT NULL,
            commit_sha TEXT NOT NULL, sha256 TEXT NOT NULL, actor TEXT NOT NULL,
            created_at TEXT NOT NULL, PRIMARY KEY(tenant,site,build))''')
        db.execute('INSERT OR REPLACE INTO handovers VALUES(?,?,?,?,?,?,?)',
                   (row['tenant_id'], row['slug'], row['build'], row['commit'], row['sha256'],
                    row['actor'], row['created_at']))


def handovers(journal, tenant: str, slug: str) -> list[dict]:
    with journal.connect() as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handovers'").fetchone()
        if not exists:
            return []
        rows = db.execute('SELECT build,commit_sha,sha256,created_at FROM handovers '
                          'WHERE tenant=? AND site=? ORDER BY build DESC', (tenant, slug)).fetchall()
    return [{'build': r['build'], 'commit': r['commit_sha'], 'sha256': r['sha256'],
             'created_at': r['created_at']} for r in rows]


def target(root: Path, tenant: str, slug: str, build: int) -> Path:
    return root / 'handovers' / tenant / slug / f'{build}.tar.gz'


def package(core, journal, root: Path, tenant: str, slug: str, build: int, actor: str) -> dict:
    """Write the client's package for the reviewed build; refuse any other build."""
    try:
        from agents.tisan import publish
    except ModuleNotFoundError:
        import publish
    review = reviewed(journal, tenant, slug)
    if review is None:
        raise core.Refused('site has not been reviewed on its preview address')
    if review['build'] != build:
        raise core.Refused('only the reviewed build can be handed over')
    stored = publish.stored_build(root, tenant, slug, build)
    names = sorted(stored['files'])
    if 'HOSTING.md' in stored['files'] or 'tervory-handover.json' in stored['files']:
        raise core.Refused('build already holds a handover file')
    contents = {name: base64.b64decode(stored['files'][name]['content']) for name in names}
    record = {'schema': 'tervory.handover/1', 'slug': slug, 'build': build,
              'commit': core.commit(review['commit']), 'reviewed_at': core.origin(review['url']),
              'files': {name: hashlib.sha256(contents[name]).hexdigest() for name in names}}
    extra = {'HOSTING.md': HOSTING_GUIDE.encode(),
             'tervory-handover.json': json.dumps(record, indent=2, sort_keys=True).encode() + b'\n'}
    path = target(root, tenant, slug, build)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.partial')
    with tarfile.open(temporary, 'w:gz') as archive:
        for name in [*names, *extra]:
            data = contents.get(name, extra.get(name))
            info = tarfile.TarInfo(f'{slug}/{name}')
            info.size, info.mtime = len(data), 0
            info.mode = 0o755 if stored['files'].get(name, {}).get('mode') == '100755' else 0o644
            archive.addfile(info, io.BytesIO(data))
    os.replace(temporary, path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    row = {'tenant_id': tenant, 'slug': slug, 'build': build, 'commit': record['commit'],
           'sha256': digest, 'actor': actor, 'created_at': core.now()}
    _record(journal, row)
    return {'build': build, 'commit': record['commit'], 'reviewed_at': record['reviewed_at'],
            'sha256': digest, 'bytes': path.stat().st_size, 'files': len(names) + len(extra),
            'download': f'/handover/download?tenant_id={tenant}&slug={slug}&build={build}'}


def mount(app, core):
    def authorize(key, actor):
        expected = os.environ.get('TANK_KEY', '')
        founders = {p.strip() for p in os.environ.get('TERVORY_ADMIN_USER_IDS', '').split(',') if p.strip()}
        if not expected or not key or not hmac.compare_digest(key.encode(), expected.encode()) or actor not in founders:
            raise HTTPException(404, 'not found')

    def root():
        return Path(os.environ.get('DATA_DIR', '/data'))

    def journal():
        return core.Journal(root() / 'promotion.sqlite3')

    @app.post('/handover')
    async def create(body: HandoverRequest, x_tank_key: str = Header(default=''), x_tervory_admin: str = Header(default='')):
        authorize(x_tank_key, x_tervory_admin)
        try:
            return package(core, journal(), root(), str(body.tenant_id), body.slug, body.build, x_tervory_admin)
        except core.Refused as error:
            raise HTTPException(409, str(error)) from None
        except (ValueError, OSError, KeyError, tarfile.TarError):
            raise HTTPException(409, 'The reviewed build could not be packaged.') from None

    @app.get('/handover/history')
    async def history(tenant_id: uuid.UUID, slug: str = Query(pattern=r'^[a-z0-9-]{1,100}$'),
                      x_tank_key: str = Header(default=''), x_tervory_admin: str = Header(default='')):
        authorize(x_tank_key, x_tervory_admin)
        return {'reviewed': reviewed(journal(), str(tenant_id), slug),
                'handovers': handovers(journal(), str(tenant_id), slug)}

    @app.get('/handover/download')
    async def download(tenant_id: uuid.UUID, slug: str = Query(pattern=r'^[a-z0-9-]{1,100}$'),
                       build: int = Query(gt=0, le=2147483647),
                       x_tank_key: str = Header(default=''), x_tervory_admin: str = Header(default='')):
        authorize(x_tank_key, x_tervory_admin)
        tenant = str(tenant_id)
        recorded = {row['build']: row for row in handovers(journal(), tenant, slug)}
        path = target(root(), tenant, slug, build)
        if build not in recorded or path.is_symlink() or not path.is_file():
            raise HTTPException(404, 'not found')
        if not hmac.compare_digest(hashlib.sha256(path.read_bytes()).hexdigest(), recorded[build]['sha256']):
            raise HTTPException(409, 'Handover package changed; create it again.')
        return FileResponse(path, media_type='application/gzip', filename=f'{slug}-build-{build}.tar.gz')
