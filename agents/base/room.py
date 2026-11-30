"""Base's tables and the batch worker. Every client read is scoped by tenant_id."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any

try:
    from network import BoundedHTTP, paid_post
except ModuleNotFoundError:  # package imports in offline and shared callers
    from agents.base.network import BoundedHTTP, paid_post

from memo import CodeMemo
from base_run_savings import record_run

from chassis.events import publish
from chassis.job_contract import Job
from chassis.tenant_db import tenant_scope

from pipeline import (
    OPTIONAL_SKILLS,
    SkillCall,
    enrich_queued,
    prepare_batch,
    result_line,
    skill_ids,
)

log = logging.getLogger("agent.base")

SCHEMA = "agent_base"
_MODEL_PAUSE_S = 600
_model_pause = {"until": 0.0, "reason": ""}
_wake = asyncio.Event()

RECORDS_SQL = """
CREATE TABLE IF NOT EXISTS agent_base.records (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL,
    task_id         uuid,
    batch           text,
    raw             jsonb NOT NULL,
    profile         jsonb NOT NULL DEFAULT '{}'::jsonb,
    passes          jsonb NOT NULL DEFAULT '{}'::jsonb,
    confidence      smallint NOT NULL DEFAULT 0,
    status          text NOT NULL DEFAULT 'queued',
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
)
"""

INSERT_RECORD = """INSERT INTO agent_base.records (tenant_id,task_id,batch,raw,id,status)
    VALUES ($1,$2,$3,$4::jsonb,coalesce($5,gen_random_uuid()),$6)"""

TASKS_SQL = """
CREATE TABLE IF NOT EXISTS agent_base.tasks (
    id              uuid PRIMARY KEY,
    tenant_id       uuid NOT NULL,
    created_by      text,
    agent           text NOT NULL DEFAULT 'base',
    task_type       text NOT NULL DEFAULT 'base.enrich',
    title           text NOT NULL,
    input           jsonb NOT NULL DEFAULT '{}'::jsonb,
    status          text NOT NULL DEFAULT 'queued',
    result          text,
    error           text,
    ledger_id       uuid,
    created_at      timestamptz NOT NULL DEFAULT now(),
    started_at      timestamptz,
    finished_at     timestamptz
)
"""

SQL_RECORDS_BY_TENANT = (
    "SELECT id, task_id, batch, raw, profile, passes, confidence, status, error, created_at, updated_at "
    "FROM agent_base.records WHERE tenant_id=$1 AND ($2::uuid IS NULL OR task_id=$2) "
    "AND ($3::text IS NULL OR batch=$3) ORDER BY created_at DESC LIMIT $4 OFFSET $5"
)
SQL_BATCHES_BY_TENANT = """
SELECT batch, min(created_at) AS started, count(*) AS total,
       count(*) FILTER (WHERE status='done') AS done,
       count(*) FILTER (WHERE status='failed') AS failed,
       count(*) FILTER (WHERE status IN ('queued','running')) AS pending,
       count(*) FILTER (WHERE status='done' AND confidence >= 80) AS ready,
       count(*) FILTER (WHERE status='done' AND confidence BETWEEN 60 AND 79) AS aware,
       count(*) FILTER (WHERE status='done' AND confidence BETWEEN 40 AND 59) AS review,
       count(*) FILTER (WHERE status='done' AND confidence < 40) AS requeue,
       count(*) FILTER (WHERE status='done' AND coalesce(profile->'website'->>'value','') <> '') AS with_site,
       count(*) FILTER (WHERE status='done' AND jsonb_typeof(profile->'emails'->'value') = 'array'
                                            AND jsonb_array_length(profile->'emails'->'value') > 0) AS with_email,
       count(*) FILTER (WHERE status='done' AND (passes->'2c' ? 'skipped' OR passes->'5' ? 'skipped')) AS model_skipped
FROM agent_base.records WHERE tenant_id=$1
GROUP BY batch ORDER BY started DESC LIMIT 200
"""
SQL_RETRY = """
WITH r AS (UPDATE agent_base.records SET status='queued', error=NULL, updated_at=now()
           WHERE tenant_id=$1 AND batch=$2 AND status='failed' RETURNING task_id)
SELECT count(*) FROM r
"""
SQL_REQUEUE_TASKS = """
UPDATE agent_base.tasks SET status='queued', finished_at=NULL
WHERE tenant_id=$1 AND task_type='base.enrich' AND status IN ('done','failed')
  AND id IN (SELECT DISTINCT task_id FROM agent_base.records WHERE tenant_id=$1 AND batch=$2)
