"""Published fragrance authority, with Tank's real FastAPI handlers and disposable Postgres."""

import asyncio
import json
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from command_tools._user_assertion import HEADER, SignedUser, sign_assertion
from storage import PLATFORM_TENANT
from tenant_db import bind_tenant_endpoints
import test_idempotency_replay as postgres
from test_zinzan_edge import enable_channel_rls
import zinzan_edge

server_url = postgres.server_url
database = postgres.database
verify = "/v1/agents/zinzan/shopper/verify"
issue = "/v1/services/tngo/zinzan/shopper"


async def seed_store(database, channel):
    tenant = str(uuid.uuid4())
    binding = await database.raw.fetchval(
        """INSERT INTO tank.zinzan_channels(tenant_id, channel_id, slug, approved_by, approved_at)
           VALUES ($1,$2,$2,'studio',now()) RETURNING binding_id""",
        uuid.UUID(tenant),
        channel,
    )
    await database.raw.execute(
        "INSERT INTO tank.zinzan_grants VALUES ($1,true,'{}',1,'owner',now())",
        uuid.UUID(tenant),
    )
    return tenant, str(binding)


@asynccontextmanager
async def shopper(database, monkeypatch):
    await enable_channel_rls(database.raw)
    tenant, binding = await seed_store(database, "channel-a")
    service_key, edge_key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    monkeypatch.setenv("ZINZAN_TNGO_SERVICE_TOKEN", service_key)
    monkeypatch.setenv("TANK_KEY_RIG", edge_key)
    app = FastAPI()
    app.include_router(
        zinzan_edge.build_router(SimpleNamespace(pool=lambda: database.pool))
    )
    bind_tenant_endpoints(app)
    scope = dict(
        channel_id="channel-a",
        binding_id=str(binding),
        film_id="published-fragrance",
        cart_id="member-cart",
        operation="cart.add",
    )

    def signed(path, body, *, role=None, issued=None):
        raw = json.dumps(body, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json"}
        if path == issue:
            audience, key = "tngo-film-shopper", service_key
            user = SignedUser(PLATFORM_TENANT, "signed-in-member", role or "member")
            headers["Authorization"] = "Bearer " + key
        else:
            audience, key = "zinzan-edge", edge_key
            user = SignedUser(body["tenant_id"], "zinzan-edge", role or "service")
            headers["Idempotency-Key"] = body["tenant_id"]
        headers[HEADER] = sign_assertion(
            audience, user, "POST", path, raw, key=key, now=issued
        )
        return {"content": raw, "headers": headers}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://tank"
    ) as client:
        yield client, signed, scope, tenant, service_key


@pytest.mark.asyncio
async def test_published_fragrance_authority(database, monkeypatch):
    async with shopper(database, monkeypatch) as (
        client,
        signed,
        scope,
        tenant,
        service_key,
    ):
        binding = scope["binding_id"]
        assert (await client.post(issue, json=scope)).status_code == 403
        assert (
            await client.post(issue, **signed(issue, scope, role="guest"))
        ).status_code == 403
        assert (
            await client.post(issue, **signed(issue, scope, issued=1))
        ).status_code == 401
        wrong = {**scope, "channel_id": "other-channel"}
        assert (await client.post(issue, **signed(issue, wrong))).status_code == 403
        attested = signed(issue, scope)
        changed = {
            **attested,
            "content": attested["content"].replace(
                b"published-fragrance", b"another-film"
            ),
        }
        assert (await client.post(issue, **changed)).status_code == 401
        grant = await client.post(issue, **attested)
        assert grant.status_code == 200 and grant.headers["Cache-Control"] == "no-store"
        assert (await client.post(issue, **attested)).status_code == 401
        proof = grant.json()
        remaining = datetime.fromisoformat(proof.pop("expires_at")) - datetime.now(
            timezone.utc
        )
        assert 0 < remaining.total_seconds() <= 61
        assert proof == {
            **scope,
            "member_id": "signed-in-member",
            "tenant_id": tenant,
            "authority": proof["authority"],
        }
        for field, other in dict(
            member_id="other",
            film_id="other",
            channel_id="other",
            tenant_id=str(uuid.uuid4()),
            binding_id=str(uuid.uuid4()),
            cart_id="other",
            operation="checkout.submit",
        ).items():
            bad = {**proof, field: other}
            assert (await client.post(verify, **signed(verify, bad))).status_code == 403
        params = signed(verify, proof)
        assert (
            await client.post(verify, **signed(verify, proof, role="member"))
        ).status_code == 403
        results = await asyncio.gather(
            client.post(verify, **params), client.post(verify, **signed(verify, proof))
        )
        assert sorted(r.status_code for r in results) == [200, 403]
        verified = next(r.json() for r in results if r.status_code == 200)
        assert verified == {k: v for k, v in proof.items() if k != "authority"}
        assert (await client.post(verify, **params)).status_code == 401

        async def next_proof():
            response = await client.post(issue, **signed(issue, scope))
            response.raise_for_status()
            return {k: v for k, v in response.json().items() if k != "expires_at"}

        expired = await next_proof()
        await database.raw.execute(
            "UPDATE tank.zinzan_shopper_authorities SET expires_at=now()"
        )
        assert (await client.post(verify, **signed(verify, expired))).status_code == 403
        pending = await next_proof()
        await database.raw.execute("UPDATE tank.zinzan_grants SET enabled=false")
        assert (await client.post(verify, **signed(verify, pending))).status_code == 403
        assert (await client.post(issue, **signed(issue, scope))).status_code == 403
        await database.raw.execute("UPDATE tank.zinzan_grants SET enabled=true")
        release = dict(
            binding_id=str(binding),
            channel_id="channel-a",
            approved_by="studio",
            approved_at=datetime.now(timezone.utc).isoformat(),
        )
        unbound = await client.post(
            "/v1/services/tngo/zinzan/unbind",
            json=release,
            headers={"Authorization": "Bearer " + service_key},
        )
        assert unbound.status_code == 200
        assert (await client.post(verify, **signed(verify, pending))).status_code == 403
        assert (await client.post(issue, **signed(issue, scope))).status_code == 403


