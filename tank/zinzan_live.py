"""Live GPU tracking for Zin.Zan shows on Hugging Face Jobs, in micro-USD. Off by default.

ZINZAN_LIVE_GPU_FLAVOR is the one switch. Unset, every route below answers exactly as
main does for an unknown path and the heartbeat sweep reads nothing.

Edge contract (tervory-zinzan edge/src/live_tracking.py): POST /v1/agents/zinzan/live-analysis
with the existing signed zinzan-edge service assertion, Idempotency-Key = run_id and a body of
{tenant_id, show_id, run_id, action} where action is "quote", "sync" (start, then heartbeat)
or "stop". Every answer echoes tenant_id, show_id and run_id. Any refusal is a non-200.
"""

import asyncio
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request

import zinzan_tracking
from tenant_db import tenant_scope

PRICES = "https://huggingface.co/api/jobs/hardware"
STEP = ("zinzan.live_gpu", "rig", "gpu", "tank/zinzan_live.py")
HEARTBEAT_MS = 60_000  # The edge ticks every few seconds; a minute of silence is an orphan.
QUOTE_MS = 10 * 60_000
SAMPLES = "/v1/agents/zinzan/live-samples"
FLAVOR = re.compile(r"[a-z0-9][a-z0-9-]{1,40}")
SHOW = re.compile(r"[A-Za-z0-9_-]{1,128}")
LIVE = ("starting", "running", "stopping")


def now_ms():
    return int(time.time() * 1000)


def flavor():
    value = os.environ.get("ZINZAN_LIVE_GPU_FLAVOR", "").strip()
    return value if FLAVOR.fullmatch(value) else ""


def enabled():
    return bool(os.environ.get("ZINZAN_LIVE_GPU_FLAVOR", "").strip())


def missing():
    # Same status and body FastAPI gives a path main does not route.
    return HTTPException(404, "Not Found")


def hard_cap():
    value = os.environ.get("ZINZAN_LIVE_GPU_HARD_CAP_MICROS", "")
    if not (flavor() and value.isascii() and value.isdecimal() and int(value) > 0):
        raise HTTPException(503, "not configured")
    return int(value)


HF = "https://huggingface.co"
JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def client():
    import httpx

    return httpx.AsyncClient(base_url=HF, follow_redirects=False, timeout=30)


async def jobs(method, path, token=None, body=None):
    """The documented HF Jobs REST API (huggingface.co/docs/huggingface_hub/guides/jobs)."""
    import httpx

    headers = {"Authorization": "Bearer " + token} if token else {}
    try:
        async with client() as http:
            response = await http.request(method, path, headers=headers, json=body)
        response.raise_for_status()
        return response.json() if response.content else None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "provider unavailable") from None


def account():
    token = os.environ.get("HF_JOBS_TOKEN", "")
    namespace = os.environ.get("HF_JOBS_NAMESPACE", "").strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", namespace):
        raise HTTPException(503, "not configured")
    return token, namespace


async def price():
    """The provider's published per-minute price for the configured GPU flavour."""
    name = flavor()
    hardware = await jobs("GET", "/api/jobs/hardware")
    entry = next((h for h in hardware or [] if isinstance(h, dict) and h.get("name") == name), None)
    rate = (entry or {}).get("unitCostMicroUSD")
    if not entry or not entry.get("accelerator") or entry.get("unitLabel") != "minute" or type(rate) is not int or rate <= 0:
        raise HTTPException(503, "hardware quote unavailable")
    priced = datetime.now(timezone.utc).date().isoformat()
    digest = hashlib.sha256(f"{name}:{rate}:{PRICES}:{priced}".encode()).hexdigest()
    return {
        "provider": "huggingface_jobs",
        "accelerator": "gpu",
        "flavor": name,
        "quote_id": "hfj-" + digest[:32],
        "micro_usd_per_minute": rate,
        "cost_per_show_hour_micros": 60 * rate,
        "price_source": PRICES,
        "priced_on": priced,
        "expires_ms": now_ms() + QUOTE_MS,
    }


