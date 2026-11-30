"""Automatic review of model runs whose cost is not set (founder, 29 Nov 2026).

"AI was used - is perfectly fine, we do not commit to a price nor do we say it's free,
it must automatically be reviewed." Every model run on tank.ledger with
cost_status='not_set' is reviewed here until it has a cost or a recorded reason why it
never will. No person looks at it, approves it or is asked anything.

* A run that is still under way (a queued or sent off-peak job, a paid-step receipt
  still inside its gateway call) waits for the next pass.
* A cost that Tank's own records prove is written to the ledger: cost_usd, cost_status
  'set', and the source on tank.cost_reviews. Products read the ledger and Skala's run
  summary through the fields they already use, so "AI was used" becomes the real cost
  by itself.
* A cost that can never be known is recorded with its reason, once, and the run stays
  'not_set' (never zero, never invented), so totals keep counting it as a run with no
  cost.

The admin pool is used only to find tenant ids, as in radix_savings.loop. Each
tenant's rows are then read and written on that tenant's own scoped connection.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from tenant_db import tenant_path

log = logging.getLogger(__name__)

# The pass size and pause of the existing Radix receipts backfill (radix_savings.py).
BATCH = 200
PAUSE_S = 15
# A paid-step receipt is finished by the same request that opened it, within the
# gateway call's own timeout (main.py and command_stream.py: 120 s).
GATEWAY_TIMEOUT = timedelta(seconds=120)
# Off-peak jobs that stopped before anything left Tank (priority_queue._process).
NOT_DISPATCHED = frozenset({"policy_changed", "deadline_exceeded", "route_refused"})


@dataclass(frozen=True)
class Decision:
    outcome: str  # 'settled' | 'unknowable'
    reason: str
    source: str | None = None
    cost_usd: Decimal | None = None


def decide(row: dict[str, Any], now: datetime) -> Decision | None:
    """One not_set model run. None means it is still under way: review it again later.

    Pure: the row is a ledger row joined to its off-peak job (when it has one).
    """
    job = row.get("offpeak_job_id") is not None
    if row["outcome"] in {"queued", "sent"}:
        return None
    if job and row.get("job_status") in {"queued", "dispatching", "batch"}:
        return None
    if (job and row.get("job_status") == "failed" and row.get("job_error") in NOT_DISPATCHED
            and row.get("job_sent_at") is None and row.get("sent_at") is None and not row.get("batched")
            and not row.get("tokens_in") and not row.get("tokens_out")):
        # Nothing left Tank: the job's own record proves no model was called.
        return Decision("settled", "not_dispatched", "offpeak_job:" + row["job_error"], Decimal(0))
    error = row.get("error") or ""
    if error == "incomplete stream":
        return Decision("unknowable", "stream_ended_without_cost")
    if error.startswith("no answer:"):
        return Decision("unknowable", "gateway_did_not_answer")
    if job and row.get("job_status") == "uncertain":
        return Decision("unknowable", "dispatch_interrupted")
    if job and row["outcome"] == "delivered":
        booked = row.get("job_model_override") or row.get("job_model")
        if booked and booked != row.get("model"):
            return Decision("unknowable", "answered_by_other_model")
        return Decision("unknowable", "no_cost_reported")
    if job:
        return Decision("unknowable", "offpeak_failed")
    if row["outcome"] == "unverified" and row["ts"] > now - GATEWAY_TIMEOUT:
        return None
    if row["outcome"] == "unverified":
        return Decision("unknowable", "receipt_unfinished")
    return Decision("unknowable", "no_cost_reported")


CANDIDATES = """
SELECT l.id,l.ts,l.outcome,l.model,l.error,l.sent_at,l.tokens_in,l.tokens_out,l.offpeak_job_id,
       j.status AS job_status,j.error AS job_error,j.sent_at AS job_sent_at,j.model_override AS job_model_override,
       j.policy->'routing'->>'model' AS job_model,
       EXISTS(SELECT 1 FROM tank.batches b WHERE b.tenant_id=l.tenant_id AND b.id=l.offpeak_job_id) AS batched
FROM tank.ledger l
LEFT JOIN tank.offpeak_jobs j ON j.tenant_id=l.tenant_id AND j.id=l.offpeak_job_id
WHERE l.tenant_id=$1 AND l.region=$2 AND l.cost_status='not_set'
  AND l.vendor IS NULL AND l.model NOT LIKE 'vendor:%'
  -- Still under way: not read until it ends, so it never holds back a finished run.
  AND l.outcome NOT IN ('queued','sent') AND (j.id IS NULL OR j.status NOT IN ('queued','dispatching','batch'))
  AND NOT EXISTS(SELECT 1 FROM tank.cost_reviews r WHERE r.tenant_id=l.tenant_id AND r.ledger_id=l.id)
