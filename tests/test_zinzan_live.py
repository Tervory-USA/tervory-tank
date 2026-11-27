"""Live GPU tracking against a disposable Postgres and a fake of the HF Jobs HTTP API.

The fake answers the documented Jobs REST endpoints and shapes behind an httpx MockTransport,
so no request leaves the process and nothing is paid for.
"""

import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

import command
import controls
import paid_steps
import test_idempotency_replay as pg
import zinzan_edge as edge
import zinzan_live as live
import zinzan_tracking as tracking
from command_tools._user_assertion import HEADER, SignedUser, sign_assertion
from tenant_db import bind_tenant_endpoints

server_url = pg.server_url
database = pg.database

KEY = "offline-only"  # Non-secret fixture input shared with the signed-user tests.
NS = "tervory-offline"
PATH = "/v1/agents/zinzan/live-analysis"
T4 = 6667  # Fixture price in micro-USD per minute, shaped like the published t4-small entry.


def hardware(name, rate, gpu):
    return {
        "name": name,
        "prettyName": name,
        "cpu": "4 vCPU",
        "ram": "15 GB",
        "accelerator": {"type": "gpu", "model": gpu, "quantity": "1", "vram": "16 GB", "manufacturer": "Nvidia"}
        if gpu
        else None,
        "unitCostMicroUSD": rate,
        "unitCostUSD": rate / 1_000_000,
        "unitLabel": "minute",
    }


class Jobs:
    """Documented HF Jobs routes: hardware, run, list, cancel."""

    def __init__(self):
        self.jobs, self.calls = {}, []

    def __call__(self, request):
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/api/jobs/hardware":
            return httpx.Response(
                200,
                json=[hardware("cpu-basic", 167, None), hardware("t4-small", T4, "T4"), hardware("l4x1", 13333, "L4")],
            )
        assert request.headers.get("authorization") == "Bearer hf-offline"
        if request.method == "POST" and path == f"/api/jobs/{NS}":
            spec = json.loads(request.content)
            job = {
                **spec,
                "id": "job" + str(len(self.jobs) + 1),
                "createdAt": "2026-11-27T12:00:00.000Z",
                "owner": {"id": "owner", "name": NS, "type": "org"},
                "status": {"stage": "RUNNING", "message": None},
            }
            self.jobs[job["id"]] = job
            return httpx.Response(200, json=job)
        if request.method == "GET" and path == f"/api/jobs/{NS}":
            return httpx.Response(200, json=list(self.jobs.values()))
        if request.method == "POST" and path.endswith("/cancel"):
            self.jobs[path.split("/")[-2]]["status"]["stage"] = "CANCELED"
            return httpx.Response(200)
        return httpx.Response(404)

    def stage(self, job):
        return self.jobs[job]["status"]["stage"]


@pytest.fixture
def hf(monkeypatch):
    fake = Jobs()
    monkeypatch.setattr(
        live,
        "client",
        lambda: httpx.AsyncClient(base_url=live.HF, transport=httpx.MockTransport(fake)),
    )
    return fake


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(ms=1_800_000_000_000)
    monkeypatch.setattr(live, "now_ms", lambda: state.ms)
    return state


def configure(tmp_path, monkeypatch, cap="10000000"):
    path = tmp_path / "reviewed.json"
    lock = {
        "image": tracking.IMAGE,
        "digest": "sha256:" + "a" * 64,
        "commit": "e" * 40,
        "tracker_sha256": "b" * 64,
        "runner_sha256": "c" * 64,
        "manifest_sha256": "d" * 64,
    }
    path.write_text(json.dumps(lock))
    monkeypatch.setattr(tracking, "LOCK", path)
    monkeypatch.setenv("ZINZAN_LIVE_GPU_FLAVOR", "t4-small")
    monkeypatch.setenv("ZINZAN_LIVE_GPU_HARD_CAP_MICROS", cap)
    monkeypatch.setenv("HF_JOBS_TOKEN", "hf-offline")
    monkeypatch.setenv("HF_JOBS_NAMESPACE", NS)
    monkeypatch.setenv("TANK_URL", "https://tank.test")
    monkeypatch.setenv("TANK_KEY_RIG", KEY)
    monkeypatch.setattr(controls, "refuse_paid", AsyncMock())
    admit = AsyncMock(return_value={"step_id": live.STEP[0]})
    monkeypatch.setattr(paid_steps, "admit", admit)
    return lock, admit


def app_for(database, actor):
    app = FastAPI()
    app.include_router(edge.build_router(SimpleNamespace(pool=lambda: database.pool)))
    app.dependency_overrides[command.identity] = lambda: actor.value
    bind_tenant_endpoints(app)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank")