def scope(row):
    return {
        "tenant_id": str(row["tenant_id"]),
        "show_id": row["show_id"],
        "run_id": str(row["run_id"]),
    }


def answer(row, state, samples=()):
    return {
        **scope(row),
        "state": state,
        "accelerator": "gpu",
        "provider": "huggingface_jobs",
        "flavor": row["flavor"],
        "quote_id": row["quote_id"],
        "cap_micros": row["cap_micros"],
        "deadline_ms": row["deadline_ms"],
        "billed_micros": row["billed_minutes"] * row["rate_micros"],
        "samples": list(samples),
    }


async def receipt(conn, row, kind, minute, micros, detail):
    await conn.execute(
        """INSERT INTO tank.zinzan_live_receipts(tenant_id,run_id,show_id,kind,minute,micros,recorded_ms,detail)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING""",
        row["tenant_id"],
        row["run_id"],
        row["show_id"],
        kind,
        minute,
        micros,
        now_ms(),
        json.dumps(detail),
    )


def due(row, at):
    """Whole provider minutes since the claim, never beyond what the store's cap buys."""
    ceiling = row["cap_micros"] // row["rate_micros"]
    return min(ceiling, max(0, math.ceil((min(at, row["deadline_ms"]) - row["started_ms"]) / 60_000)))


async def bill(conn, row, at):
    minutes = due(row, at)
    for minute in range(row["billed_minutes"] + 1, minutes + 1):
        await receipt(conn, row, "minute", minute, row["rate_micros"], {"flavor": row["flavor"]})
    if minutes > row["billed_minutes"]:
        await conn.execute(
            "UPDATE tank.zinzan_live_runs SET billed_minutes=$3 WHERE tenant_id=$1 AND run_id=$2",
            row["tenant_id"],
            row["run_id"],
            minutes,
        )
    return minutes


async def locked(conn, tenant, run):
    return await conn.fetchrow(
        "SELECT * FROM tank.zinzan_live_runs WHERE tenant_id=$1 AND run_id=$2 FOR UPDATE",
        tenant,
        run,
    )


async def cancel(row):
    token, namespace = account()
    if row["namespace"] and row["namespace"] != namespace:
        raise HTTPException(503, "provider namespace changed")
    found = [row["provider_job_id"]] if row["provider_job_id"] else []
    if not found:
        # An unconfirmed launch is found by its labels, so it can still be stopped.
        for job in await jobs("GET", f"/api/jobs/{namespace}", token) or []:
            labels = job.get("labels") or {}
            if (
                labels.get("zinzan-live") == str(row["run_id"])
                and labels.get("zinzan-tenant") == str(row["tenant_id"])
                and (job.get("status") or {}).get("stage") in ("PENDING", "RUNNING")
                and JOB_ID.fullmatch(str(job.get("id")))
            ):
                found.append(job["id"])
    for job in found:
        await jobs("POST", f"/api/jobs/{namespace}/{job}/cancel", token)


async def stop(pool, tenant, run, reason):
    """Idempotent. A refused provider cancel leaves the run stopping, and its timeout still applies."""
    async with pool.acquire() as conn, conn.transaction():
        row = await locked(conn, tenant, run)
        if row is None or row["state"] == "stopped":
            return row
        await conn.execute(
            "UPDATE tank.zinzan_live_runs SET state='stopping',stop_reason=coalesce(stop_reason,$3) WHERE tenant_id=$1 AND run_id=$2",
            tenant,
            run,
            reason,
        )
    await cancel(row)
    async with pool.acquire() as conn, conn.transaction():
        row = await locked(conn, tenant, run)
        if row["state"] == "stopped":
            return row
        minutes = await bill(conn, row, now_ms())
        spent = minutes * row["rate_micros"]
        await receipt(
            conn, row, "stop", 0, 0, {"reason": row["stop_reason"], "billed_micros": spent}
        )
        # Release the unused part of the store's reservation from the account-wide day.
        await conn.execute(
            "UPDATE tank.zinzan_live_days SET reserved=reserved-$2 WHERE day=$1",
            row["reserved_on"],
            row["cap_micros"] - spent,
        )
        await conn.execute(
            "UPDATE tank.zinzan_live_runs SET state='stopped',stopped_ms=$3 WHERE tenant_id=$1 AND run_id=$2",
            tenant,
            run,
            now_ms(),
        )
        await conn.execute(
            "DELETE FROM tank.zinzan_live_samples WHERE tenant_id=$1 AND run_id=$2", tenant, run
        )
        return await conn.fetchrow(
            "SELECT * FROM tank.zinzan_live_runs WHERE tenant_id=$1 AND run_id=$2", tenant, run
        )


