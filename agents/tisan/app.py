"""Tisan: the developer and designer. A ping job, a five-minute heartbeat, the project scaffold, and the Figma reader."""

from __future__ import annotations

import importlib.util
import asyncio
import hashlib
import logging
import os
import sys
from pathlib import Path
from typing import Any

from chassis.app import create_app
from chassis.jobs import JobContext

AGENT = os.environ.get("AGENT_NAME", "tisan")
# Platform tenant. The heartbeat is the box checking itself, not a client's work.
HEARTBEAT_TENANT = "00000000-0000-0000-0000-000000000001"

log = logging.getLogger("agent")
_scaffold = None
_figma = None


def _load_beside(cache: dict[str, Any], key: str, filename: str) -> Any:
    if key in cache:
        return cache[key]
    path = Path(__file__).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"{filename} is missing")
    module = importlib.util.module_from_spec(spec)
    # Pydantic resolves route annotations through the defining module.
    sys.modules[key] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(key, None)
        raise
    cache[key] = module
    return module


def _scaffold_module():
    """Load the scaffold from beside this file. The image copies both to /app."""
    global _scaffold
    if _scaffold is None:
        _scaffold = {}
    return _load_beside(_scaffold, "tisan_scaffold", "scaffold.py")


async def ping(ctx: JobContext) -> dict:
    result: dict = {"pong": True, "agent": ctx.agent}
    if ctx.input.get("heartbeat"):
        # The same text every time, so Hermes folds it into one memory and
        # counts it (seen). A Hermes outage must not fail the heartbeat.
        try:
            saved = await asyncio.wait_for(ctx.memory.remember(
                ctx.tenant_id,
                f"{ctx.agent} heartbeat",
                "heartbeat",
                "schedule:*/5",
                index=False,
            ), timeout=30)
            seen = saved.get('seen')
            if seen is not None and (type(seen) is not int or seen < 0):
                raise ValueError('heartbeat unavailable')
            result["heartbeats_seen"] = seen
        except Exception as exc:  # noqa: BLE001 — class name only, never the message
            log.warning("heartbeat memory failed (%s)", type(exc).__name__)
            result["memory"] = "unreachable"
    return result


async def scaffold(ctx: JobContext) -> dict:
    """Build one site for this job's tenant. The tenant comes from the job, not the brief."""
    if not await _approved_build(ctx):
        return {'ok': False, 'refused': True, 'detail': 'approved page required'}
    module = _scaffold_module()
    result = await module.execute(ctx.input, str(ctx.tenant_id))
    scanner = _load_beside(_figma_cache(), "tisan_repo_scan", "repo_scan.py")
    result = await scanner.attach(result, str(ctx.tenant_id))
    if result.get("ok") is True and result.get("slug"):
        from chassis.events import publish
        await publish(str(ctx.tenant_id), "tisan.build.ready", str(ctx.job_id), {
            "job_id": str(ctx.job_id), "site_id": hashlib.sha256(result["slug"].encode()).hexdigest()})
    return result


async def figma(ctx: JobContext) -> dict:
    """Read the recorded Figma page for this job's tenant. No call leaves the room."""
    module = _load_beside(_figma_cache(), "tisan_figma", "figma.py")
    return await module.execute(ctx.input, str(ctx.tenant_id), live=False)


def _figma_cache() -> dict[str, Any]:
    global _figma
    if _figma is None:
        _figma = {}
    return _figma


# Twenty minutes for local checks plus the bounded R5 repo scan. Ping and every other agent stay on the chassis default.
SCAFFOLD_TIMEOUT_S = 1200

async def _approved_build(ctx: JobContext) -> bool:
    pool = getattr(app.state, 'pool', None)
    if pool is None:
        # Standalone handler calls have no orchestration store. The running
        # room configures its pool before starting the job loop.
        return True
    module = _load_beside(_figma_cache(), 'tisan_pipeline_room', 'pipeline.py')
    loader = lambda key, filename: _load_beside(_figma_cache(), key, filename)
    service = module.service(ctx, pool, loader, Path(os.environ.get('DATA_DIR', '/data')))
    try:
        approval = await service.approved_page(str(ctx.tenant_id), ctx.input.get('page_id'))
        source = ctx.input.get('figma')
        if source is not None and (not isinstance(source, dict)
                or source.get('file_key') != approval['figma_file_id']
                or source.get('node_id') != approval['figma_frame_id']):
            return False
        ctx.input = {**ctx.input, 'figma': {**(source or {}),
            'file_key': approval['figma_file_id'], 'node_id': approval['figma_frame_id']}}
        return True
    except (ValueError, OSError, HTTPException):
        return False