def signed(tenant, payload, key=KEY):
    raw = json.dumps(payload, separators=(",", ":")).encode()
    assertion = sign_assertion(
        "zinzan-edge", SignedUser(str(tenant), "zinzan-edge", "service"), "POST", PATH, raw, key=key
    )
    return dict(
        content=raw,
        headers={HEADER: assertion, "Idempotency-Key": payload["run_id"], "Content-Type": "application/json"},
    )


async def entitle(database, *tenants):
    for tenant in tenants:
        await database.raw.execute(
            "INSERT INTO tank.zinzan_grants VALUES($1,true,ARRAY['video_analysis'],2,'owner',now())", tenant
        )


class Edge:
    """The calls tervory-zinzan edge/src/live_tracking.py makes, with the same fields."""

    def __init__(self, client, tenant, show, clock):
        self.client, self.tenant, self.show, self.clock = client, str(tenant), show, clock
        self.run = str(uuid.uuid5(uuid.NAMESPACE_URL, self.tenant + "/live/" + show))

    async def call(self, action, **fields):
        body = {"tenant_id": self.tenant, "show_id": self.show, "run_id": self.run, "action": action, **fields}
        return await self.client.post(PATH, **signed(self.tenant, body))

    async def start(self, cap):
        terms = (await self.call("quote")).json()
        self.terms = terms
        minutes = cap // terms["micro_usd_per_minute"]
        self.reservation = dict(
            quote_id=terms["quote_id"],
            cap_micros=cap,
            deadline_ms=self.clock.ms + minutes * 60_000,
            micro_usd_per_minute=terms["micro_usd_per_minute"],
        )
        return await self.sync()

    async def sync(self, cards=None):
        return await self.call(
            "sync",
            **self.reservation,
            max_runtime_seconds=max(0, (self.reservation["deadline_ms"] - self.clock.ms) // 1000),
            stream_hls="https://customer-viewer.cloudflarestream.com/signed/manifest/video.m3u8",
            cards=[{"card": "mug", "sku": "MUG-1", "category": "Mugs", "start_ms": 0, "end_ms": 10**13, "continuity": 4}]
            if cards is None
            else cards,
        )


def grant_of(hf, job):
    return json.loads(hf.jobs[job]["secrets"]["ZINZAN_TRACKING_GRANT"])


async def post_samples(client, grant, sequence, samples, token=None):
    return await client.post(
        live.SAMPLES,
        json={"tenant_id": grant["tenant_id"], "run_id": grant["run_id"], "sequence": sequence, "samples": samples},
        headers={"Authorization": "Bearer " + (token or grant["sample_authorization"])},
    )


async def receipts(database, tenant):
    return [
        dict(r)
        for r in await database.raw.fetch(
            "SELECT kind,minute,micros,detail FROM tank.zinzan_live_receipts WHERE tenant_id=$1 ORDER BY recorded_ms,kind,minute",
            tenant,
        )
    ]


@pytest.mark.asyncio
async def test_no_setting_answers_exactly_as_main(database, hf, monkeypatch):
    monkeypatch.delenv("ZINZAN_LIVE_GPU_FLAVOR", raising=False)
    tenant = uuid.uuid4()
    actor = SimpleNamespace(value=command.Actor(tenant, "owner", False, tenant_admin=True))
    main_like = httpx.AsyncClient(transport=httpx.ASGITransport(app=FastAPI()), base_url="http://tank")
    async with app_for(database, actor) as client, main_like:
        body = {"tenant_id": str(tenant), "show_id": "show", "run_id": str(uuid.uuid4()), "action": "quote"}
        for method, path, options in [
            ("POST", PATH, signed(tenant, body)),
            ("POST", PATH, {"content": b"not json"}),
            ("POST", live.SAMPLES, {"json": {}}),
            ("GET", "/v1/access/zinzan/live/show/receipts", {}),
        ]:
            ours = await client.request(method, path, **options)
            theirs = await main_like.request(method, path, **options)
            assert (ours.status_code, ours.json()) == (theirs.status_code, theirs.json()) == (404, {"detail": "Not Found"})

    class Untouched:
        def acquire(self):
            raise AssertionError("the sweep read the database while off")

    assert await live.sweep(Untouched()) == []
    assert hf.calls == [] and paid_steps.VENDOR_STEPS[0][0] == "zinzan.tracking"


@pytest.mark.asyncio
async def test_quote_is_the_published_gpu_price_with_source_and_date(database, hf, clock, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    tenant = uuid.uuid4()
    await entitle(database, tenant)
    actor = SimpleNamespace(value=command.Actor(tenant, "owner", False, tenant_admin=True))
    async with app_for(database, actor) as client:
        side = Edge(client, tenant, "show-a", clock)
        quote = (await side.call("quote")).json()
        assert {k: quote[k] for k in ("tenant_id", "show_id", "run_id")} == {
            "tenant_id": str(tenant), "show_id": "show-a", "run_id": side.run
        }
        assert quote["provider"] == "huggingface_jobs" and quote["accelerator"] == "gpu"
        assert quote["flavor"] == "t4-small" and quote["micro_usd_per_minute"] == T4
        assert quote["cost_per_show_hour_micros"] == 60 * T4
        assert quote["price_source"] == "https://huggingface.co/api/jobs/hardware"
        assert quote["priced_on"] == datetime.now(timezone.utc).date().isoformat()
        assert quote["expires_ms"] > clock.ms and quote["quote_id"].startswith("hfj-")
        assert (await side.call("quote")).json()["quote_id"] == quote["quote_id"]
        assert hf.calls == [("GET", "/api/jobs/hardware")] * 2  # A quote never submits a job.
        monkeypatch.setenv("ZINZAN_LIVE_GPU_FLAVOR", "cpu-basic")
        assert (await side.call("quote")).status_code == 503  # CPU is not a GPU quote.
        monkeypatch.setenv("ZINZAN_LIVE_GPU_FLAVOR", "t4-small")
        monkeypatch.delenv("ZINZAN_LIVE_GPU_HARD_CAP_MICROS")
        assert (await side.call("quote")).status_code == 503  # No hard cap, no quote.
        other = Edge(client, uuid.uuid4(), "show-a", clock)
        assert (await other.call("quote")).status_code in (401, 403)


@pytest.mark.asyncio
async def test_run_bills_each_minute_delivers_job_samples_and_stops(database, hf, clock, tmp_path, monkeypatch):
    lock, admit = configure(tmp_path, monkeypatch)
    tenant = uuid.uuid4()
    await entitle(database, tenant)
    actor = SimpleNamespace(value=command.Actor(tenant, "owner", False, tenant_admin=True))
    async with app_for(database, actor) as client:
        side = Edge(client, tenant, "show-a", clock)
        first = await side.start(10 * T4)
        assert first.status_code == 200, first.text
        run = first.json()
        assert run["state"] == "running" and run["accelerator"] == "gpu"
        assert (run["cap_micros"], run["deadline_ms"]) == (10 * T4, side.reservation["deadline_ms"])
        assert admit.await_args.args == ("zinzan.live_gpu",)
        job = hf.jobs["job1"]
        assert job["dockerImage"] == tracking.IMAGE + "@" + lock["digest"]
        assert job["flavor"] == "t4-small" and job["timeoutSeconds"] == 600
        assert job["labels"] == {"zinzan-live": side.run, "zinzan-tenant": str(tenant)}
        grant = grant_of(hf, "job1")
        assert {k: grant[k] for k in ("tracker_sha256", "manifest_sha256", "runner_sha256")} == {
            k: lock[k] for k in ("tracker_sha256", "manifest_sha256", "runner_sha256")
        }
        assert grant["samples_url"] == "https://tank.test" + live.SAMPLES and grant["mode"] == "live"

        box = {"card": "mug", "continuity": 4, "frame_ms": 1000, "until_ms": 1100, "visible": True,
               "x": 0.2, "y": 0.4, "w": 0.1, "h": 0.1}
        accepted = await post_samples(client, grant, 1, [box])
        assert accepted.status_code == 200 and accepted.json()["cards"][0]["card"] == "mug"
        assert (await post_samples(client, grant, 1, [box])).status_code == 409  # Replayed batch.
        assert (await post_samples(client, grant, 2, [box], token="forged")).status_code == 403
        assert (await post_samples(client, grant, 2, [{**box, "card": "unoffered"}])).status_code == 422

        clock.ms += 150_000
        beat = (await side.sync()).json()
        assert beat["state"] == "running" and beat["samples"] == [box]
        assert (await side.sync()).json()["samples"] == []  # Delivered once.
        minutes = [r for r in await receipts(database, tenant) if r["kind"] == "minute"]
        assert [r["minute"] for r in minutes] == [1, 2, 3] and {r["micros"] for r in minutes} == {T4}

        assert (await side.call("stop")).json()["state"] == "stopped"
        assert hf.stage("job1") == "CANCELED"
        assert (await side.call("stop")).json()["state"] == "stopped"  # Idempotent.
        kinds = [r["kind"] for r in await receipts(database, tenant)]
        assert kinds[0] == "start" and kinds[-1] == "stop" and kinds.count("minute") == 3
        assert (await database.raw.fetchval("SELECT reserved FROM tank.zinzan_live_days")) == 3 * T4
        assert (await post_samples(client, grant, 3, [box])).json() == {"state": "stopped", "cards": []}
        shown = (await client.get("/v1/access/zinzan/live/show-a/receipts")).json()
        assert shown["billed_micros"] == 3 * T4 and len(shown["receipts"]) == 5


@pytest.mark.asyncio
async def test_cap_reached_stops_the_job_and_the_hard_cap_refuses(database, hf, clock, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, cap=str(5 * T4))
    tenant = uuid.uuid4()
    await entitle(database, tenant)
    actor = SimpleNamespace(value=command.Actor(tenant, "owner", False, tenant_admin=True))
    async with app_for(database, actor) as client:
        side = Edge(client, tenant, "show-a", clock)
        assert (await side.start(2 * T4 + 1)).json()["state"] == "running"
        clock.ms += 2 * 60_000
        ended = (await side.sync()).json()
        assert ended["state"] == "stopped" and ended["billed_micros"] == 2 * T4 <= 2 * T4 + 1
        assert hf.stage("job1") == "CANCELED"
        assert (await database.raw.fetchval("SELECT stop_reason FROM tank.zinzan_live_runs")) == "cap_reached"
        too_small = Edge(client, tenant, "show-b", clock)
        assert (await too_small.start(T4 - 1)).status_code == 409  # Not one minute of GPU.
        greedy = Edge(client, tenant, "show-c", clock)
        assert (await greedy.start(4 * T4)).status_code == 409  # 2 billed + 4 > 5 hard cap.
        waiting = Edge(client, tenant, "show-d", clock)
        with paid_steps.run_scope(paid_steps.Run(tenant, uuid.UUID(waiting.run), "x")):
            pause = paid_steps.ApprovalRequired(uuid.uuid4(), live.STEP[0])
        monkeypatch.setattr(paid_steps, "admit", AsyncMock(side_effect=pause))
        refused = await waiting.start(T4)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "paid_step_approval_required"
        assert len(hf.jobs) == 1


@pytest.mark.asyncio
async def test_heartbeat_sweep_stops_an_orphaned_job(database, hf, clock, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    tenant = uuid.uuid4()
    await entitle(database, tenant)
    actor = SimpleNamespace(value=command.Actor(tenant, "owner", False, tenant_admin=True))
    async with app_for(database, actor) as client:
        side = Edge(client, tenant, "show-a", clock)
        assert (await side.start(30 * T4)).json()["state"] == "running"
        clock.ms += live.HEARTBEAT_MS - 1
        assert await live.sweep(database.pool) == []
        clock.ms += 2
        assert await live.sweep(database.pool) == [uuid.UUID(side.run)]
        assert hf.stage("job1") == "CANCELED"
        stop = (await receipts(database, tenant))[-1]
        assert stop["kind"] == "stop" and json.loads(stop["detail"])["reason"] == "orphan"
        assert (await side.sync()).json()["state"] == "stopped"
        assert await live.sweep(database.pool) == []


@pytest.mark.asyncio
async def test_tenants_are_isolated_and_forged_or_replayed_requests_refused(database, hf, clock, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    a, b = uuid.uuid4(), uuid.uuid4()
    await entitle(database, a, b)
    actor = SimpleNamespace(value=command.Actor(a, "owner", False, tenant_admin=True))
    async with app_for(database, actor) as client:
        side = Edge(client, a, "show-a", clock)
        assert (await side.start(10 * T4)).json()["state"] == "running"
        grant = grant_of(hf, "job1")
        body = {"tenant_id": str(b), "show_id": "show-a", "run_id": side.run, "action": "stop"}
        assert (await client.post(PATH, **signed(b, body))).json()["state"] == "stopped"
        assert hf.stage("job1") == "RUNNING"  # Tenant B cannot reach tenant A's run.
        assert (await post_samples(client, {**grant, "tenant_id": str(b)}, 1, [])).status_code == 403
        replay = signed(a, {"tenant_id": str(a), "show_id": "show-a", "run_id": side.run, "action": "stop"})
        forged = signed(a, {"tenant_id": str(a), "show_id": "show-a", "run_id": side.run, "action": "stop"}, key="forged")
        assert (await client.post(PATH, **forged)).status_code == 401
        assert hf.stage("job1") == "RUNNING"
        actor.value = command.Actor(b, "owner", False, tenant_admin=True)
        assert (await client.get("/v1/access/zinzan/live/show-a/receipts")).json()["receipts"] == []
        assert (await client.post(PATH, **replay)).json()["state"] == "stopped"
        assert (await client.post(PATH, **replay)).status_code == 401  # Replayed signature.
        assert hf.stage("job1") == "CANCELED"
