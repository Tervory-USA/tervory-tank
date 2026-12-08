"""Keep each server's own Qdrant filled from the nightly encrypted snapshots (servers a and b).

Qdrant runs on both servers beside the database (founder, 8 Dec 2026: self-host). Postgres
holds every client record; Qdrant holds memory vectors that the nightly worker (backup.py
--primary-only) snapshots to R2 from the primary. This worker restores them:

  - on the standby server, every night at 04:00 UTC (after the 02:00 backups), so a takeover
    starts with at most a day-old memory;
  - on either server, when its Qdrant has no collection at all (a new or rebuilt server) and
    a snapshot exists.

It reads the same backups restore-to-managed reads (UPLOADS, or the ZA Zenas bucket with
--owner zenas) and decrypts them with BACKUP_AGE_KEY, which the release writes to a file only
this container sees. Logs are one JSON line per action ("kind": "qdrant-follow").
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / 'ops'))
sys.path.insert(0, str(_ROOT / 'jobs' / 'train'))
from backup import is_standby, qdrant_configuration  # noqa: E402
from r2_archive import PLATFORM_TENANT, Storage, restore_archive  # noqa: E402
import restore_target  # noqa: E402

FOLLOW_HOUR_UTC = 4
CHECK_S = 600


def say(**fields) -> None:
    print(json.dumps({'kind': 'qdrant-follow', **fields}, sort_keys=True), flush=True)


def identity_file(directory: Path) -> Path:
    key = os.environ.get('BACKUP_AGE_KEY', '').strip()
    if not key.startswith('AGE-SECRET-KEY-1'):
        raise SystemExit('BACKUP_AGE_KEY is not an age identity')
    path = directory / 'identity'
    path.write_text(key + '\n')
    path.chmod(0o600)
    return path


def local_qdrant() -> restore_target.Qdrant:
    base, api_key, _ = qdrant_configuration()
    return restore_target.Qdrant(base, {'api-key': api_key})


def collections(qdrant: restore_target.Qdrant) -> list[str]:
    body = qdrant.request('GET', '/collections').json()
    return sorted(item['name'] for item in body['result']['collections'])


async def newest_snapshots(store) -> dict[str, dict]:
    public = store.owner == 'zenas'
    prefix = store._prefix(PLATFORM_TENANT, 'backups', public=public)
    entries = restore_target.catalogue(await store.objects(PLATFORM_TENANT, 'backups', public=public), prefix)
    newest: dict[str, dict] = {}
    for entry in entries:  # ascending: the newest of each collection wins
        if entry['collection']:
            newest[entry['collection']] = entry
    return newest


async def restore_all(owner: str, qdrant: restore_target.Qdrant) -> int:
    store = Storage(owner)
    try:
        snapshots = await newest_snapshots(store)
        if not snapshots:
            return 0
        with tempfile.TemporaryDirectory(prefix='qdrant-follow-') as directory:
            folder = Path(directory)
            identity = identity_file(folder)
            for name, entry in sorted(snapshots.items()):
                encrypted, plain = folder / 'snapshot.age', folder / 'snapshot'
                await restore_archive(store, entry['name'], encrypted, 'backups', tenant_id=PLATFORM_TENANT,
                                      public=owner == 'zenas')
                await asyncio.to_thread(restore_target.decrypt, encrypted, plain, identity)
                await asyncio.to_thread(qdrant.upload, name, plain)
                encrypted.unlink(missing_ok=True)
                plain.unlink(missing_ok=True)
                say(event='restored', collection=name, date=entry['date'])
        return len(snapshots)
    finally:
        await store.close()


async def follow(owner: str, once: bool = False) -> None:
    last_night = 0.0
    while True:
        try:
            qdrant = local_qdrant()
            empty = not await asyncio.to_thread(collections, qdrant)
            standby = await asyncio.to_thread(is_standby)
            now = time.time()
            nightly = (standby and datetime.now(timezone.utc).hour == FOLLOW_HOUR_UTC
                       and now - last_night > 20 * 3600)
            if empty or nightly:
                count = await restore_all(owner, qdrant)
                if nightly:
                    last_night = now
                say(event='done', reason='empty' if empty else 'nightly', collections=count, standby=standby)
        except Exception as exc:  # one bad night must not stop the next
            reason = str(exc) if isinstance(exc, restore_target.RestoreError) else type(exc).__name__
            say(event='failed', reason=reason[:200])
        if once:
            return
        await asyncio.sleep(CHECK_S)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--owner', choices=['uploads', 'zenas'], default='uploads')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    asyncio.run(follow(args.owner, args.once))
