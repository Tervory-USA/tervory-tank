"""Tervor on our own GPU: registry pins for one base, its adapters and an optional draft.

Nothing here picks a model. The founder pins the base (and, for speculative decoding, a
draft) by artifact, revision and sha256; an adapter can be pinned only when its registered
model card names that same base and revision. The GPU server's settings are printed from
these pins, never written by hand:

  TERVOR_GPU_BASE      {"artifact","revision","sha256"} of the approved base
  TERVOR_GPU_DRAFT     the same for the optional draft model ({} when none is pinned)
  TERVOR_GPU_ADAPTERS  [{"model","tenant_id","artifact","revision","sha256"}, ...]

LiteLLM generates one roster row per adapter from them (litellm/engine_config.py), and
tervor_serving.register accepts a 'vllm-lora' candidate only when its spec equals the pin.

  python tervor_gpu.py pin-base --artifact ORG/NAME --revision SHA40 --sha256 SHA64
  python tervor_gpu.py pin-draft --artifact ORG/NAME --revision SHA40 --sha256 SHA64
  python tervor_gpu.py pin --tenant UUID --model ID --artifact ORG/NAME --revision SHA40 --sha256 SHA64
  python tervor_gpu.py settings --tenant UUID [--tenant UUID ...]
(DATABASE_URL names the database; no value is ever printed but the three settings above.)
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from uuid import UUID

import tervor_registry

PLATFORM = UUID('00000000-0000-0000-0000-000000000001')
TASK = 'tervor.gpu'
_NAME = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-')
REVISION = re.compile(r'[a-f0-9]{40}\Z')
SHA256 = re.compile(r'[a-f0-9]{64}\Z')


def enabled() -> bool:
    return os.environ.get('TERVOR_GPU_SERVING_ENABLED') == 'true'


def artifact_name(value) -> bool:
    """ORG/NAME: two parts of letters, digits, '.', '_' or '-', each starting with a letter or
    digit, at most 200 characters. Checked without a regular expression (linear, no backtracking)."""
    if not isinstance(value, str) or len(value) > 200:
        return False
    parts = value.split('/')
    return len(parts) == 2 and all(part and part[0] not in '._-' and set(part) <= _NAME and part != '..'
                                   for part in parts)


def checked(artifact: str, revision: str, sha256: str) -> dict:
    """An artifact is a Hugging Face repository at an exact commit, with the digest of its files."""
    if not artifact_name(artifact):
        raise ValueError('Artifact must be ORG/NAME')
    if not REVISION.fullmatch(revision or ''):
        raise ValueError('Revision must be a full 40-character commit')
    if not SHA256.fullmatch(sha256 or ''):
        raise ValueError('sha256 must be 64 lowercase hex characters')
    return dict(artifact=artifact, revision=revision, sha256=sha256)


def artifact_sha256(path: Path) -> str:
    """The digest the GPU server checks before it loads an artifact.

    A file: sha256 of its bytes. A folder: sha256 over "relative/path NUL file-sha256 LF" for
    every file in path order, leaving out the download tool's own .cache folder. Links are
    refused. ops/servers/gpu/tervor_vllm.py holds the same function (tests compare them)."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError('Artifacts cannot be links')
    if path.is_file():
        return _file_sha(path)
    lines = []
    for item in sorted(path.rglob('*'), key=lambda p: p.relative_to(path).as_posix()):
        rel = item.relative_to(path).as_posix()
        if rel == '.cache' or rel.startswith('.cache/'):
            continue
        if item.is_symlink():
            raise ValueError('Artifacts cannot hold links')
        if item.is_file():
            lines.append(f'{rel}\0{_file_sha(item)}\n')
    if not lines:
        raise ValueError('Artifact folder is empty')
    return hashlib.sha256(''.join(lines).encode()).hexdigest()


def _file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def serving_spec(adapter: dict, base: dict) -> dict:
    """The tervor_serving spec of one adapter; LiteLLM declares exactly this on its row."""
    return dict(kind='vllm-lora', artifact=adapter['artifact'], sha256=adapter['sha256'],
                revision=adapter['revision'], base_sha256=base['sha256'], min_replicas=0)


async def _log(conn, action: str, detail: dict, by_user: str) -> None:
    await conn.execute('''INSERT INTO tank.policy_log(task_type,action,by_user,detail)
        VALUES($1,$2,$3,$4::jsonb)''', TASK, action, by_user, tervor_registry.encoded(detail))


async def _latest(conn, action: str, **match) -> dict | None:
    value = await conn.fetchval('''SELECT detail FROM tank.policy_log WHERE task_type=$1 AND action=$2
        AND detail @> $3::jsonb ORDER BY created_at DESC, id DESC LIMIT 1''',
        TASK, action, tervor_registry.encoded(match))
    return json.loads(value) if isinstance(value, str) else value


async def base(conn) -> dict | None:
    found = await _latest(conn, 'base', tenant_id=str(PLATFORM))
    return None if found is None else checked(found['artifact'], found['revision'], found['sha256'])


async def draft(conn) -> dict | None:
    found = await _latest(conn, 'draft', tenant_id=str(PLATFORM))
    return None if found is None else checked(found['artifact'], found['revision'], found['sha256'])


