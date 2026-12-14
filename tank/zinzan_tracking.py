"""Reviewed tracking image and conservative HF Jobs reservations, in micro-USD."""

import json
import os
import re
import time
from datetime import datetime, time as day_time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException

from training_jobs.run import estimate

LOCK = Path(__file__).with_name("zinzan-tracking-lock.json")
IMAGE = "ghcr.io/tervory-usa/zinzan-tracking"
# The org moved to Tervory-USA on 13 Dec 2026; locks written before then still name tervory-ai.
IMAGES = (IMAGE, "ghcr.io/tervory-ai/zinzan-tracking")
DIGEST = re.compile(r"[0-9a-f]{64}")


def reviewed(lock_path=None):
    """The reviewed image lock alone; the live GPU path has its own caps."""
    lock = json.loads((lock_path or LOCK).read_text())
    if (
        lock.get("image") not in IMAGES
        or not DIGEST.fullmatch(str(lock.get("digest", "")).removeprefix("sha256:"))
        or not str(lock["digest"]).startswith("sha256:")
        or not all(
            DIGEST.fullmatch(str(lock.get(k, "")))
            for k in ("tracker_sha256", "runner_sha256", "manifest_sha256")
        )
    ):
        raise HTTPException(503, "not configured")
    return lock


def configured(lock_path=None):
    lock = reviewed(lock_path)
    caps = [
        os.environ.get("ZINZAN_TRACKING_JOB_CAP_MICROS", ""),
        os.environ.get("ZINZAN_TRACKING_DAY_CAP_MICROS", ""),
    ]
    if not all(v.isascii() and v.isdecimal() and int(v) > 0 for v in caps):
        raise HTTPException(503, "not configured")
    return lock, int(caps[0]), int(caps[1])


async def hardware():
    import httpx

    async with httpx.AsyncClient(follow_redirects=False, timeout=12) as client:
        try:
            res = await client.get("https://huggingface.co/api/jobs/hardware")
            res.raise_for_status()
            for entry in res.json():
                if entry["name"] == "cpu-basic" and entry["unitLabel"] == "minute":
                    price = entry["unitCostMicroUSD"]
                    if type(price) is int and price > 0:
                        return price
        except (ValueError, KeyError, TypeError, httpx.HTTPError):
            pass
    raise HTTPException(503, "hardware quote unavailable")


def price(rate, minutes, job_cap):
    try:
        return int(estimate(Decimal(rate), minutes, Decimal(job_cap)))
    except ValueError:
        raise HTTPException(409, "tracking cap") from None


def check_day(reserved, cost, day_cap):
    if reserved + cost > day_cap:
        raise HTTPException(409, "tracking cap")


async def quote():
    lock, job_cap, day_cap = configured()
    # The longest whole number of provider billing units within the founder's caps.
    rate = await hardware()
    minutes = min(job_cap, day_cap) // rate
    amount = price(rate, minutes, job_cap)
    check_day(0, amount, day_cap)
    return lock, amount, day_cap, minutes * 60


async def provider_completed(tenant, job_id, provider_id, image):
    import httpx

    token = os.environ.get("HF_JOBS_TOKEN")
    namespace = os.environ.get("HF_JOBS_NAMESPACE", "")
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", namespace):
        raise HTTPException(503, "not configured")
    async with httpx.AsyncClient(follow_redirects=False, timeout=12) as client:
        response = await client.get(
            f"https://huggingface.co/api/jobs/{namespace}/{provider_id}",
            headers={"Authorization": "Bearer " + token},
        )
    if response.status_code != 200:
        raise HTTPException(503, "receipt pending")
    job = response.json()
    if (
        job.get("id") != provider_id
        or (job.get("labels") or {}).get("zinzan-job") != str(job_id)
        or (job.get("labels") or {}).get("zinzan-tenant") != str(tenant)
        or job.get("dockerImage") != image
        or (job.get("status") or {}).get("stage") != "COMPLETED"
    ):
        raise HTTPException(409, "receipt pending")


def deadline():
    now = datetime.now(timezone.utc)
    midnight = datetime.combine(
        now.date() + timedelta(days=1), day_time.min, timezone.utc
    )
    return min(int(now.timestamp()) + 60, int(midnight.timestamp()))