"""


def models_paused() -> bool:
    return time.time() < _model_pause["until"]


def pause_models(reason: str) -> None:
    if time.time() >= _model_pause["until"]:
        log.error("base worker: model account blocked, pausing %ss", _MODEL_PAUSE_S)
    _model_pause["until"] = time.time() + _MODEL_PAUSE_S
    _model_pause["reason"] = "Model account unavailable; completed work was kept."


def wake() -> None:
    _wake.set()


def _load(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


def task_dict(row: Any) -> dict[str, Any]:
    data = dict(row)
    data["call"] = None
    return data


class SkillClient:
    """Runs Skala skills through Tank. The key is sent and never logged."""

    def __init__(self, http: Any, base_url: str, api_key: str) -> None:
        self._http = BoundedHTTP(http)
        self._base = base_url.rstrip("/")
        self._api_key = api_key

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise RuntimeError("tank key is not set")
        return {"X-Tank-Key": self._api_key}

    async def _read(self, response: Any) -> dict[str, Any]:
        if response.status_code >= 400:
            # Provider bodies can contain credentials or private input.
            from pipeline import is_account_error
            blocked = response.status_code in (401, 402, 403)
            try:
                body = response.json()
                blocked = blocked or is_account_error(Exception(str(body.get("detail", "")) if isinstance(body, dict) else ""))
            except ValueError:
                pass
            error = SkillError("Base could not complete this request.", response.status_code)
            error.account_blocked = blocked
            raise error
        try:
            data = response.json()
        except ValueError:
            raise SkillError("Base could not complete this request.", 502) from None
        if not isinstance(data, dict):
            raise SkillError("tank answer was not an object", response.status_code)
        return data

    async def describe(self, skill_id: str, preview: bool) -> dict[str, Any]:
        response = await self._http.get(
            f"{self._base}/v1/skala/{skill_id}/run",
            params={"preview": str(preview).lower()},
            headers=self._headers(),
            timeout=30,
        )
        return await self._read(response)

    async def engines(self) -> list[str]:
        data = await self.describe("base.normalize", False)
        engines = data.get("engines") or []
        return [str(item) for item in engines]

    async def pin(self, preview: bool, engine: str | None) -> tuple[dict[str, str], dict[str, str]]:
        if engine:
            known = await self.engines()
            if engine not in known:
                raise UnknownEngine(engine, known)
        versions: dict[str, str] = {}
        refs: dict[str, str] = {}
        for skill_id in skill_ids(engine):
            data = await self.describe(skill_id, preview)
            version = data.get("version")
            if not isinstance(version, str) or not version:
                raise SkillError(f"{skill_id} has no version", 409)
            versions[skill_id] = version
            ref = data.get("ref")
            refs[skill_id] = ref if isinstance(ref, str) and ref else f"{skill_id}@{version}"
        for skill_id in OPTIONAL_SKILLS:
            version = await self.approved(skill_id)
            if version:
                versions[skill_id] = version
                refs[skill_id] = f"{skill_id}@{version}"
        return versions, refs

    async def approved(self, skill_id: str) -> str | None:
        """The approved version only (never preview, never staging). None when Skala has none."""
        try:
            data = await self.describe(skill_id, False)
        except SkillError as exc:
            if exc.status in (404, 409):
                return None
            raise
        version = data.get("version")
        return version if isinstance(version, str) and version else None

    def bind(self, versions: dict[str, str], preview: bool, tenant_id: str) -> SkillCall:
        async def direct(skill_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            response = await paid_post(
                self._http, self._base, f"/v1/skala/{skill_id}/run",
                body={
                    "tenant_id": tenant_id,
                    "input": payload,
                    "version": versions[skill_id],
                    "preview": preview,
                },
                headers=self._headers(),
                timeout=300,
            )
            return await self._read(response)

        memo = CodeMemo(tenant_id, versions, preview=preview)
        reliability = None
        reliability_lock = asyncio.Lock()

        async def call(skill_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal reliability
            if skill_id == "base.normalize":
                async with reliability_lock:
                    if reliability is None:
                        response = await self._http.get(
                            self._base + "/v1/base-product/source-reliability/room",
                            headers=self._headers(), timeout=30)
                        reliability = (await self._read(response))["scores"]
                # Reserved output metadata, not user input or an additional skill/model call.
                return {**await direct(skill_id, payload), "_source_reliability": reliability}
            if skill_id == "base.scrape_site":
                from access_sources import scrape_with_archives
                return await scrape_with_archives(lambda: direct(skill_id, payload), self._http, self._base,
                                                  self._headers(), tenant_id, payload)
            if skill_id == "base.socials":
                from access_sources import public_business_pages
                return await public_business_pages(lambda: direct(skill_id, payload), self._http, self._base,
                                                   self._headers(), tenant_id, payload)
            return await memo.call(skill_id, payload, lambda: direct(skill_id, payload))

        call.memo = memo
        return call


class SkillError(Exception):
    def __init__(self, detail: str, status: int) -> None:
        self.detail = detail[:500]
        self.status = status
        super().__init__(self.detail)


class UnknownEngine(Exception):
    def __init__(self, engine: str, known: list[str]) -> None:
        self.engine = engine
        self.known = known
        super().__init__(engine)


async def ensure_tables(conn: Any, *, recover: bool = True) -> None:
    try:
        from pathlib import Path
        await conn.execute(Path(__file__).with_name("exchange.sql").read_text())
        await conn.execute(RECORDS_SQL)
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS agent_base_records_tenant ON agent_base.records (tenant_id, created_at DESC)"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS agent_base_records_task ON agent_base.records (task_id)"
        )
        await conn.execute(TASKS_SQL)
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS agent_base_tasks_queued ON agent_base.tasks (created_at) "
            "WHERE status = 'queued' AND task_type = 'base.enrich'"
        )
    except Exception:
        present = None
        try:
            present = await conn.fetchval(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = $1 AND table_name = 'records'",
                SCHEMA,
            )
        except Exception:
            present = None
        if present != 1:
            raise
    if not recover:
        return
    await conn.execute(
        "UPDATE agent_base.records r SET status='queued', updated_at=now() WHERE r.status='running' "
        "AND EXISTS (SELECT 1 FROM agent_base.tasks t WHERE t.id=r.task_id AND t.tenant_id=r.tenant_id "
        "AND t.task_type='base.enrich')"
    )
    await conn.execute(
        "UPDATE agent_base.tasks SET status='queued' WHERE status='running' AND task_type='base.enrich'"
    )
    await conn.execute(
        "UPDATE agent_base.tasks SET status='queued' WHERE task_type='base.enrich' "
        "AND status IN ('done','failed') AND input->>'context_pending'='true'"
    )


async def insert_batch(
    conn: Any,
    tenant_id: uuid.UUID,
    created_by: str | None,
    label: str,
    records: list[dict[str, Any]],
    note: str,
    preview: bool,
    engine: str | None,
    concurrency: int,
    registry: list[dict[str, Any]] | None,
    *, task_id: uuid.UUID | None = None,
    memory_control: str | None = None,
) -> Any:
    task_id = task_id or uuid.uuid4()
    cfg = {
        "batch": label,
        "count": len(records),
        "preview": preview,
        "engine": engine,
        "concurrency": concurrency,
        "registry": registry,
        "tenant_id": str(tenant_id),
        "model_spend": 0,
        "savings_receipt": {"version": 1, "tenant_id": str(tenant_id), "run_id": str(task_id),
                            "cost": None, "would_have_cost": None, "saved": None,
                            "cost_status": "pending", "comparison_status": "price_not_set",
                            "status": "queued", "records": len(records)},
    }
    if memory_control is not None:
        from base_gates_memory import normalize_memory_control
        cfg["memory_control"] = normalize_memory_control(memory_control)
    cfg = Job(tenant_id=tenant_id, region=os.environ.get("TANK_REGION", "us-east"),
              agent="base", skill="base.enrich", input=cfg, engine=engine).to_room(skill_column="task_type")["input"]
    title = (
        f"Base passes 1-7{' + ' + engine + ' engine' if engine else ''}: "
        f"{label} ({len(records)} records){note}"
    )
    async with conn.transaction():
        row = await conn.fetchrow(
            """
            INSERT INTO agent_base.tasks
                (id, tenant_id, created_by, agent, task_type, title, input)
            VALUES ($1,$2,$3,'base','base.enrich',$4,$5::jsonb)
            RETURNING id, tenant_id, created_by, agent, task_type, title, status, result, error,
                      ledger_id, created_at, started_at, finished_at
            """,
            task_id,
            tenant_id,
            created_by,
            title,
            json.dumps(cfg),
        )
        await conn.executemany(
            INSERT_RECORD,
            [(tenant_id, task_id, label, json.dumps(record), None, "queued") for record in records],
        )
    return row


async def _run_batch(pool: Any, task_id: uuid.UUID, cfg: dict[str, Any], call: SkillCall, *, planning: bool = False) -> None:
    wire = Job.from_room({"tenant_id": cfg["tenant_id"], "task_type": "base.enrich", "input": cfg},
                         agent="base", region=os.environ.get("TANK_REGION", "us-east"), skill_column="task_type")
    tenant_id, engine = wire.tenant_id, wire.engine
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE agent_base.tasks SET status='running', started_at=coalesce(started_at, now()) "
            "WHERE id=$1 AND tenant_id=$2",
            task_id,
            tenant_id,
        )
        rows = await conn.fetch(
            "SELECT id, raw, status FROM agent_base.records WHERE task_id=$1 AND tenant_id=$2 ORDER BY created_at",
            task_id,
            tenant_id,
        )
    rec_ids = [str(row["id"]) for row in rows]
    raws = [_load(row["raw"]) for row in rows]
    todo = [index for index, row in enumerate(rows) if row["status"] == "queued"]
    supplied = cfg.get("registry") is not None
    prep_counts = {"unpriced_calls": 0}
    inputs, engine_rows, registry, prep_cost = await prepare_batch(
        raws, rec_ids, engine, cfg.get("registry"), call, prep_counts
    )
    spent = float(cfg.get("model_spend") or 0) + prep_cost
    # Model runs with no cost are counted, never added to spent as $0.
    unpriced = int(cfg.get("unpriced_calls") or 0) + prep_counts["unpriced_calls"]
    save_lock = asyncio.Lock()

    async def checkpoint(index: int, outcome: Any) -> None:
        nonlocal spent, unpriced
        rec_id = uuid.UUID(rec_ids[index])
        saved_at = None
        async with save_lock:
            async with pool.acquire() as conn, conn.transaction():
                spent += outcome.cost_usd
                unpriced += int(getattr(outcome, "unpriced_calls", 0) or 0)
                if outcome.status == "queued":
                    pause_models(outcome.error or "")
                    await conn.execute(
                        "UPDATE agent_base.records SET status='queued', updated_at=now() "
                        "WHERE id=$1 AND tenant_id=$2",
                        rec_id,
                        tenant_id,
                    )
                elif outcome.status == "failed":
                    await conn.execute(
                        "UPDATE agent_base.records SET status='failed', error=$3, profile=$4::jsonb, "
                        "passes=$5::jsonb, updated_at=now() WHERE id=$1 AND tenant_id=$2",
                        rec_id,
                        tenant_id,
                        outcome.error,
                        json.dumps(outcome.profile),
                        json.dumps(outcome.passes),
                    )
                else:
                    saved_at = await conn.fetchval(
                        "UPDATE agent_base.records SET status='done', profile=$3::jsonb, passes=$4::jsonb, "
                        "confidence=$5, updated_at=now() WHERE id=$1 AND tenant_id=$2 RETURNING updated_at",
                        rec_id,
                        tenant_id,
                        json.dumps(outcome.profile),
                        json.dumps(outcome.passes),
                        outcome.confidence,
                    )
                cfg["model_spend"] = spent
                if unpriced:
                    cfg["unpriced_calls"] = unpriced
                await conn.execute(
                    "UPDATE agent_base.tasks SET input=$3::jsonb WHERE id=$1 AND tenant_id=$2",
                    task_id, tenant_id, json.dumps(cfg),
                )
        if saved_at is not None:
            try:
                await publish(str(tenant_id), "base.record.enriched", f"{task_id}:{rec_id}", {
                    "record_id": str(rec_id), "task_id": str(task_id), "confidence": outcome.confidence,
                    "observed_at": saved_at.isoformat()})
            except Exception as exc:
                log.warning("enriched event deferred (%s)", type(exc).__name__)

    await enrich_queued(
        todo, rec_ids, inputs, engine_rows, registry, supplied, engine, call, models_paused,
        int(cfg.get("concurrency") or 8),
        cfg.get("refs") if isinstance(cfg.get("refs"), dict) else None,
        cfg.get("engine_data_version") if isinstance(cfg.get("engine_data_version"), str) else None,
        on_result=checkpoint,
    )
    async with pool.acquire() as conn:
        cfg["model_spend"] = spent
        if unpriced:
            cfg["unpriced_calls"] = unpriced
        waiting = await conn.fetchval(
            "SELECT count(*) FROM agent_base.records WHERE task_id=$1 AND tenant_id=$2 AND status='queued'",
            task_id,
            tenant_id,
        )
        if waiting:
            reason = _model_pause["reason"][:200]
            await conn.execute(
                "UPDATE agent_base.tasks SET status='queued', error=$3, input=$4::jsonb "
                "WHERE id=$1 AND tenant_id=$2",
                task_id,
                tenant_id,
                f"paused: {waiting} records waiting; the model provider refused the account ({reason})",
                json.dumps(cfg),
            )
            return
        counts = await conn.fetchrow(
            """
            SELECT count(*) FILTER (WHERE status='done'),
                   count(*) FILTER (WHERE status='failed'),
                   count(*) FILTER (WHERE status='done' AND confidence >= 80)
            FROM agent_base.records WHERE task_id=$1 AND tenant_id=$2
            """,
            task_id,
            tenant_id,
        )
        await conn.execute(
            "UPDATE agent_base.tasks SET status=$5, error=NULL, result=$3, input=$4::jsonb, "
            "finished_at=CASE WHEN $5='done' THEN now() ELSE NULL END "
            "WHERE id=$1 AND tenant_id=$2",
            task_id,
            tenant_id,
            result_line(int(counts[0]), int(counts[2]), int(counts[1]), spent, unpriced),
            json.dumps(cfg),
            "running" if planning else "done",
        )


async def base_loop(pool: Any, skills: SkillClient) -> None:
    """Only the database lock owner may recover and consume the room queue."""
    discovery_pool = getattr(pool, "admin_pool", None) or pool
    async with discovery_pool.acquire() as owner:
        if not await owner.fetchval("SELECT pg_try_advisory_lock(hashtextextended('base.enrich.worker', 0))", timeout=5):
            return
        try:
            # Keep the owning session alive. A disconnected lock holder must
            # stop before another process can recover its in-flight work.
            worker = asyncio.create_task(_owned_loop(pool, skills))
            try:
                while not worker.done():
                    await asyncio.wait({worker}, timeout=1)
                    await owner.fetchval("SELECT 1", timeout=5)
                await worker
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        finally:
            await owner.execute("SELECT pg_advisory_unlock(hashtextextended('base.enrich.worker', 0))")


async def _owned_loop(pool: Any, skills: SkillClient) -> None:
    """One batch at a time, oldest queued first."""
    discovery_pool = getattr(pool, "admin_pool", None) or pool
    async with discovery_pool.acquire() as conn:
        await ensure_tables(conn)
    while True:
        try:
            if models_paused():
                await asyncio.sleep(min(60.0, max(1.0, _model_pause["until"] - time.time())))
                continue
            # Clear before inspecting the queue. A commit+wake during SELECT
            # must remain visible when the empty query proceeds to wait.
            _wake.clear()
            async with discovery_pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT id, tenant_id, input FROM agent_base.tasks "
                    "WHERE task_type='base.enrich' AND status='queued' ORDER BY created_at LIMIT 1"
                )
            if row is None:
                try:
                    await asyncio.wait_for(_wake.wait(), timeout=30)
                except asyncio.TimeoutError:
                    pass
                continue
            with tenant_scope(row["tenant_id"]):
                cfg = _load(row["input"])
                if not isinstance(cfg, dict):
                    cfg = {}
                # The room row owns the tenant; JSON input cannot redirect work
                # or the resulting event stream to a different tenant.
                cfg["tenant_id"] = str(row["tenant_id"])
                try:
                    versions, refs = await skills.pin(bool(cfg.get("preview")), cfg.get("engine"))
                    cfg["refs"] = refs
                    # Word lists come only from the approved engine profile, even on a preview batch.
                    cfg["engine_data_version"] = (
                        await skills.approved(f"{cfg['engine']}.profile") if cfg.get("engine") else None
                    )
                    call = skills.bind(versions, bool(cfg.get("preview")), str(row["tenant_id"]))
                    if os.environ.get("BASE_BRAIN_URL"):
                        from base_brain import run_code_first
                        await run_code_first(pool, skills, row["id"], cfg, call)
                    else:
                        await _run_batch(pool, row["id"], cfg, call)
                        from sources.continuation import finish_context
                        await finish_context(pool, skills._http, row["id"], cfg)
                except Exception as exc:  # noqa: BLE001 — one bad batch must not stop the queue
                    log.error("base worker: %s", type(exc).__name__)
                    async with pool.acquire() as conn:
                        await conn.execute(
                            "UPDATE agent_base.tasks SET status='failed', error=$2, finished_at=now() "
                            "WHERE id=$1 AND tenant_id=$3",
                            row["id"],
                            "Base could not complete this request. Completed records were kept; retry the batch.",
                            row["tenant_id"],
                        )
                await record_run(pool, row["id"], cfg, getattr(skills, "_http", None))
        except Exception as exc:  # noqa: BLE001 — the database blinked; back off and carry on
            log.error("base worker: %s", type(exc).__name__)
            await asyncio.sleep(5)


__all__ = ["SQL_BATCHES_BY_TENANT", "SQL_RECORDS_BY_TENANT", "SQL_RETRY", "SQL_REQUEUE_TASKS"]