def cards(value):
    if not isinstance(value, list) or len(value) > 200:
        raise HTTPException(422, "cards")
    out = []
    for card in value:
        if (
            not isinstance(card, dict)
            or not all(isinstance(card.get(k), str) and 0 < len(card[k]) <= 200 for k in ("card", "sku"))
            or not all(type(card.get(k)) is int for k in ("start_ms", "end_ms", "continuity"))
            or card["start_ms"] >= card["end_ms"]
        ):
            raise HTTPException(422, "cards")
        out.append({k: card[k] for k in ("card", "sku", "category", "start_ms", "end_ms", "continuity")})
    return out


def https(value):
    url = urlsplit(value) if isinstance(value, str) and len(value) <= 4096 else None
    if not url or url.scheme != "https" or not url.hostname or url.username or url.password:
        raise HTTPException(422, "stream")
    return value


def origin():
    value = os.environ.get("TANK_URL", "").rstrip("/")
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.path or url.query or url.username:
        raise HTTPException(503, "not configured")
    return value


async def begin(pool, body, terms):
    tenant, run, show = body["tenant_id"], body["run_id"], body["show_id"]
    cap, deadline, now = body.get("cap_micros"), body.get("deadline_ms"), now_ms()
    if (
        body.get("quote_id") != terms["quote_id"]
        or body.get("micro_usd_per_minute") != terms["micro_usd_per_minute"]
    ):
        raise HTTPException(409, "quote changed")
    if type(cap) is not int or type(deadline) is not int or cap <= 0:
        raise HTTPException(422, "reservation")
    rate = terms["micro_usd_per_minute"]
    minutes = cap // rate
    if minutes < 1 or not now < deadline <= now + minutes * 60_000:
        raise HTTPException(409, "cap reached")
    lock = zinzan_tracking.reviewed()
    stream, offered = https(body.get("stream_hls")), cards(body.get("cards", []))
    limit = hard_cap()
    import controls
    import paid_steps

    await controls.refuse_paid(task="zinzan.live_gpu", path="zinzan.live.start")
    digest = hashlib.sha256(
        json.dumps([show, terms["quote_id"], cap, deadline], separators=(",", ":")).encode()
    ).hexdigest()
    with paid_steps.run_scope(paid_steps.Run(tenant, run, digest)):
        try:
            decision = await paid_steps.admit(
                STEP[0], tenant_id=tenant, owner=STEP[1], kind=STEP[2], source=STEP[3], task=STEP[0]
            )
        except paid_steps.ApprovalRequired as pause:
            # The tenant's paid-step setting decides; nothing is launched until it is approved.
            raise HTTPException(409, pause.detail) from None
    hf_token, namespace = account()
    token = secrets.token_urlsafe(32)
    async with pool.acquire() as conn, conn.transaction():
        # Shared across tenants: the founder's hard cap applies to the whole HF account.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('zinzan-live-day',0))")
        if await conn.fetchrow(
            "SELECT 1 FROM tank.zinzan_live_runs WHERE tenant_id=$1 AND (run_id=$2 OR show_id=$3)",
            tenant,
            run,
            show,
        ):
            raise HTTPException(409, "run conflict")
        reserved = await conn.fetchval(
            "SELECT reserved FROM tank.zinzan_live_days WHERE day=(now() AT TIME ZONE 'UTC')::date"
        )
        if (reserved or 0) + cap > limit:
            raise HTTPException(409, "cap reached")
        await conn.execute(
            """INSERT INTO tank.zinzan_live_days(day,reserved) VALUES((now() AT TIME ZONE 'UTC')::date,$1)
            ON CONFLICT(day) DO UPDATE SET reserved=tank.zinzan_live_days.reserved+excluded.reserved""",
            cap,
        )
        # Commit the once-only claim BEFORE the provider request (as Rig Forge does).
        row = await conn.fetchrow(
            """INSERT INTO tank.zinzan_live_runs(tenant_id,run_id,show_id,quote_id,flavor,rate_micros,
            cap_micros,deadline_ms,started_ms,heartbeat_ms,namespace,token_sha256,cards,paid_step_id)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$9,$10,$11,$12,$13) RETURNING *""",
            tenant,
            run,
            show,
            terms["quote_id"],
            terms["flavor"],
            rate,
            cap,
            deadline,
            now,
            namespace,
            hashlib.sha256(token.encode()).hexdigest(),
            json.dumps(offered),
            decision["step_id"] if decision else STEP[0],
        )
        await receipt(
            conn,
            row,
            "start",
            0,
            0,
            {
                "flavor": terms["flavor"],
                "micro_usd_per_minute": rate,
                "cap_micros": cap,
                "price_source": terms["price_source"],
                "priced_on": terms["priced_on"],
            },
        )
    grant = {
        "mode": "live",
        "tenant_id": str(tenant),
        "show_id": show,
        "run_id": str(run),
        "image": zinzan_tracking.IMAGE + "@" + lock["digest"],
        "flavor": terms["flavor"],
        "runner_sha256": lock["runner_sha256"],
        "tracker_sha256": lock["tracker_sha256"],
        "manifest_sha256": lock["manifest_sha256"],
        "stream_hls": stream,
        "deadline_ms": deadline,
        "samples_url": origin() + SAMPLES,
        "sample_authorization": token,
    }
    try:
        job = await jobs(
            "POST",
            f"/api/jobs/{namespace}",
            hf_token,
            {
                "dockerImage": grant["image"],
                "command": ["python", "/opt/zinzan/bootstrap.py"],
                "arguments": [],
                "environment": {"HF_HUB_DISABLE_TELEMETRY": "1"},
                "secrets": {"ZINZAN_TRACKING_GRANT": json.dumps(grant, separators=(",", ":"))},
                "flavor": terms["flavor"],
                # The provider stops the job at the store's cap even if Tank never speaks again.
                "timeoutSeconds": max(1, (deadline - now) // 1000),
                "labels": {"zinzan-live": str(run), "zinzan-tenant": str(tenant)},
            },
        )
        if not isinstance(job, dict) or not JOB_ID.fullmatch(str(job.get("id"))):
            raise ValueError("provider identifier")
    except Exception:
        with suppress(HTTPException):
            await stop(pool, tenant, run, "launch_unconfirmed")
        raise HTTPException(503, "launch unconfirmed") from None
    async with pool.acquire() as conn:
        started = await conn.fetchrow(
            """UPDATE tank.zinzan_live_runs SET provider_job_id=$3,state='running'
            WHERE tenant_id=$1 AND run_id=$2 AND state='starting' RETURNING *""",
            tenant,
            run,
            job["id"],
        )
    if started is None:
        # A stop raced the launch: cancel the job it could not yet see.
        await jobs("POST", f"/api/jobs/{namespace}/{job['id']}/cancel", hf_token)
        raise HTTPException(409, "run stopped")
    return started


async def heartbeat(pool, body, row):
    tenant, run = row["tenant_id"], row["run_id"]
    if (
        body.get("quote_id") != row["quote_id"]
        or body.get("cap_micros") != row["cap_micros"]
        or body.get("deadline_ms") != row["deadline_ms"]
        or body.get("micro_usd_per_minute") != row["rate_micros"]
    ):
        raise HTTPException(409, "run conflict")
    offered = cards(body.get("cards", []))
    at = now_ms()
    if row["state"] == "stopping":
        row = await stop(pool, tenant, run, "stopping")
        return answer(row, "stopped")
    bought = row["started_ms"] + (row["cap_micros"] // row["rate_micros"]) * 60_000
    if at >= min(row["deadline_ms"], bought):
        return answer(await stop(pool, tenant, run, "cap_reached"), "stopped")
    import controls

    try:
        await controls.refuse_paid(task="zinzan.live_gpu", path="zinzan.live.heartbeat")
    except HTTPException:
        return answer(await stop(pool, tenant, run, "paid_paused"), "stopped")
    async with pool.acquire() as conn, conn.transaction():
        row = await locked(conn, tenant, run)
        if row["state"] not in ("starting", "running"):
            return answer(row, "stopped")
        await bill(conn, row, at)
        await conn.execute(
            "UPDATE tank.zinzan_live_runs SET heartbeat_ms=$3,cards=$4 WHERE tenant_id=$1 AND run_id=$2",
            tenant,
            run,
            at,
            json.dumps(offered),
        )
        batches = await conn.fetch(
            "DELETE FROM tank.zinzan_live_samples WHERE tenant_id=$1 AND run_id=$2 RETURNING sequence,samples",
            tenant,
            run,
        )
        row = await conn.fetchrow(
            "SELECT * FROM tank.zinzan_live_runs WHERE tenant_id=$1 AND run_id=$2", tenant, run
        )
    samples = [s for b in sorted(batches, key=lambda b: b["sequence"]) for s in json.loads(b["samples"])]
    return answer(row, "running", samples)


def sample(value, offered):
    card = offered.get(value.get("card")) if isinstance(value, dict) else None
    box = [value.get(k) for k in ("x", "y", "w", "h")] if card else []
    if not (
        card
        and value.get("continuity") == card["continuity"]
        and type(value.get("frame_ms")) is int
        and type(value.get("until_ms")) is int
        and value["frame_ms"] < value["until_ms"]
        and type(value.get("visible")) is bool
        and all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in box)
        and box[0] + box[2] <= 1
        and box[1] + box[3] <= 1
    ):
        raise HTTPException(422, "sample")
    return {k: value[k] for k in ("card", "continuity", "frame_ms", "until_ms", "visible", "x", "y", "w", "h")}


async def sweep(pool):
    """Stop runs whose edge stopped speaking, or whose deadline passed. Off: reads nothing."""
    if not enabled():
        return []
    at = now_ms()
    with tenant_scope(None, administrative=True):
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT tenant_id,run_id,deadline_ms FROM tank.zinzan_live_runs WHERE state = ANY($1::text[])
                AND (heartbeat_ms<$2 OR deadline_ms<=$3)""",
                list(LIVE),
                at - HEARTBEAT_MS,
                at,
            )
    stopped = []
    for row in rows:
        with tenant_scope(row["tenant_id"]):
            try:
                await stop(pool, row["tenant_id"], row["run_id"], "deadline" if row["deadline_ms"] <= at else "orphan")
                stopped.append(row["run_id"])
            except HTTPException:
                pass  # Retried next sweep; the provider timeout still bounds the spend.
    return stopped


def build_router(tank, authenticate, entitled, selection, identity):
    async def loop():
        import logging

        while True:
            await asyncio.sleep(HEARTBEAT_MS / 2000)
            try:
                await sweep(tank.pool())
            except Exception:
                logging.getLogger(__name__).warning("Zin.Zan live GPU sweep is unavailable.")

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(loop())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    router = APIRouter(lifespan=lifespan)

    async def parse(request, limit=65_536):
        raw = await request.body()
        try:
            body = json.loads(raw) if len(raw) <= limit else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise HTTPException(422, "body")
        return body

    def ids(body):
        try:
            tenant, run = uuid.UUID(str(body["tenant_id"])), uuid.UUID(str(body["run_id"]))
        except (KeyError, ValueError):
            raise HTTPException(422, "scope") from None
        if str(tenant) != body["tenant_id"] or str(run) != body["run_id"]:
            raise HTTPException(422, "scope")
        return tenant, run

    @router.post("/v1/agents/zinzan/live-analysis")
    async def live(request: Request):
        if not enabled():
            raise missing()
        body = await parse(request, 262_144)
        tenant, run = ids(body)
        if not SHOW.fullmatch(str(body.get("show_id", ""))):
            raise HTTPException(422, "show")
        action = body.get("action")
        await authenticate(SimpleNamespace(tenant_id=tenant), request, run)
        body = {**body, "tenant_id": tenant, "run_id": run}
        echo = {"tenant_id": str(tenant), "show_id": body["show_id"], "run_id": str(run)}
        pool = tank.pool()
        with tenant_scope(tenant):
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT * FROM tank.zinzan_live_runs WHERE tenant_id=$1 AND run_id=$2", tenant, run
                )
                grant = await selection(conn, tenant)
            if row and row["show_id"] != body["show_id"]:
                raise HTTPException(409, "run conflict")
            if action == "stop":
                if row:
                    row = await stop(pool, tenant, run, "show_ended")
                    return answer(row, "stopped")
                return {**echo, "state": "stopped"}
            if action == "quote":
                entitled(grant, "video_analysis")
                hard_cap()
                return {**echo, **(await price())}
            if action != "sync":
                raise HTTPException(422, "action")
            if row is None:
                entitled(grant, "video_analysis")
                hard_cap()
                row = await begin(pool, body, await price())
                return await heartbeat(pool, body, row)
            try:
                entitled(grant, "video_analysis")
            except HTTPException:
                return answer(await stop(pool, tenant, run, "package_removed"), "stopped")
            if row["state"] == "stopped":
                return answer(row, "stopped")
            return await heartbeat(pool, body, row)

    @router.post(SAMPLES)
    async def samples(request: Request):
        """Called only by the job, with the run capability Tank passed it as a provider secret."""
        if not enabled():
            raise missing()
        body = await parse(request, 262_144)
        tenant, run = ids(body)
        presented = request.headers.get("authorization", "").removeprefix("Bearer ")
        sequence, values = body.get("sequence"), body.get("samples")
        if type(sequence) is not int or sequence < 1 or not isinstance(values, list) or len(values) > 500:
            raise HTTPException(422, "batch")
        with tenant_scope(tenant):
            async with tank.pool().acquire() as conn, conn.transaction():
                row = await locked(conn, tenant, run)
                if not row or not hmac.compare_digest(
                    hashlib.sha256(presented.encode()).hexdigest(), row["token_sha256"]
                ):
                    raise HTTPException(403, "run capability refused")
                offered = {c["card"]: c for c in json.loads(row["cards"])}
                if row["state"] not in ("starting", "running") or now_ms() >= row["deadline_ms"]:
                    return {"state": "stopped", "cards": []}
                if sequence <= row["sample_sequence"]:
                    raise HTTPException(409, "batch replayed")
                checked = [sample(v, offered) for v in values]
                await conn.execute(
                    "UPDATE tank.zinzan_live_runs SET sample_sequence=$3 WHERE tenant_id=$1 AND run_id=$2",
                    tenant,
                    run,
                    sequence,
                )
                if checked:
                    await conn.execute(
                        "INSERT INTO tank.zinzan_live_samples VALUES($1,$2,$3,$4)",
                        tenant,
                        run,
                        sequence,
                        json.dumps(checked),
                    )
                return {"state": row["state"], "cards": list(offered.values())}

    @router.get("/v1/access/zinzan/live/{show}/receipts")
    async def receipts(show: str, actor=Depends(identity)):
        if not enabled():
            raise missing()
        async with tank.pool().acquire() as conn:
            rows = await conn.fetch(
                """SELECT run_id,kind,minute,micros,recorded_ms,detail FROM tank.zinzan_live_receipts
                WHERE tenant_id=$1 AND show_id=$2 ORDER BY recorded_ms,kind,minute""",
                actor.tenant_id,
                show,
            )
        return {
            "show_id": show,
            "billed_micros": sum(r["micros"] for r in rows),
            "receipts": [{**dict(r), "run_id": str(r["run_id"]), "detail": json.loads(r["detail"])} for r in rows],
        }

    return router