ORDER BY l.ts,l.id LIMIT $3
"""

# Skala's run summary (skala_savings.record) is a snapshot. Once every run it names
# has a cost, write the total into the fields products already read.
SUMMARY = """
UPDATE tank.agent_receipts r SET receipt=r.receipt
    || jsonb_build_object('cost',t.total,'cost_usd',t.total)
FROM (
  SELECT a.ledger_id,sum(l.cost_usd)::float8 AS total
  FROM tank.agent_receipts a
  JOIN LATERAL jsonb_array_elements_text(a.receipt->'source_ledger_ids') s(id) ON true
  JOIN tank.ledger l ON l.tenant_id=a.tenant_id AND l.id=s.id::uuid
  WHERE a.tenant_id=$1 AND a.room='skala' AND a.receipt->'source_ledger_ids' ? $2
  GROUP BY a.ledger_id
  HAVING bool_and(l.cost_status='set')
) t
WHERE r.tenant_id=$1 AND r.room='skala' AND r.ledger_id=t.ledger_id AND r.receipt->'cost' = 'null'::jsonb
"""


@tenant_path("tenant")
async def review(tank: Any, tenant: uuid.UUID, *, limit: int = BATCH) -> dict[str, int]:
    """One bounded, idempotent pass over this tenant's not_set model runs."""
    counts = {"settled": 0, "unknowable": 0, "waiting": 0}
    now = datetime.now(timezone.utc)
    async with tank.pool().acquire() as conn:
        rows = await conn.fetch(CANDIDATES, tenant, tank.box_region(), limit)
        for row in rows:
            decision = decide(dict(row), now)
            if decision is None:
                counts["waiting"] += 1
                continue
            async with conn.transaction():
                recorded = await conn.fetchval(
                    """INSERT INTO tank.cost_reviews(ledger_id,tenant_id,outcome,reason,source,cost_usd)
                    VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(ledger_id) DO NOTHING RETURNING ledger_id""",
                    row["id"], tenant, decision.outcome, decision.reason, decision.source, decision.cost_usd)
                if recorded is None:
                    continue
                if decision.outcome == "settled":
                    await conn.execute(
                        """UPDATE tank.ledger SET cost_usd=$3,cost_status='set'
                        WHERE tenant_id=$1 AND id=$2 AND cost_status='not_set'""",
                        tenant, row["id"], decision.cost_usd)
                    await conn.execute(SUMMARY, tenant, str(row["id"]))
            counts[decision.outcome] += 1
    return counts


async def ensure_index(pool: Any) -> None:
    """Online lookup index for not_set rows, built as savings_indexes.ensure_index builds its own."""
    async with pool.acquire() as conn:
        # Session lock serializes replicas without locking ledger writes.
        await conn.execute("SELECT pg_advisory_lock(hashtextextended('cost-review-index',0))")
        try:
            await conn.execute("""CREATE INDEX CONCURRENTLY IF NOT EXISTS ledger_cost_not_set
                ON tank.ledger(region,tenant_id) WHERE cost_status='not_set'""")
            valid = await conn.fetchval("""SELECT indisvalid FROM pg_index
                WHERE indexrelid='tank.ledger_cost_not_set'::regclass""")
            if not valid:
                # An interrupted concurrent build can leave an invalid index.
                await conn.execute("REINDEX INDEX CONCURRENTLY tank.ledger_cost_not_set")
        finally:
            await conn.execute("SELECT pg_advisory_unlock(hashtextextended('cost-review-index',0))")


async def tenants(tank: Any) -> list[uuid.UUID]:
    """Tenant ids only, from the admin pool as radix_savings.loop does."""
    discovery = getattr(tank.pool(), "admin_pool", None) or tank.pool()
    async with discovery.acquire() as conn:
        rows = await conn.fetch(
            """SELECT DISTINCT l.tenant_id FROM tank.ledger l WHERE l.region=$1 AND l.cost_status='not_set'
            AND l.vendor IS NULL AND l.model NOT LIKE 'vendor:%'
            AND NOT EXISTS(SELECT 1 FROM tank.cost_reviews r WHERE r.tenant_id=l.tenant_id AND r.ledger_id=l.id)""",
            tank.box_region())
    return [row["tenant_id"] for row in rows]


async def review_once(tank: Any) -> dict[str, int]:
    from tenant_db import tenant_scope
    total = {"settled": 0, "unknowable": 0, "waiting": 0}
    for tenant in await tenants(tank):
        with tenant_scope(tenant):
            done = await review(tank, tenant)
        for key, value in done.items():
            total[key] += value
    return total


async def loop(tank: Any) -> None:
    try:
        await ensure_index(getattr(tank, "admin_pool", tank.pool)())
    except asyncio.CancelledError:
        raise
    except Exception:
        # The index only speeds up the lookup; the review runs without it.
        log.warning("Cost review index unavailable")
    while True:
        try:
            await review_once(tank)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Cost review unavailable; retrying")
        await asyncio.sleep(PAUSE_S)
