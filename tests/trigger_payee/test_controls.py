import asyncio
import base64
import os
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from fastapi import FastAPI, HTTPException

import command
import trigger_payee as payee
import vault
from fixtures.payee_inputs import address, details
from tenant_db import tenant_scope
from trigger_commands import CONFIRMED


ROOT = "/v1/trigger/crm/payee"


async def stage(f, bank, **kwargs):
    response = await f.client.post(ROOT + "/changes", json={**bank, **kwargs})
    assert response.status_code == 200
    assert set(response.json()) == {"change_id"}
    change = response.json()["change_id"]
    [(recipient, _, _, code)] = [item for item in f.letters if item[1:3] == ("verify", UUID(change))]
    assert recipient == f.addresses[f.actor.user_id]
    return change, code


async def verify(f, change, code):
    return await f.client.post(ROOT + "/changes/" + change + "/verify", json={"code": code})


async def confirm(f, change, card=None):
    binding = CONFIRMED.set((f.current[0].tenant_id, f.current[0].user_id, card or uuid4(),
                             payee.CONFIRM_TOOL, {"change_id": change}))
    try:
        return await f.client.post(ROOT + "/confirm", json={"change_id": change})
    finally:
        CONFIRMED.reset(binding)


@pytest.mark.asyncio
async def test_sealed_change_reverification_cooling_and_audit(clients, caplog, monkeypatch):
    f = clients
    bank = details()
    assert (await f.client.post(ROOT + "/changes", json={**bank, "cooling_hours": 23})).status_code == 422
    invalid = await f.client.post(ROOT + "/changes", json={**bank, "extra": bank["account_number"]})
    assert invalid.status_code == 422 and bank["account_number"] not in invalid.text
    change, code = await stage(f, bank, cooling_hours=48)
    row = await f.raw.fetchrow("SELECT * FROM tank.trigger_payee_changes WHERE tenant_id=$1 AND id=$2",
                               f.actor.tenant_id, UUID(change))
    assert all(v not in str(dict(row)) for v in bank.values())
    assert code not in str(dict(row))
    assert vault.open_seal(row["details_sealed"], payee.scope(f.actor.tenant_id, change)) == bank
    with pytest.raises(HTTPException):
        vault.open_seal(row["details_sealed"], payee.scope(uuid4(), change))
    assert (await confirm(f, change)).status_code == 409
    assert (await verify(f, change, uuid4().hex)).status_code == 403
    assert (await verify(f, change, code)).status_code == 200
    assert (await verify(f, change, code)).status_code == 403
    assert (await f.client.post(ROOT + "/confirm", json={"change_id": change})).status_code == 409
    card = uuid4()
    result = await confirm(f, change, card)
    assert result.status_code == 200
    assert (await confirm(f, change, card)).json() == result.json()
    assert sorted(item[0] for item in f.letters if item[1] == "alert") == sorted(f.addresses.values())
    for value in bank.values():
        assert value not in str(f.letters) and value not in caplog.text
    log = await f.client.get(ROOT + "/history/changes")
    [audit] = log.json()["changes"]
    assert audit["actor_id"] == f.actor.user_id and audit["old_last_four"] is None
    assert audit["last_four"] == bank["account_number"][-4:] and code not in log.text
    assert all(value not in log.text + result.text for value in bank.values())
    with tenant_scope(f.actor.tenant_id):
        previous = await payee.latest(f.pool, f.actor.tenant_id)
        assert not previous["active"]
        assert previous["effective_at"] - row["expires_at"] > timedelta(hours=47)
    assert (await f.client.post(ROOT + "/changes", json=details())).status_code == 409
    proof_credential = uuid4().hex
    monkeypatch.setenv("TRIGGER_PAYEE_PROOF_TENANT", str(f.actor.tenant_id))
    monkeypatch.setenv("TRIGGER_PAYEE_PROOF_TOKEN", proof_credential)
    proof_headers = {"x-payee-audit": proof_credential}
    assert (await f.client.get(ROOT + "/audit/proof")).status_code == 404
    assert (await f.client.get(ROOT + "/audit/proof", headers=proof_headers)).status_code == 409

    # Advance the committed timestamps together in the disposable database.
    await f.raw.execute("""UPDATE tank.trigger_payee_changes SET verified_at=verified_at-interval '3 days',
        confirmed_at=confirmed_at-interval '3 days',
        effective_at=effective_at-interval '3 days' WHERE tenant_id=$1 AND id=$2""", f.actor.tenant_id, UUID(change))
    next_change, next_code = await stage(f, details())
    assert (await verify(f, next_change, next_code)).status_code == 200
    assert (await confirm(f, next_change)).status_code == 200
    proof = await f.client.get(ROOT + "/audit/proof", headers={**proof_headers, "x-tervory-tenant": str(uuid4())})
    assert proof.json() == {"tenant_id": str(f.actor.tenant_id), "verified": True}
    [new, old] = (await f.client.get(ROOT + "/history/changes")).json()["changes"]
    assert new["old_last_four"] == old["last_four"] == bank["account_number"][-4:]
    assert await f.raw.fetchval("""SELECT effective_at-confirmed_at FROM tank.trigger_payee_changes
        WHERE tenant_id=$1 AND id=$2""", f.actor.tenant_id, UUID(next_change)) == timedelta(hours=48)
    # A regression that activated the latest revision before its store-specific interval must fail live proof.
    await f.raw.execute("""UPDATE tank.trigger_payee_changes SET
        verified_at=now()-interval '26 hours', confirmed_at=now()-interval '25 hours',
        effective_at=now()-interval '1 hour' WHERE tenant_id=$1 AND id=$2""", f.actor.tenant_id, UUID(next_change))
    assert (await f.client.get(ROOT + "/audit/proof", headers=proof_headers)).status_code == 409


