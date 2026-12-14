"""Tervory's own build history into tank.training_pairs (founder, 14 Dec 2026).

The build-history workflow (ops/training/build_history.py) writes scrubbed JSONL parts of our
own pull requests, diffs, reviews, CI fixes, reverts and the founder's corrections to R2 under
the platform tenant's ``training/build-history/`` prefix. This drains each new part once into
``tank.training_pairs``: agent ``opli``, Tervory-owned (``client_matter`` false, never public),
licence ``Tervory-owned source``, negatives kept inactive, and ``teacher_model`` naming who wrote
the output (engine rule 3: agent-written diffs judge Opli, they never train it). A row is checked against Tank's own
code-history credential mask once more; a line that still matches drops the row.

On unless BUILD_HISTORY_INGEST=off. Without R2 credentials it does nothing.
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from typing import Any

log = logging.getLogger("tank.build_history")

PLATFORM = uuid.UUID("00000000-0000-0000-0000-000000000001")
PREFIX = "build-history/"
PART = re.compile(r"build-history/[0-9]{8}T[0-9]{4}Z-[0-9]+/part-[0-9]{4}\.jsonl")
TASKS = frozenset({"opli.pr_change", "opli.pr_rejected", "opli.pr_reverted", "opli.ci_fix",
                   "opli.review_fix", "opli.founder_correction", "opli.pr_comment", "opli.shadow_task",
                   "opli.shadow_attempt"})
MAX_ROW_BYTES = 256 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS tank.build_history_parts (
 name text PRIMARY KEY, rows integer NOT NULL DEFAULT 0, dropped integer NOT NULL DEFAULT 0,
 ingested_at timestamptz NOT NULL DEFAULT now());
"""


def enabled() -> bool:
    return os.environ.get("BUILD_HISTORY_INGEST", "on").strip().lower() not in {"off", "false", "0"}


def credential_line(text: str) -> bool:
    from code_sessions import _SECRET
    return any(_SECRET.search(line) for line in text.split("\n"))


def admit(record: Any) -> dict | None:
    """The row to store, or None when the record is not ours, not a known task, or leaks."""
    if not isinstance(record, dict) or record.get("tenant_id") != str(PLATFORM):
        return None
    if record.get("task_type") not in TASKS or record.get("licence") != "Tervory-owned source":
        return None
    if record.get("public") or record.get("client_matter"):
        return None
    ref = record.get("source_ref")
    if not isinstance(ref, str) or not ref or len(ref) > 300:
        return None
    raw = json.dumps({"input": record.get("input"), "output": record.get("output")}, sort_keys=True)
    if len(raw.encode()) > MAX_ROW_BYTES or credential_line(raw):
        return None
    negative = record.get("polarity") == "negative"
    return {
        "task_type": record["task_type"], "source": "build." + record["task_type"].split(".", 1)[1],
        "source_ref": ref, "input": record.get("input"), "output": record.get("output"),
        "approved_by": str(record.get("approved_by") or "merged")[:200],
        "holdout": bool(record.get("holdout")), "active": not negative,
        "polarity": "negative" if negative else "positive",
        # Engine rule 3: who wrote the output. Tervor's dataset builder reads it from teacher_model
        # and keeps barred providers' rows for judging only. No name means unknown (fails closed).
        "teacher_model": str(record.get("provider") or "unknown")[:100],
    }


async def ingest_part(conn, name: str, data: bytes, region: str) -> tuple[int, int]:
    stored = dropped = 0
    for line in data.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = admit(json.loads(line))
        except ValueError:
            row = None
        if row is None:
            dropped += 1
            continue
        await conn.execute(
            """INSERT INTO tank.training_pairs(tenant_id,region,agent,task_type,input,output,approved_by,
               source,source_ref,holdout,client_matter,public,active,polarity,licence,teacher_model)
            VALUES($1,$2,'opli',$3,$4::jsonb,$5::jsonb,$6,$7,$8,$9,false,false,$10,$11,'Tervory-owned source',$12)
            ON CONFLICT(tenant_id,region,source,source_ref) DO UPDATE SET input=EXCLUDED.input,
              output=EXCLUDED.output, active=EXCLUDED.active, polarity=EXCLUDED.polarity,
              teacher_model=EXCLUDED.teacher_model""",
            PLATFORM, region, row["task_type"], json.dumps(row["input"]), json.dumps(row["output"]),
            row["approved_by"], row["source"], row["source_ref"], row["holdout"], row["active"], row["polarity"],
            row["teacher_model"])
        stored += 1
    await conn.execute(
        """INSERT INTO tank.build_history_parts(name,rows,dropped) VALUES($1,$2,$3)
        ON CONFLICT(name) DO UPDATE SET rows=$2,dropped=$3,ingested_at=now()""", name, stored, dropped)
    return stored, dropped


async def collect(conn, region: str, storage=None) -> dict[str, int]:
    """Drain every part not ingested yet. Returns counts only."""
    if not enabled() or region != "us-east":
        return {}
    await conn.execute(SCHEMA)
    import storage as tank_storage
    owned = storage is None
    try:
        store = storage or tank_storage.uploads()
    except tank_storage.StorageError:
        return {}
    try:
        done = {r["name"] for r in await conn.fetch("SELECT name FROM tank.build_history_parts")}
        prefix = f"{store.region}/{PLATFORM}/training/"
        totals = {"parts": 0, "rows": 0, "dropped": 0}
        for item in await store.objects(str(PLATFORM), "training"):
            name = item["key"].removeprefix(prefix)
            if not PART.fullmatch(name) or name in done:
                continue
            data = await store.get(str(PLATFORM), "training", name)
            async with conn.transaction():
                stored, dropped = await ingest_part(conn, name, data, region)
            totals["parts"] += 1
            totals["rows"] += stored
            totals["dropped"] += dropped
        return totals
    finally:
        if owned:
            await store.close()


async def status(conn) -> dict[str, Any]:
    if not await conn.fetchval("SELECT to_regclass('tank.build_history_parts')"):
        return {"parts": 0, "rows": {}}
    rows = await conn.fetch(
        """SELECT task_type, polarity, count(*) AS n FROM tank.training_pairs
        WHERE tenant_id=$1 AND agent='opli' AND source LIKE 'build.%' GROUP BY 1,2 ORDER BY 1,2""", PLATFORM)
    parts = await conn.fetchval("SELECT count(*) FROM tank.build_history_parts")
    return {"parts": parts, "rows": {f"{r['task_type']}:{r['polarity']}": r["n"] for r in rows}}
