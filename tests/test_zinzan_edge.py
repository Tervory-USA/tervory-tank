"""The Worker wire contract against a disposable Postgres database; no provider jobs."""

import asyncio
import json
from pathlib import Path
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

import command
import controls
import paid_steps
import test_idempotency_replay as pg
import test_zinzan_console as console_test
import zinzan_edge as edge
import zinzan_tracking as tracking
from command_tools._user_assertion import HEADER, SignedUser, sign_assertion
from tenant_db import bind_tenant_endpoints

server_url = pg.server_url
database = pg.database
room = console_test.room


async def enable_channel_rls(admin):
    await admin.execute("ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY")
    await admin.execute(
        (Path(__file__).resolve().parents[1] / "tank/schema.sql").read_text()
    )


def lockfile(tmp_path, monkeypatch):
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
    monkeypatch.setenv("ZINZAN_TRACKING_JOB_CAP_MICROS", "100")
    monkeypatch.setenv("ZINZAN_TRACKING_DAY_CAP_MICROS", "150")
    return path, lock


def test_requires_reviewed_digest_and_both_caps(tmp_path, monkeypatch):
    path, lock = lockfile(tmp_path, monkeypatch)
    for digest in [None, "latest", "a" * 64, "sha256:abc"]:
        path.write_text(json.dumps({**lock, "digest": digest}))
        with pytest.raises(HTTPException, match="not configured"):
            tracking.configured()
    path.write_text(json.dumps(lock))
    assert tracking.deadline() > time.time()
    for name in ["ZINZAN_TRACKING_JOB_CAP_MICROS", "ZINZAN_TRACKING_DAY_CAP_MICROS"]:
        with monkeypatch.context() as scope:
            scope.delenv(name)
            with pytest.raises(HTTPException, match="not configured"):
                tracking.configured()
    with pytest.raises(HTTPException, match="tracking cap"):
        tracking.price(101, 1, 100)