async def waiter_for(conn, blocker):
    # Observe the actual lock dependency. A slow runner cannot turn this into a
    # false success by scheduling the second request after the first commits.
    async with asyncio.timeout(10):
        while True:
            pid = await conn.fetchval(
                """SELECT pid FROM pg_stat_activity
                   WHERE datname=current_database() AND $1=ANY(pg_blocking_pids(pid))""",
                blocker,
            )
            if pid:
                return pid
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_issue_during_another_stores_issue_and_release(database, monkeypatch):
    async with shopper(database, monkeypatch) as (
        client,
        signed,
        scope,
        _,
        service_key,
    ):
        tenant_b, binding_b = await seed_store(database, "channel-b")
        other = {
            **scope,
            "channel_id": "channel-b",
            "binding_id": binding_b,
            "cart_id": "cart-b",
        }
        # Pause A inside the actual issue transaction, after eligibility was read
        # and before the grant's foreign key can acquire its own binding lock.
        await database.raw.execute("""
            CREATE FUNCTION pause_a() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_advisory_xact_lock(2851286);
                RETURN NEW;
            END $$;
            CREATE TRIGGER pause_a BEFORE INSERT ON tank.zinzan_shopper_authorities
            FOR EACH ROW WHEN (NEW.cart_id='member-cart') EXECUTE FUNCTION pause_a()
        """)
        tasks = []
        async with database.raw.acquire() as gate:
            await gate.execute("SELECT pg_advisory_lock(2851286)")
            try:
                issuing = asyncio.create_task(
                    client.post(issue, **signed(issue, scope))
                )
                tasks.append(issuing)
                issuer_pid = await waiter_for(gate, gate.get_server_pid())
                release = dict(
                    binding_id=scope["binding_id"],
                    channel_id=scope["channel_id"],
                    approved_by="studio",
                    approved_at=datetime.now(timezone.utc).isoformat(),
                )
                releasing = asyncio.create_task(
                    client.post(
                        "/v1/services/tngo/zinzan/unbind",
                        json=release,
                        headers={"Authorization": "Bearer " + service_key},
                    )
                )
                tasks.append(releasing)
                await waiter_for(gate, issuer_pid)
                # A is still uncommitted, and its release is waiting for A.
                async with asyncio.timeout(10):
                    issued_b = await client.post(issue, **signed(issue, other))
                assert issued_b.status_code == 200
                assert issued_b.json()["tenant_id"] == tenant_b
                assert not issuing.done() and not releasing.done()
            finally:
                await gate.execute("SELECT pg_advisory_unlock(2851286)")
                await asyncio.gather(*tasks)

        assert issuing.result().status_code == releasing.result().status_code == 200
        proof = issuing.result().json()
        del proof["expires_at"]
        assert (await client.post(verify, **signed(verify, proof))).status_code == 403
        assert (await client.post(issue, **signed(issue, scope))).status_code == 403
        proof_b = issued_b.json()
        del proof_b["expires_at"]
        assert (await client.post(verify, **signed(verify, proof_b))).status_code == 200