@pytest.mark.asyncio
async def test_rls_actor_isolation_alert_failure_and_expiry(clients, monkeypatch):
    f = clients
    change, code = await stage(f, details())
    other = command.Actor(uuid4(), f.actor.user_id, False, tenant_admin=True)
    f.current[0] = other
    assert (await verify(f, change, code)).status_code == 403
    assert (await f.client.get(ROOT + "/history/changes")).json() == {"changes": []}
    with tenant_scope(other.tenant_id):
        assert not await f.pool.fetchval("SELECT EXISTS(SELECT FROM tank.trigger_payee_changes WHERE id=$1)", UUID(change))
    with tenant_scope(f.actor.tenant_id):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await f.pool.execute("UPDATE tank.trigger_payee_changes SET tenant_id=$1 WHERE id=$2", other.tenant_id, UUID(change))
    f.current[0] = command.Actor(f.actor.tenant_id, uuid4().hex, False, tenant_admin=True)
    assert (await verify(f, change, code)).status_code == 403
    f.current[0] = command.Actor(f.actor.tenant_id, f.actor.user_id, True, tenant_admin=False)
    assert (await verify(f, change, code)).status_code == 403
    f.current[0] = f.actor
    assert (await verify(f, change, code)).status_code == 200
    original = f.addresses[f.actor.user_id]
    f.addresses[f.actor.user_id] = address()
    assert (await confirm(f, change)).status_code == 403
    f.addresses[f.actor.user_id] = original
    monkeypatch.setattr(payee, "notify", AsyncMock(side_effect=HTTPException(503)))
    assert (await confirm(f, change)).status_code == 503
    assert (await f.client.get(ROOT + "/history/changes")).json() == {"changes": []}
    await f.raw.execute("UPDATE tank.trigger_payee_changes SET expires_at=now() WHERE tenant_id=$1 AND id=$2",
                        f.actor.tenant_id, UUID(change))
    assert (await confirm(f, change)).status_code == 409


@pytest.mark.asyncio
async def test_concurrent_proposals_cannot_replace_a_newer_version(clients):
    f = clients
    proposals = [await stage(f, details()) for _ in range(2)]
    for change, code in proposals:
        assert (await verify(f, change, code)).status_code == 200
    results = await asyncio.gather(*(confirm(f, change) for change, _ in proposals))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert len((await f.client.get(ROOT + "/history/changes")).json()["changes"]) == 1


@pytest.mark.asyncio
async def test_existing_command_confirm_only_persists_the_change_id(local_db, monkeypatch):
    import test_command as existing
    import trigger_console

    runtime = existing.runtime.__wrapped__(monkeypatch)
    monkeypatch.setenv("POOL_SCHEMA_DATABASE_URL", local_db)
    generator = existing.command_pool.__wrapped__()
    pool = await anext(generator)
    try:
        runtime.pool = lambda: pool
        runtime.app = app = FastAPI()
        app.include_router(command.router)
        app.include_router(trigger_console.router)
        app.include_router(payee.router)
        actor = command.Actor(uuid4(), uuid4().hex, False, tenant_admin=True)
        app.dependency_overrides[command.identity] = lambda: actor
        monkeypatch.setattr(command, "db", lambda: pool)
        monkeypatch.setattr(payee, "admin_addresses", AsyncMock(return_value={actor.user_id: address()}))
        monkeypatch.setenv("TANK_VAULT_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
        monkeypatch.setenv("TRIGGER_PAYEE_DIRECTORY_TOKEN", uuid4().hex)
        monkeypatch.setenv("TRIGGER_PAYEE_NOTICE_WORDING", "{}")
        capture = AsyncMock()
        monkeypatch.setattr(payee, "notify", capture)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            bank = details()
            change = (await client.post(ROOT + "/changes", json=bank)).json()["change_id"]
            code = capture.await_args.args[3]
            assert (await client.post(ROOT + f"/changes/{change}/verify", json={"code": code})).is_success
            response = await client.post("/v1/command/trigger/console/propose",
                                         json={"tool": payee.CONFIRM_TOOL, "arguments": {"change_id": change}})
            assert response.status_code == 200
            card = response.json()["card"]
            assert card["arguments"] == {"change_id": change}
            result = await client.post(f"/v1/command/cards/{card['card_id']}", json={"action": "confirm"})
            assert result.json()["status"] == "confirmed"
            state = await pool.fetchval("SELECT state FROM tank.command_threads WHERE tenant_id=$1", actor.tenant_id)
            assert all(value not in state for value in [*bank.values(), code])
    finally:
        await generator.aclose()
