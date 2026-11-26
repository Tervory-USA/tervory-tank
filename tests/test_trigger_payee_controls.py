import asyncio
import base64
import json
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import asyncpg
import httpx
import pgserver
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException

import command
import trigger_payee as payee
import trigger_payee_directory as directory
import trigger_statement_review as review
import vault
from fixtures.payee_inputs import address, details
from tenant_db import TenantPool, tenant_scope
from trigger_commands import CONFIRMED


@pytest.fixture(scope="module")
def local_db(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("payee-db"), cleanup_mode="delete")
    try:
        yield server.get_uri()
    finally:
        server.cleanup()


@pytest_asyncio.fixture
async def clients(local_db, monkeypatch):
    raw = await asyncpg.create_pool(local_db)
    sql = (Path(__file__).parents[1] / "tank/schema.sql").read_text().split(
        "-- BEGIN trigger (new blocks for trigger go here)")[1].split("-- END trigger")[0]
    async with raw.acquire() as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS tank")
        await conn.execute(sql)
        await conn.execute(sql)
        if not await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname='payee_test_user'"):
            await conn.execute("CREATE ROLE payee_test_user NOSUPERUSER NOBYPASSRLS")
        await conn.execute("GRANT USAGE ON SCHEMA tank TO payee_test_user")
        await conn.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON tank.trigger_payee_changes TO payee_test_user")

    async def restricted(conn):
        await conn.execute("SET ROLE payee_test_user")

    limited = await asyncpg.create_pool(local_db, setup=restricted)
    pool = TenantPool(limited)
    actor = command.Actor(uuid4(), uuid4().hex, False, tenant_admin=True)
    other_admin = uuid4().hex
    addresses = {actor.user_id: address(), other_admin: address()}
    current = [actor]

    async def signed_in():
        return current[0]

    async def authorize(value):
        return value

    app = FastAPI()
    app.include_router(payee.router)
    app.include_router(review.router)
    app.dependency_overrides[command.identity] = signed_in
    monkeypatch.setattr(command, "authorized_actor", authorize)
    monkeypatch.setattr(command, "db", lambda: pool)
    monkeypatch.setattr(payee, "admin_addresses", AsyncMock(return_value=addresses))
    monkeypatch.setenv("TANK_VAULT_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    letters = []

    async def send(recipient, purpose, change_id, code=None):
        letters.append((recipient, purpose, change_id, code))

    monkeypatch.setattr(payee, "notify", send)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            yield SimpleNamespace(client=client, pool=pool, actor=actor, current=current, addresses=addresses,
                                  letters=letters, raw=raw)
    finally:
        await limited.close()
        await raw.close()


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
async def test_sealed_change_reverification_cooling_and_audit(clients, caplog):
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
    assert (await f.client.get(ROOT + "/audit/proof")).status_code == 409

    # Advance the committed timestamps together in the disposable database.
    await f.raw.execute("""UPDATE tank.trigger_payee_changes SET verified_at=verified_at-interval '3 days',
        confirmed_at=confirmed_at-interval '3 days',
        effective_at=effective_at-interval '3 days' WHERE tenant_id=$1 AND id=$2""", f.actor.tenant_id, UUID(change))
    next_change, next_code = await stage(f, details())
    assert (await verify(f, next_change, next_code)).status_code == 200
    assert (await confirm(f, next_change)).status_code == 200
    proof = await f.client.get(ROOT + "/audit/proof")
    assert proof.json() == {"tenant_id": str(f.actor.tenant_id), "verified": True}
    [new, old] = (await f.client.get(ROOT + "/history/changes")).json()["changes"]
    assert new["old_last_four"] == old["last_four"] == bank["account_number"][-4:]
    assert await f.raw.fetchval("""SELECT effective_at-confirmed_at FROM tank.trigger_payee_changes
        WHERE tenant_id=$1 AND id=$2""", f.actor.tenant_id, UUID(next_change)) == timedelta(hours=48)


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
async def test_directory_requires_verified_admin_in_bound_org(clients, monkeypatch):
    f = clients
    org, project = "34", "87"
    monkeypatch.setattr(directory.trigger_signin_config, "refresh", AsyncMock())
    monkeypatch.setattr(directory.trigger_signin_config, "config", lambda _: {
        "organisations": {org: str(f.actor.tenant_id)}, "project_id": project})
    monkeypatch.setenv("TRIGGER_PAYEE_DIRECTORY_TOKEN", uuid4().hex)
    grants = [{"id": uuid4().hex, "details": {"resourceOwner": org}, "projectId": project,
               "roleKeys": ["org_admin"], "state": "USER_GRANT_STATE_ACTIVE", "userId": subject}
              for subject in f.addresses]
    verified = True

    async def provider(method, url, workspace, headers, **kwargs):
        assert workspace and headers["x-zitadel-orgid"] == org
        if method == "POST":
            assert kwargs["json"]["queries"] == [{"projectIdQuery": {"projectId": project}}]
            offset = int(kwargs["json"]["query"]["offset"])
            return {"details": {"totalResult": str(len(grants))}, "result": grants[offset:offset+1]}
        subject = url.rsplit("/", 1)[-1]
        return {"user": {"id": subject, "state": "USER_STATE_ACTIVE", "human": {
            "email": {"email": f.addresses[subject], "isEmailVerified": verified}}}}

    monkeypatch.setattr(directory.identity_oidc, "fetch", provider)
    assert await directory.admin_addresses(f.actor) == f.addresses
    verified = False
    with pytest.raises(HTTPException):
        await directory.admin_addresses(f.actor)
    verified = True
    grants[0]["details"]["resourceOwner"] = uuid4().hex
    with pytest.raises(HTTPException):
        await directory.admin_addresses(f.actor)


@pytest.mark.asyncio
async def test_wording_fails_closed_and_only_challenge_mail_has_code(monkeypatch):
    sender = SimpleNamespace(send=AsyncMock())
    monkeypatch.setattr(directory.SmtpMailer, "from_env", lambda: sender)
    monkeypatch.delenv("TRIGGER_PAYEE_NOTICE_WORDING", raising=False)
    change, code, recipient = uuid4(), uuid4().hex, address()
    with pytest.raises(HTTPException):
        await directory.notify(recipient, "verify", change, code)
    monkeypatch.setenv("TRIGGER_PAYEE_NOTICE_WORDING", json.dumps({
        "verify": {"subject": "verify", "body": "{change_id} {code}"},
        "alert": {"subject": "change", "body": "{change_id}"}}))
    await directory.notify(recipient, "verify", change, code)
    await directory.notify(recipient, "alert", change)
    verify_mail, alert = [c.args[0] for c in sender.send.await_args_list]
    assert verify_mail == {"to": recipient, "subject": "verify", "text": f"{change} {code}"}
    assert alert == {"to": recipient, "subject": "change", "text": str(change)}


@pytest.mark.asyncio
async def test_statement_results_are_read_only_tenant_bound_and_minimal(clients, monkeypatch):
    f = clients
    refs = [uuid4().hex for _ in range(9)]
    ids = [str(uuid4()) for _ in refs]
    rows = [{"reference": ref, "currency": "ZAR", "amount": "12.50"} for ref in refs]
    invoices = [{"id": ident, "invoice_number": ref, "currency": "ZAR", "amount_due": "12.50", "status": "Sent"}
                for ref, ident in zip(refs, ids, strict=True)]

    async def read(actor, resource, *, params):
        assert actor == f.actor and resource == "invoices"
        offset = params["offset"]
        return {"count": len(invoices), "results": invoices[offset:offset+3]}

    monkeypatch.setattr(review, "upstream", read)
    rows[1]["amount"] = "1.00"
    rows[2]["amount"] = "12.51"
    rows[3].pop("reference")
    rows[4]["currency"] = "USD"
    rows[5]["reference"] = rows[6]["reference"]
    rows[7]["amount"] = "-12.50"
    invoices[8]["status"] = "Paid"
    result = await f.client.post("/v1/trigger/crm/statements/review", json=rows)
    assert result.status_code == 200
    records = result.json()["rows"]
    assert [r["result"] for r in records] == [
        "exact", "partial", "overpaid", "missing_reference", "currency_mismatch", "ambiguous_reference",
        "ambiguous_reference", "invalid_amount", "invoice_not_open"]
    assert records[0]["invoice_id"] == ids[0]
    assert all(r["invoice_id"] is None for r in records[1:])
    assert all(ref not in result.text for ref in refs)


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