@pytest.mark.asyncio
async def test_signed_delivery_grants_replay_and_atomic_daily_cap(
    database, tmp_path, monkeypatch
):
    _, lock = lockfile(tmp_path, monkeypatch)
    rate = AsyncMock(return_value=100)
    monkeypatch.setattr(tracking, "hardware", rate)
    monkeypatch.setattr(controls, "refuse_paid", AsyncMock())
    monkeypatch.setattr(
        paid_steps, "admit", AsyncMock(return_value={"step_id": "zinzan.tracking"})
    )
    # Non-secret fixture input shared with the signed-user tests.
    fixture = "offline-only"
    monkeypatch.setenv("TANK_KEY_RIG", fixture)
    a, b = uuid.uuid4(), uuid.uuid4()
    actor = command.Actor(a, "shop-owner", False, tenant_admin=True)
    app = FastAPI()
    app.include_router(edge.build_router(SimpleNamespace(pool=lambda: database.pool)))
    app.dependency_overrides[command.identity] = lambda: actor
    app.dependency_overrides[edge.zinzan_channels.console_actor] = lambda: actor
    bind_tenant_endpoints(app)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://tank"
    ) as client:

        def signed(path, tenant, payload, key):
            raw = json.dumps(payload, separators=(",", ":")).encode()
            assertion = sign_assertion(
                "zinzan-edge",
                SignedUser(str(tenant), "zinzan-edge", "service"),
                "POST",
                path,
                raw,
                key=fixture,
            )
            return dict(
                content=raw,
                headers={
                    HEADER: assertion,
                    "Idempotency-Key": str(key),
                    "Content-Type": "application/json",
                },
            )

        choose = "/v1/access/zinzan/packages"
        path = "/v1/agents/zinzan/packages"
        grant_path = "/v1/agents/zinzan/grants"
        options = {"enabled": True, "addons": ["analytics_rollups", "video_analysis"]}
        first = await client.put(choose, json=options)
        assert first.status_code == 200 and first.json()["squads"] == ["zinzan"]
        assert (await client.put(choose, json=options)).json() == first.json()
        assert (
            await client.post(
                grant_path, **signed(grant_path, b, {"tenant_id": str(b)}, b)
            )
        ).json()["squads"] == []
        key = uuid.uuid4()
        payload = {
            "id": str(key),
            "reference": str(uuid.uuid4()),
            "tenant_id": str(a),
            "operation": "analytics_rollups",
            "counts": [],
        }
        params = signed(path, a, payload, key)
        delivered = await client.post(path, **params)
        assert delivered.status_code == 200 and delivered.json()["state"] == "delivered"
        assert (await client.post(path, **params)).status_code == 401
        assert (
            await client.post(path, **signed(path, a, payload, key))
        ).json() == delivered.json()
        assert (
            await client.post(path, **signed(path, b, payload, key))
        ).status_code == 401
        assert (
            await client.post(
                path,
                **signed(path, a, {**payload, "reference": str(uuid.uuid4())}, key),
            )
        ).status_code == 409
        analysis = "/v1/agents/zinzan/analysis"

        async def launch(job):
            body = {
                "tenant_id": str(a),
                "job_id": str(job),
                "video_id": "owned",
                "provider": "huggingface_jobs",
                "cost_cap_micros": 100,
                "runner_sha256": lock["runner_sha256"],
                "manifest_sha256": lock["manifest_sha256"],
                "moments": [
                    {
                        "start": 0,
                        "end": 1,
                        "product_id": "sku",
                        "keyframe": {"t": 0, "x": 0, "y": 0, "w": 0.5, "h": 0.5},
                    }
                ],
            }
            return await client.post(analysis, **signed(analysis, a, body, job))

        jobs = [uuid.uuid4(), uuid.uuid4()]
        responses = await asyncio.gather(*(launch(j) for j in jobs))
        assert sorted(r.status_code for r in responses) == [200, 409]
        idx = next(i for i, r in enumerate(responses) if r.status_code == 200)
        grant = responses[idx].json()
        assert (
            grant["image"] == tracking.IMAGE + "@" + lock["digest"]
            and grant["cost_cap_micros"] == 100
        )
        assert (await launch(jobs[idx])).json() == grant
        with monkeypatch.context() as scope:
            scope.setenv("ZINZAN_TRACKING_DAY_CAP_MICROS", "99")
            assert (await launch(jobs[idx])).status_code == 409
        assert (
            await database.raw.fetchval(
                "SELECT sum(cost) FROM tank.zinzan_tracking_days"
            )
            == 100
        )
        assert (await client.put(choose, json={"enabled": False, "addons": []})).json()[
            "squads"
        ] == []
        assert (
            await client.post(path, **signed(path, a, payload, key))
        ).status_code == 403