async def build(ctx: JobContext) -> dict:
    if not await _approved_build(ctx):
        return {'ok': False, 'refused': True, 'detail': 'approved page required'}
    return await _load_beside(_figma_cache(), 'tisan_builder', 'builder.py').handle(ctx)


async def pipeline(ctx: JobContext) -> dict:
    await _load_beside({}, 'tisan_job_owner', 'plan_jobs.py').owner(app.state.pool, ctx)
    ctx.input = {**ctx.input, 'memory_user': ctx.user_id}
    module = _load_beside(_figma_cache(), 'tisan_pipeline_room', 'pipeline.py')
    root = Path(os.environ.get('DATA_DIR', '/data'))
    loader = lambda key, filename: _load_beside(_figma_cache(), key, filename)
    service = module.service(ctx, app.state.pool, loader, root)
    loader('tisan_gold_sources', 'gold_sources.py').founder(
        os.environ.get('TANK_KEY', ''), ctx.input.get('actor', ''))
    return await service.run(str(ctx.tenant_id), str(ctx.job_id), ctx.input)


async def archive(ctx: JobContext) -> dict:
    return await _load_beside(_figma_cache(), 'tisan_archive', 'archive.py').handle(ctx)


app = create_app(
    agent=AGENT,
    handlers={"ping": ping, "scaffold": scaffold, "figma": figma, "pipeline": pipeline,
              "build": build, "archive": archive},
    job_timeouts={"scaffold": SCAFFOLD_TIMEOUT_S, "build": SCAFFOLD_TIMEOUT_S, "pipeline": 2400, "archive": SCAFFOLD_TIMEOUT_S},
    schedules=[
        {
            "tenant_id": HEARTBEAT_TENANT,
            "cron": "*/5 * * * *",
            "kind": "ping",
            "input": {"heartbeat": True},
        }
    ],
)

# Room-only export of previously approved frame/page pairs.
_load_beside({}, "tisan_gold_sources", "gold_sources.py").mount(app)


from fastapi import Header, HTTPException
from pydantic import BaseModel, Field
from uuid import UUID
import hmac


class EvalCase(BaseModel):
    skill_id: str
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    tenant_id: UUID
    input: dict[str, Any]


@app.post("/evals/run")
async def eval_case(body: EvalCase, x_tank_key: str = Header(default="")) -> dict:
    key = os.environ.get("TANK_KEY", "")
    if not key or not hmac.compare_digest(key, x_tank_key):
        raise HTTPException(401, "room key required")
    if body.skill_id == "tisan.figma":
        module = _load_beside(_figma_cache(), "tisan_figma", "figma.py")
    elif body.skill_id == "tisan.build":
        module = _load_beside(_figma_cache(), "tisan_builder", "builder.py")
    elif body.skill_id == "tisan.scaffold":
        module = _scaffold_module()
    else:
        raise HTTPException(404, "unknown eval skill")
    try:
        if body.skill_id == "tisan.figma":
            version = tuple(int(part) for part in body.version.split("."))
            return await module.execute(body.input, str(body.tenant_id), live=version >= (1, 1, 0))
        return await module.execute(body.input, str(body.tenant_id))
    except ValueError:
        return {"refused": True, "error": "invalid eval input"}

# API-only promotion reuses founder identity, the Tisan data volume and Coolify.
_load_beside({}, 'tisan_promotion_api', 'promotion_api.py').mount(
    app, _load_beside({}, 'tisan_promotion', 'promotion.py'))

_load_beside({}, 'tisan_publish', 'publish.py').mount(app, _load_beside({}, 'tisan_publish_promotion', 'promotion.py'))

# Go-live: package the reviewed build for the client's own hosting account.
_load_beside({}, 'tisan_handover', 'handover.py').mount(app, sys.modules['tisan_publish_promotion'])

# J4 is API-only; no page, generated copy or automatic email acknowledgement.
_load_beside({}, 'tisan_quotes', 'quotes.py').mount(
    app, sys.modules['tisan_gold_sources'].founder)

_load_beside(_figma_cache(), 'tisan_pipeline_room', 'pipeline.py').mount(
    app, lambda key, filename: _load_beside(_figma_cache(), key, filename))

# Gates 7+8: every founder endpoint recalls and remembers; users view, edit, forget or switch off memory.
_load_beside({}, 'tisan_memory_api', 'memory_api.py').mount(app, sys.modules['tisan_gold_sources'].founder)

_load_beside({}, 'tisan_plan_jobs', 'plan_jobs.py').mount(app, sys.modules['tisan_gold_sources'].founder)

# Install last so absent configuration also guards room-specific startup DDL.
_load_beside({}, 'tisan_runtime', 'runtime.py').install(
    app, lambda key, filename: _load_beside(_figma_cache(), key, filename), secure=True)