async def pin_base(conn, artifact: str, revision: str, sha256: str, *, by_user: str = 'founder') -> dict:
    """The founder's approval of the one base the GPU server loads.

    Only a founder-approved Tervor Code base at its recorded commit (tervor_base): Qwen3.8-27B,
    or Qwen3-Coder-Next after it wins the sealed bake-off."""
    value = checked(artifact, revision, sha256)
    import tervor_base
    tervor_base.code_base({tervor_base.MODEL: artifact, tervor_base.REVISION: revision})
    if await base(conn) != value:
        await _log(conn, 'base', {**value, 'tenant_id': str(PLATFORM)}, by_user)
    return value


async def pin_draft(conn, artifact: str, revision: str, sha256: str, *, by_user: str = 'founder') -> dict:
    value = checked(artifact, revision, sha256)
    current = await base(conn)
    if current and current['sha256'] == value['sha256']:
        raise ValueError('The draft cannot be the base itself')
    if await draft(conn) != value:
        await _log(conn, 'draft', {**value, 'tenant_id': str(PLATFORM)}, by_user)
    return value


async def pinned(conn, tenant: UUID, model_id: str) -> dict | None:
    found = await _latest(conn, 'adapter', tenant_id=str(tenant), model=model_id)
    if found is None:
        return None
    return dict(model=model_id, tenant_id=str(tenant),
                **checked(found['artifact'], found['revision'], found['sha256']), base_sha256=found['base_sha256'])


async def pin(conn, tenant: UUID, model_id: str, artifact: str, revision: str, sha256: str, *,
              by_user: str = 'founder') -> dict:
    """Pin one trained adapter. Immutable: a model id keeps the artifact it was pinned with."""
    UUID(str(tenant))
    value = checked(artifact, revision, sha256)
    model = await tervor_registry.get(conn, tenant, model_id)
    if model is None:
        raise ValueError('Model is not registered for this tenant')
    if model['rung'] != 'own-trained':
        raise ValueError('GPU adapters are own-trained models')
    approved = await base(conn)
    if approved is None:
        raise ValueError('The founder has not pinned a base yet')
    card = model['model_card']
    if card.get('base') != approved['artifact'] or card.get('base_revision') != approved['revision']:
        raise ValueError('The adapter was trained on a different base than the approved one')
    if sha256 == approved['sha256']:
        raise ValueError('An adapter cannot have the base checkpoint digest')
    existing = await pinned(conn, tenant, model_id)
    want = dict(model=model_id, tenant_id=str(tenant), **value, base_sha256=approved['sha256'])
    if existing is not None:
        if existing != want:
            raise ValueError('This model is already pinned to a different artifact')
        return existing
    await _log(conn, 'adapter', want, by_user)
    return want


async def settings(conn, tenants: list[UUID]) -> dict[str, str]:
    """The three GPU settings, one line of JSON each, from the pins alone."""
    approved = await base(conn)
    if approved is None:
        raise ValueError('The founder has not pinned a base yet')
    adapters, seen = [], set()
    for tenant in tenants:
        rows = await conn.fetch('''SELECT DISTINCT detail->>'model' AS model FROM tank.policy_log
            WHERE task_type=$1 AND action='adapter' AND detail->>'tenant_id'=$2 ORDER BY 1''', TASK, str(tenant))
        for row in rows:
            found = await pinned(conn, tenant, row['model'])
            if found is None or found['base_sha256'] != approved['sha256']:
                continue  # trained on an earlier base: retrain, never served on this one
            if found['model'] in seen:
                raise ValueError(f'Two tenants pin the same model id {found["model"]}; serving names must be unique')
            seen.add(found['model'])
            adapters.append({k: found[k] for k in ('model', 'tenant_id', 'artifact', 'revision', 'sha256')})
    spare = await draft(conn)
    encode = tervor_registry.encoded
    return {'TERVOR_GPU_BASE': encode(approved), 'TERVOR_GPU_DRAFT': encode(spare or {}),
            'TERVOR_GPU_ADAPTERS': encode(sorted(adapters, key=lambda a: a['model']))}


async def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description='Tervor GPU pins and settings')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('pin-base', 'pin-draft', 'pin'):
        p = sub.add_parser(name)
        if name == 'pin':
            p.add_argument('--tenant', required=True, type=UUID)
            p.add_argument('--model', required=True)
        p.add_argument('--artifact', required=True)
        p.add_argument('--revision', required=True)
        p.add_argument('--sha256', required=True)
    p = sub.add_parser('settings')
    p.add_argument('--tenant', required=True, action='append', type=UUID)
    args = parser.parse_args(argv)
    import asyncpg
    url = os.environ.get('DATABASE_URL', '')
    if not url:
        raise SystemExit('DATABASE_URL is not set')
    conn = await asyncpg.connect(url)
    try:
        if args.command == 'pin-base':
            print(tervor_registry.encoded(await pin_base(conn, args.artifact, args.revision, args.sha256)))
        elif args.command == 'pin-draft':
            print(tervor_registry.encoded(await pin_draft(conn, args.artifact, args.revision, args.sha256)))
        elif args.command == 'pin':
            print(tervor_registry.encoded(await pin(conn, args.tenant, args.model, args.artifact,
                                                    args.revision, args.sha256)))
        else:
            for name, value in (await settings(conn, args.tenant)).items():
                print(f'{name}={value}')
    finally:
        await conn.close()
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(_main(sys.argv[1:])))