@pytest.mark.asyncio
async def test_brand_control_rebinding_and_admin_notifications(room, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from contextlib import asynccontextmanager

    await room.owner.execute(
        (Path(__file__).resolve().parents[1] / "tank/schema.sql").read_text()
    )
    with pytest.raises(HTTPException, match="not configured"):
        await edge.zinzan_channels.require_channel_rls(room.owner)
    await enable_channel_rls(room.owner)
    await room.owner.execute(f'GRANT USAGE ON SCHEMA tank TO "{room.role}"')
    await room.owner.execute(
        f'GRANT SELECT,INSERT,UPDATE,DELETE ON tank.zinzan_link_codes,tank.zinzan_channels,tank.zinzan_channel_notices TO "{room.role}"'
    )
    await room.owner.execute(
        f'GRANT USAGE ON SEQUENCE tank.zinzan_channel_notices_sequence_seq TO "{room.role}"'
    )

    @asynccontextmanager
    async def owner_connection():
        yield room.owner

    room.pool.admin_pool = SimpleNamespace(acquire=owner_connection)

    a, b = uuid.uuid4(), uuid.uuid4()
    actor = command.Actor(a, "owner", False, tenant_admin=True)
    app = FastAPI()
    app.include_router(edge.build_router(SimpleNamespace(pool=lambda: room.pool)))
    app.dependency_overrides[command.identity] = lambda: actor
    app.dependency_overrides[edge.zinzan_channels.console_actor] = lambda: actor
    bind_tenant_endpoints(app)
    base = "/v1/access/zinzan/channel"
    bind = "/v1/services/tngo/zinzan/bind"
    service = {"Authorization": "Bearer offline-only"}
    monkeypatch.setenv("ZINZAN_TNGO_SERVICE_TOKEN", "offline-only")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://tank"
    ) as client:

        async def issue():
            result = await client.post(base + "/link")
            assert (
                result.status_code == 200
                and result.headers["Cache-Control"] == "no-store"
            )
            return result.json()["link_code"]

        now = datetime.now(timezone.utc)
        code = await issue()
        payload = dict(
            link_code=code,
            channel_slug="offline-channel",
            channel_id="channel-id",
            approved_by="channel-admin",
            approved_at=now.isoformat(),
        )
        assert (await client.post(bind, json=payload)).status_code == 403
        assert (
            await client.post(
                bind, json={"channel_slug": "offline-channel"}, headers=service
            )
        ).status_code == 422
        wrong = str(b) + "." + code.partition(".")[2]
        assert (
            await client.post(
                bind, json={**payload, "link_code": wrong}, headers=service
            )
        ).status_code == 403
        await room.owner.execute(
            "UPDATE tank.zinzan_link_codes SET expires=now() WHERE tenant_id=$1", a
        )
        assert (
            await client.post(bind, json=payload, headers=service)
        ).status_code == 403
        payload["link_code"] = await issue()
        first = await client.post(bind, json=payload, headers=service)
        assert first.status_code == 200
        assert (
            await client.post(bind, json=payload, headers=service)
        ).status_code == 403
        actor = command.Actor(b, "other", False, tenant_admin=True)
        assert (await client.get(base)).json()["binding"] is None
        payload.update(
            link_code=await issue(),
            approved_at=(now + timedelta(seconds=1)).isoformat(),
        )
        second = await client.post(bind, json=payload, headers=service)
        assert second.status_code == 200
        assert (
            await room.owner.fetchval("SELECT count(*) FROM tank.zinzan_channels") == 1
        )
        actor = command.Actor(a, "owner", False, tenant_admin=True)
        old = (await client.get(base)).json()
        assert old["binding"] is None and [
            n["event"] for n in old["notifications"]
        ] == ["tngo.connected", "tngo.unbound"]
        actor = command.Actor(b, "member", False, tenant_admin=False)
        assert (await client.get(base)).status_code == 403
        assert (await client.post(base + "/link")).status_code == 403
        assert (await client.delete(base)).status_code == 403
        lookup = "/v1/services/tngo/zinzan/binding"
        assert (
            await client.post(lookup, json={"channel_id": "channel-id"})
        ).status_code == 403
        assert (
            await client.post(lookup, json={"channel_id": ""}, headers=service)
        ).status_code == 422
        assert (
            await client.post(
                lookup, json={"channel_id": "channel-id", "tenant": str(a)}, headers=service
            )
        ).status_code == 422
        found = (
            await client.post(lookup, json={"channel_id": "channel-id"}, headers=service)
        ).json()["binding"]
        assert found["binding_id"] == second.json()["binding"]["binding_id"]
        assert found["slug"] == "offline-channel" and "tenant_id" not in found
        assert (
            await client.post(lookup, json={"channel_id": "other"}, headers=service)
        ).json() == {"binding": None}
        release = {k: payload[k] for k in ("channel_id", "approved_at", "approved_by")}
        release["binding_id"] = first.json()["binding"]["binding_id"]
        path = "/v1/services/tngo/zinzan/unbind"
        assert (
            await client.post(path, json=release, headers=service)
        ).status_code == 409
        release["binding_id"] = second.json()["binding"]["binding_id"]
        assert (await client.post(path, json=release)).status_code == 403
        assert (
            await client.post(path, json=release, headers=service)
        ).status_code == 200
        actor = command.Actor(b, "other", False, tenant_admin=True)
        assert (await client.get(base)).json()["binding"] is None
        assert (
            await client.post(lookup, json={"channel_id": "channel-id"}, headers=service)
        ).json() == {"binding": None}
        await paid_steps.register(
            room.owner, "zinzan.tracking", "rig", "gpu", "tank/zinzan_tracking.py"
        )