async def reserve(conn, body, request_hash):
    import paid_steps
    import controls

    tenant, job = body.tenant_id, body.job_id
    # Shared across tenants: the founder's day cap applies to the whole HF account.
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended('zinzan-tracking-day',0))"
    )
    row = await conn.fetchrow(
        "SELECT * FROM tank.zinzan_tracking_jobs WHERE tenant_id=$1 AND id=$2 FOR UPDATE",
        tenant,
        job,
    )
    if row:
        if row["request_hash"] != request_hash:
            raise HTTPException(409, "job conflict")
        grant = json.loads(row["grant_payload"])
        if row["receipt"]:
            receipt = json.loads(row["receipt"])
            if (
                body.provider_job_id != receipt["provider_job_id"]
                or body.result_sha256 != receipt["result_sha256"]
            ):
                raise HTTPException(409, "receipt conflict")
            return receipt
        if body.provider_job_id and body.result_sha256:
            await provider_completed(tenant, job, body.provider_job_id, grant["image"])
            receipt = {
                "tenant_id": str(tenant),
                "job_id": str(job),
                "state": "delivered",
                "provider_job_id": body.provider_job_id,
                "charged_micros": row["cost"],
                "cost_basis": "reserved_upper_bound",
                "result_sha256": body.result_sha256,
            }
            await conn.execute(
                "UPDATE tank.zinzan_tracking_jobs SET receipt=$3 WHERE tenant_id=$1 AND id=$2",
                tenant,
                job,
                json.dumps(receipt),
            )
            return receipt
        if body.provider_job_id:
            return {"tenant_id": str(tenant), "job_id": str(job), "state": "pending"}
        lock, job_cap, day_cap = configured()
        used = await conn.fetchval(
            "SELECT cost FROM tank.zinzan_tracking_days WHERE day=(now() AT TIME ZONE 'UTC')::date"
        )
        check_day(used or 0, 0, day_cap)
        if (
            grant["image"] != lock["image"] + "@" + lock["digest"]
            or row["cost"] > job_cap
            or row["reserved_on"] != datetime.now(timezone.utc).date()
        ):
            raise HTTPException(409, "reservation expired")
        await controls.refuse_paid(task="zinzan.tracking", path="zinzan.tracking.retry")
        if grant["expires"] <= time.time():
            _, amount, _, seconds = await quote()
            if amount != row["cost"] or grant["timeout_seconds"] != seconds:
                raise HTTPException(409, "quote or image changed")
            grant["expires"] = deadline()
            await conn.execute(
                "UPDATE tank.zinzan_tracking_jobs SET grant_payload=$3 WHERE tenant_id=$1 AND id=$2",
                tenant,
                job,
                json.dumps(grant),
            )
        return grant
    if body.provider_job_id or body.result_sha256 or not body.moments:
        raise HTTPException(409, "tracking input unavailable")
    lock, amount, day_cap, seconds = await quote()
    if (
        body.cost_cap_micros != amount
        or body.runner_sha256 != lock["runner_sha256"]
        or body.manifest_sha256 != lock["manifest_sha256"]
    ):
        raise HTTPException(409, "quote or image changed")
    await controls.refuse_paid(task="zinzan.tracking", path="zinzan.tracking.reserve")
    with paid_steps.run_scope(paid_steps.Run(tenant, job, request_hash)):
        decision = await paid_steps.admit(
            "zinzan.tracking",
            tenant_id=tenant,
            owner="rig",  # The existing Rig room owns the HF vendor boundary.
            kind="gpu",
            source="tank/zinzan_tracking.py",
            task="zinzan.tracking",
        )
    # This account-wide bucket has no tenant data and only holds an aggregate.
    used = await conn.fetchval(
        "SELECT cost FROM tank.zinzan_tracking_days WHERE day=(now() AT TIME ZONE 'UTC')::date"
    )
    check_day(used or 0, amount, day_cap)
    await conn.execute(
        """INSERT INTO tank.zinzan_tracking_days(day,cost) VALUES((now() AT TIME ZONE 'UTC')::date,$1)
        ON CONFLICT(day) DO UPDATE SET cost=tank.zinzan_tracking_days.cost+excluded.cost""",
        amount,
    )
    grant = {
        "tenant_id": str(tenant),
        "job_id": str(job),
        "state": "authorized",
        "image": lock["image"] + "@" + lock["digest"],
        "flavor": "cpu-basic",
        "timeout_seconds": seconds,
        "cost_cap_micros": amount,
        "expires": deadline(),
        "runner_sha256": lock["runner_sha256"],
        "tracker_sha256": lock["tracker_sha256"],
        "moments": body.moments,
        "paid_step_id": decision["step_id"],
    }
    await conn.execute(
        """INSERT INTO tank.zinzan_tracking_jobs(tenant_id,id,request_hash,cost,grant_payload)
        VALUES($1,$2,$3,$4,$5)""",
        tenant,
        job,
        request_hash,
        amount,
        json.dumps(grant),
    )
    return grant
