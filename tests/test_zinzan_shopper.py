"""Published fragrance authority, with Tank's real FastAPI handlers and disposable Postgres."""

import asyncio
import json
import secrets
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from command_tools._user_assertion import HEADER, SignedUser, sign_assertion
from storage import PLATFORM_TENANT
from tenant_db import bind_tenant_endpoints
from test_idempotency_replay import database, server_url  # noqa: F401 -- shared pytest fixtures
from test_zinzan_edge import enable_channel_rls
import zinzan_edge


@pytest.mark.asyncio
async def test_published_fragrance_authority(database, monkeypatch):  # noqa: F811
    await enable_channel_rls(database.raw)
    tenant = str(uuid.uuid4())
    service_key, edge_key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    monkeypatch.setenv("ZINZAN_TNGO_SERVICE_TOKEN", service_key)
    monkeypatch.setenv("TANK_KEY_RIG", edge_key)
    binding = await database.raw.fetchval(
        """INSERT INTO tank.zinzan_channels(tenant_id, channel_id, slug, approved_by, approved_at)
           VALUES ($1,'channel-a','fragrance','studio',now()) RETURNING binding_id""",
        uuid.UUID(tenant),
    )
    await database.raw.execute(
        "INSERT INTO tank.zinzan_grants VALUES ($1,true,'{}',1,'owner',now())",
        uuid.UUID(tenant),
    )
    app = FastAPI()
    app.include_router(
        zinzan_edge.build_router(SimpleNamespace(pool=lambda: database.pool))
    )
    bind_tenant_endpoints(app)
    issue = "/v1/services/tngo/zinzan/shopper"
    verify = "/v1/agents/zinzan/shopper/verify"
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