@pytest.mark.asyncio
async def test_forwarded_console_uses_admin_identity_and_rejects_replay(
    database, monkeypatch
):
    import main

    await enable_channel_rls(database.raw)
    monkeypatch.setattr(main, "pool", lambda: database.pool)
    monkeypatch.setenv("TANK_KEY_RIG", "offline-only")
    tenant = uuid.uuid4()
    app = FastAPI()
    app.include_router(edge.build_router(SimpleNamespace(pool=lambda: database.pool)))
    bind_tenant_endpoints(app)
    path = "/v1/access/zinzan/channel/link"

    def headers(role):
        return {
            HEADER: sign_assertion(
                "zinzan-edge",
                SignedUser(str(tenant), "console-user", role),
                "POST",
                path,
                b"",
                key="offline-only",
            ),
            "X-Tervory-Tenant": str(tenant),
        }

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://tank"
    ) as client:
        assert (await client.post(path, headers=headers("service"))).status_code == 403
        signed = headers("admin")
        assert (await client.post(path, headers=signed)).status_code == 200
        assert (await client.post(path, headers=signed)).status_code == 401
        wrong = {**headers("admin"), "X-Tervory-Tenant": str(uuid.uuid4())}
        assert (await client.post(path, headers=wrong)).status_code == 401


@pytest.mark.asyncio
async def test_channel_tables_enforce_rls_for_non_owner(room):
    from tenant_db import tenant_scope

    a, b = uuid.uuid4(), uuid.uuid4()
    await room.owner.execute(
        (Path(__file__).resolve().parents[1] / "tank/schema.sql").read_text()
    )
    await enable_channel_rls(room.owner)
    await room.owner.execute(f'GRANT USAGE ON SCHEMA tank TO "{room.role}"')
    await room.owner.execute(
        f'GRANT SELECT,UPDATE ON tank.zinzan_channels,tank.zinzan_channel_notices,tank.zinzan_link_codes TO "{room.role}"'
    )
    await room.owner.execute(
        "INSERT INTO tank.zinzan_channels(tenant_id,channel_id,slug,approved_by,approved_at) VALUES($1,'id','channel','owner',now())",
        a,
    )
    await room.owner.execute(
        "INSERT INTO tank.zinzan_channel_notices(tenant_id,event,slug) VALUES($1,'tngo.connected','channel')",
        a,
    )
    await room.owner.execute(
        "INSERT INTO tank.zinzan_link_codes VALUES($1,$2,now())", a, b"offline"
    )
    for tenant, expected in [(a, 1), (b, 0), (None, 0)]:
        with tenant_scope(tenant):
            async with room.pool.acquire() as conn:
                for table in (
                    "zinzan_channels",
                    "zinzan_channel_notices",
                    "zinzan_link_codes",
                ):
                    assert (
                        await conn.fetchval("SELECT count(*) FROM tank." + table)
                        == expected
                    )
                if expected == 0:
                    assert (
                        await conn.execute(
                            "UPDATE tank.zinzan_channels SET approved_by='other' WHERE tenant_id=$1",
                            a,
                        )
                        == "UPDATE 0"
                    )
