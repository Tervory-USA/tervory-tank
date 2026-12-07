from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import access
import httpx
import pytest
import pytest_asyncio
import tax_provider
import tax_returns
import tax_routes
import vault
from command import Actor, identity
from fastapi import FastAPI
from test_command import command_pool

__all__ = ["command_pool"]

HERE = Path(__file__).parent / "fixtures/tax_orders"
SALE = (HERE / "mixed.json").read_bytes()
PATH = "/v1/access/tax/orders"
SETTING = "/v1/access/tax/stores/store/reporting"


def sign(key, raw, **changes):
    fields = {
        "tenant": key["tenant_id"],
        "key-id": key["key_id"],
        "timestamp": datetime.now(UTC).isoformat(),
        "nonce": str(uuid4()),
    }
    fields.update(changes)
    message = "\n".join([*fields.values(), hashlib.sha256(raw).hexdigest()]).encode()
    signature = hmac.digest(base64.urlsafe_b64decode(key["key"]), message, "sha256")
    return {
        "x-tank-key": os.environ["TANK_KEY_RIG"],
        "x-tervory-signature": base64.urlsafe_b64encode(signature).decode().rstrip("="),
        **{"x-tervory-" + k: v for k, v in fields.items()},
    }


@pytest_asyncio.fixture
async def rig(command_pool, monkeypatch):
    app = FastAPI()
    app.include_router(tax_routes.router)
    app.include_router(tax_returns.router)
    app.include_router(tax_provider.router)
    tenant = uuid4()
    member = Actor(tenant, "fixture", False, tenant_admin=True)
    app.dependency_overrides[identity] = lambda: member
    for name in ("TANK_VAULT_KEY", "TANK_KEY_RIG", "ACCESS_BROWSER_KEY_RIG"):
        monkeypatch.setenv(name, base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("TAX_REPORTING_ENABLED", "true")
    # Exercise the same non-bypass application role and staged migration as a live Tank.
    role = "tax_app_" + uuid4().hex

    @asynccontextmanager
    async def scoped_connection():
        async with command_pool.acquire() as conn, conn.transaction():
            await conn.execute(f'SET LOCAL ROLE "{role}"')
            yield conn

    monkeypatch.setattr(
        access, "db", lambda: SimpleNamespace(acquire=scoped_connection)
    )
    keys = []

    async def receive(method, path, params, content, *, timeout):
        assert method == "POST" and path == "/internal/tax/order-report-key"
        payload = vault.open_envelope("rig", "tax-order-report", json.loads(content))
        assert params == [("tenant_id", str(tenant))] and payload["tenant_id"] == str(
            tenant
        )
        assert payload["key"].encode() not in content
        keys.append(payload)
        return httpx.Response(204)

    monkeypatch.setitem(
        sys.modules,
        "main",
        SimpleNamespace(_rig_call=receive, box_region=lambda: "us-east"),
    )
    async with command_pool.acquire() as conn:
        schema = (HERE.parents[2] / "tank/schema.sql").read_text()
        await conn.execute("ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY")
        await conn.execute(schema)
        await conn.execute(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOBYPASSRLS')
        await conn.execute(f'GRANT USAGE ON SCHEMA tank TO "{role}"')
        await conn.execute(
            f'GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA tank TO "{role}"'
        )
        await conn.execute(f'GRANT USAGE ON ALL SEQUENCES IN SCHEMA tank TO "{role}"')
        await conn.execute(
            "INSERT INTO tank.tenant_squad(tenant_id,agent,enabled_by) VALUES($1,'rig','fixture')",
            tenant,
        )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as client:
            yield SimpleNamespace(
                client=client, tenant=tenant, keys=keys, pool=command_pool, app=app
            )
    finally:
        async with command_pool.acquire() as conn:
            await conn.execute(f'DROP OWNED BY "{role}"')
            await conn.execute(f'DROP ROLE "{role}"')


async def change(rig, action, confirm=True):
    return await rig.client.post(SETTING, json={"action": action, "confirm": confirm})


@pytest.mark.asyncio
async def test_signing_lifecycle(rig, caplog, monkeypatch):
    rig.app.dependency_overrides[identity] = lambda: Actor(rig.tenant, "member", False)
    assert (await change(rig, "enable")).status_code == 403
    rig.app.dependency_overrides[identity] = lambda: Actor(
        rig.tenant, "admin", False, tenant_admin=True
    )
    assert (await change(rig, "enable", False)).status_code == 403
    enabled = await change(rig, "enable")
    assert enabled.status_code == 200
    key = rig.keys[-1]
    assert (
        len(base64.urlsafe_b64decode(key["key"])) == 32
        and key["key"] not in enabled.text
    )
    assert (await change(rig, "enable")).json() == enabled.json() and len(rig.keys) == 1
    headers = sign(key, SALE)
    accepted = await rig.client.post(PATH, content=SALE, headers=headers)
    assert accepted.status_code == 200
    assert key["key"] not in accepted.text
    assert (
        await rig.client.post(PATH, content=SALE, headers=headers)
    ).status_code == 409
    for headers, raw in [
        ({"x-tank-key": os.environ["TANK_KEY_RIG"]}, SALE),
        (sign(key, SALE, tenant=str(uuid4())), SALE),
        (sign(key, SALE), SALE + b" "),
        (
            sign(
                key,
                SALE,
                timestamp=(datetime.now(UTC) - timedelta(minutes=6)).isoformat(),
            ),
            SALE,
        ),
        (
            sign(
                key,
                SALE,
                timestamp=(datetime.now(UTC) + timedelta(minutes=6)).isoformat(),
            ),
            SALE,
        ),
    ]:
        response = await rig.client.post(PATH, content=raw, headers=headers)
        assert response.status_code == 401 and key["key"] not in response.text
    assert (await change(rig, "rotate", False)).status_code == 403
    assert (await change(rig, "rotate")).status_code == 200
    assert (
        await rig.client.post(PATH, content=SALE, headers=sign(key, SALE))
    ).status_code == 401
    rotated = rig.keys[-1]
    assert rotated["key_id"] != key["key_id"]
    assert (
        await rig.client.post(PATH, content=SALE, headers=sign(rotated, SALE))
    ).json() == accepted.json()
    assert (await change(rig, "disable", False)).status_code == 403
    assert (await change(rig, "disable")).status_code == 200
    assert (
        await rig.client.post(PATH, content=SALE, headers=sign(rotated, SALE))
    ).status_code == 401
    assert key["key"] not in caplog.text and rotated["key"] not in caplog.text
    monkeypatch.delenv("TAX_REPORTING_ENABLED")
    assert (await rig.client.post(PATH)).json() == {"detail": "not configured"}


@pytest.mark.asyncio
async def test_ledger_and_reversals(rig):
    await change(rig, "enable")
    key = rig.keys[-1]

    async def send(raw):
        return await rig.client.post(PATH, content=raw, headers=sign(key, raw))

    results = await asyncio.gather(send(SALE), send(SALE))
    assert all(r.status_code == 200 for r in results)
    items = results[0].json()["lines"]
    assert items["product:a"]["owed"] == "15.65" and items["product:a"]["mismatch"]
    assert sum(
        Decimal(t["amount"])
        for l in items.values()
        for t in l["taxes"]
        if t["type"] == "excise"
    ) == Decimal("11.05")
    assert {t["rule_id"] for t in items["product:d"]["taxes"]} == {
        "co-base-2001",
        "denver-regular-2025",
        "denver-rtd-2025",
        "denver-cultural-2025",
    }
    assert all(t["type"] == "sales" for t in items["product:d"]["taxes"])
    assert (await send(SALE + b" ")).status_code == 200
    assert (await send(SALE.replace(b'"180.00"', b'"181.00"'))).status_code == 409
    refund = (HERE / "refund.json").read_bytes()
    refunded = await send(refund)
    assert refunded.json()["lines"]["product:a"]["owed"] == "-15.65"
    assert (await send(refund.replace(b"event-2", b"another"))).status_code == 409
    cancelled = await send((HERE / "cancel.json").read_bytes())
    assert Decimal(cancelled.json()["lines"]["product:a"]["owed"]) == 0
    assert Decimal(cancelled.json()["lines"]["product:b"]["owed"]) == Decimal("-7.83")
    async with rig.pool.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM tank.tax_order_reports WHERE tenant_id=$1",
                rig.tenant,
            )
            == 3
        )
        await conn.execute(
            "DELETE FROM tank.tenant_squad WHERE tenant_id=$1", rig.tenant
        )
    assert (await send(SALE)).status_code == 403


@pytest.mark.asyncio
async def test_key_nonce_and_ledger_rls(rig):
    await change(rig, "enable")
    key = rig.keys[-1]
    assert (
        await rig.client.post(PATH, content=SALE, headers=sign(key, SALE))
    ).status_code == 200
    async with rig.pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "CREATE ROLE tax_scoped_test; GRANT USAGE ON SCHEMA tank TO tax_scoped_test;"
            " GRANT SELECT ON ALL TABLES IN SCHEMA tank TO tax_scoped_test; SET LOCAL ROLE tax_scoped_test"
        )
        for tenant, expected in [(rig.tenant, 1), (uuid4(), 0)]:
            await conn.execute(
                "SELECT set_config('app.tenant_id',$1,true)", str(tenant)
            )
            for table in ("tax_store_keys", "tax_report_nonces", "tax_order_reports"):
                assert (
                    await conn.fetchval("SELECT count(*) FROM tank." + table)
                    == expected
                )
        await conn.execute(
            "RESET ROLE; DROP OWNED BY tax_scoped_test; DROP ROLE tax_scoped_test"
        )


@pytest.mark.asyncio
async def test_draft_versions_and_pack_confirmation(rig):
    await change(rig, "enable")
    await rig.client.post(PATH, content=SALE, headers=sign(rig.keys[-1], SALE))
    path = "/v1/access/tax/returns/CO-FAET/2026-11-01"
    period = json.loads((HERE / "period.json").read_bytes())
    assert (
        await rig.client.put("/v1/access/tax/periods/CO-FAET", json=period)
    ).status_code == 200
    draft = (await rig.client.post(path, json={})).json()
    assert draft["version"] == 1 and draft["amount"] is None and draft["missing_inputs"]
    ready = (
        await rig.client.post(
            path, json=json.loads((HERE / "supplements.json").read_bytes())
        )
    ).json()
    assert (
        ready["version"] == 2
        and ready["amount"] == "9.75"
        and ready["due_date"] == period["due"]
    )
    assert [line["line"] for line in ready["lines"]] == [str(n) for n in range(1, 11)]
    assert (await rig.client.get(path + "/1")).json() == draft
    assert (await rig.client.get(path + "/2")).json() == ready
    confirm = {"version": 2, "amount": "9.75", "due": period["due"], "confirm": False}
    assert (await rig.client.post(path + "/confirm", json=confirm)).status_code == 403
    assert (
        await rig.client.post(
            path + "/confirm", json={**confirm, "confirm": True, "amount": "9.74"}
        )
    ).status_code == 409
    assert (
        await rig.client.post(path + "/confirm", json={**confirm, "confirm": True})
    ).json()["status"] == "ready_to_file"
    rig.app.dependency_overrides[identity] = lambda: Actor(
        uuid4(), "other", False, tenant_admin=True
    )
    assert (await rig.client.get(path + "/2")).status_code == 404


@pytest.mark.asyncio
async def test_generic_rules_and_manufacturer_scope(rig):
    import asyncpg
    from tax_ledger import sale
    from tax_order_report import parse_report

    report = parse_report((HERE / "other_city.json").read_bytes())
    line = report.lines[0]
    async with rig.pool.acquire() as conn:
        await conn.execute((HERE / "experimental_rules.sql").read_text())
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE tank.tax_rules SET source_url='' WHERE id='fixture-local'"
            )

        def with_class(code, day):
            return report.model_copy(
                update={
                    "lines": [line.model_copy(update={"regulated_class": code})],
                    "paid_at": datetime.fromisoformat(day).replace(tzinfo=UTC),
                }
            )

        for day, expected in [
            ("2026-10-31", "2.90"),
            ("2026-11-01", "4.40"),
            ("2026-11-30", "4.40"),
            ("2026-12-01", "2.90"),
        ]:
            result = await sale(conn, rig.tenant, with_class("beer", day), "store")
            assert result["lines"]["product:a"]["owed"] == expected
        item = with_class("handgun", "2026-11-01")
        retail = await sale(conn, rig.tenant, item, "store")
        assert retail["lines"]["product:a"]["owed"] == "9.40"
        for role in ("manufacturer", "importer"):
            await conn.execute(
                """INSERT INTO tank.tax_registrations VALUES($1,'TTB-5300.26',$2)
                ON CONFLICT(tenant_id,form_code) DO UPDATE SET roles=excluded.roles""",
                rig.tenant,
                [role],
            )
            made = await sale(conn, rig.tenant, item, "store")
            assert made["lines"]["product:a"]["owed"] == "19.40"


def test_engine_has_no_catalogue_industry_names():
    root = Path(__file__).resolve().parents[1] / "tank"
    source = "\n".join(
        (root / name).read_text().lower()
        for name in (
            "tax_routes.py",
            "tax_order_report.py",
            "tax_ledger.py",
            "tax_returns.py",
        )
    )
    codes = {
        entry["regulated_class"]
        for entry in json.loads(SALE)["lines"]
        if entry["regulated_class"]
    }
    assert not any(code in source for code in codes)


@pytest.mark.asyncio
async def test_provider_receipt_and_outage(rig, monkeypatch, caplog):
    import copy

    from mcp_client import Refused

    config = json.loads((HERE / "provider.json").read_bytes())
    path = "/v1/access/tax/returns/CO-FAET/2026-11-01"
    report_path = path + "/1/avalara-receipt"
    assert (
        await rig.client.post(report_path, json=config["lookup"])
    ).status_code == 409
    await change(rig, "enable")
    await rig.client.post(PATH, content=SALE, headers=sign(rig.keys[-1], SALE))
    period = json.loads((HERE / "period.json").read_bytes())
    period["provider"] = {
        k: v for k, v in config["lookup"].items() if k != "filing_return_id"
    }
    del period["due"]
    registered = await rig.client.put("/v1/access/tax/periods/CO-FAET", json=period)
    assert registered.json()["due"] == "2026-12-21"
    ready = (
        await rig.client.post(
            path, json=json.loads((HERE / "supplements.json").read_bytes())
        )
    ).json()
    assert ready["amount"] == "9.75"
    confirmation = {
        "confirm": True,
        "version": 1,
        "amount": ready["amount"],
        "due": ready["due_date"],
    }
    assert (
        await rig.client.post(path + "/confirm", json=confirmation)
    ).status_code == 200
    ident = str(uuid4())
    hidden = base64.urlsafe_b64encode(os.urandom(32)).decode()
    meta = {
        "name": config["lookup"]["connection_name"],
        "server_url": tax_provider.SERVER,
        "auth_type": "token",
    }
    sealed = vault.seal(
        {"token": hidden}, f"plugins:v1:{rig.tenant}:rig.vault:connection:{ident}"
    )
    async with rig.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO tank.vault_items(tenant_id,vault,kind,name,metadata,sealed)
             VALUES($1,'rig.vault','connections',$2,$3,$4)""",
            rig.tenant,
            ident,
            json.dumps(meta),
            sealed,
        )
    rig.app.dependency_overrides[identity] = lambda: Actor(
        rig.tenant, "fixture", False, frozenset({"rig"}), tenant_admin=True
    )
    monkeypatch.setattr(tax_provider.mcp_connections, "db", lambda: rig.pool)
    outcome = ["outage"]
    calls = []

    async def approved(url):
        assert url == tax_provider.SERVER
        return {"allowed_tools": {tax_provider.READ_TOOL: "read"}}

    class Fake:
        def __init__(self, url, gate, token):
            assert url == tax_provider.SERVER + "?tools=us-returns" and token == hidden
            self.gate = gate

        async def initialize(self):
            await self.gate()

        async def call(self, tool, args):
            assert (
                tool == tax_provider.READ_TOOL
                and args["filing_return_id"] == config["lookup"]["filing_return_id"]
            )
            calls.append(tool)
            if outcome[0] == "outage":
                raise Refused(hidden)
            result = copy.deepcopy(config["reply"])
            if outcome[0] == "refused":
                result["data"]["filings"]["value"][0]["filingRegions"][0]["returns"][0][
                    "status"
                ] = "DONOTFILE"
            return {"structuredContent": result}

    monkeypatch.setattr(tax_provider.mcp_connections, "approved", approved)
    monkeypatch.setattr(tax_provider.mcp_connections, "Client", Fake)
    for state, status in [
        ("outage", 503),
        ("refused", 409),
        ("filed", 200),
        ("filed", 200),
    ]:
        outcome[0] = state
        response = await rig.client.post(report_path, json=config["lookup"])
        assert response.status_code == status
        assert hidden not in response.text and hidden not in caplog.text
    assert len(calls) == 3 and response.json()["provider_id"] == "123"
    assert response.json()["filed_at"].startswith("2026-12-18")


@pytest.mark.asyncio
async def test_delivery_failure_can_retry_without_exposing_the_pending_key(
    rig, monkeypatch
):
    runtime = sys.modules["main"]
    receive = runtime._rig_call

    async def lost_ack(*args, **kwargs):
        await receive(*args, **kwargs)
        return httpx.Response(503)

    monkeypatch.setattr(runtime, "_rig_call", lost_ack)
    response = await change(rig, "enable")
    key = rig.keys[-1]
    assert response.status_code == 503 and key["key"] not in response.text
    assert (
        await rig.client.post(PATH, content=SALE, headers=sign(key, SALE))
    ).status_code == 401
    monkeypatch.setattr(runtime, "_rig_call", receive)
    assert (await change(rig, "enable")).json()["key_id"] == key["key_id"]
    assert rig.keys[-1]["key"] == key["key"]


@pytest.mark.asyncio
async def test_public_reference_and_all_tenant_policies(rig):
    async with rig.pool.acquire() as conn:
        relations = await conn.fetch("""SELECT c.relname,c.relrowsecurity,c.relforcerowsecurity,
            EXISTS(SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid AND p.polname='tenant_boundary'
                   AND NOT p.polpermissive) AS boundary
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='tank' AND c.relkind='r' AND left(c.relname,4)='tax_'""")
        assert len(relations) >= 10
        for row in relations:
            assert row["relrowsecurity"]
            if row["relname"] not in {"tax_rules", "tax_classes", "tax_nexus_thresholds"}:
                assert row["relforcerowsecurity"] and row["boundary"]


@pytest.mark.asyncio
async def test_form_exemptions_and_federal_columns(rig):
    await change(rig, "enable")
    key = rig.keys[-1]
    setup = json.loads((HERE / "period.json").read_bytes())
    setup.update(
        start="2026-10-01", end="2026-12-31", due="2027-02-01", remind_on="2027-01-20"
    )
    for form, roles in [("CA-CFET", ["retailer"]), ("TTB-5300.26", ["manufacturer"])]:
        response = await rig.client.put(
            "/v1/access/tax/periods/" + form, json={**setup, "roles": roles}
        )
        assert response.status_code == 200
    raw = (HERE / "california.json").read_bytes()
    assert (
        await rig.client.post(PATH, content=raw, headers=sign(key, raw))
    ).status_code == 200
    for form, amount in [("CA-CFET", "0.00"), ("TTB-5300.26", "12.20")]:
        route = "/v1/access/tax/returns/" + form + "/2026-10-01"
        result = await rig.client.post(
            route,
            json={
                "supplements": {name: "0" for name in tax_returns.FORMS[form]["inputs"]}
            },
        )
        assert result.status_code == 200
        result = result.json()
        assert Decimal(result["amount"]) == Decimal(amount)
        if form == "TTB-5300.26":
            assert [row["line"] for row in result["lines"]][:3] == ["8a", "8b", "8c"]
        else:
            assert (
                next(
                    row
                    for row in result["lines"]
                    if row["field"] == "small_seller_exemption"
                )["value"]
                == "170.00"
            )


@pytest.mark.asyncio
async def test_denver_monthly_pack_includes_city_use_tax(rig):
    await change(rig, "enable")
    assert (
        await rig.client.post(PATH, content=SALE, headers=sign(rig.keys[-1], SALE))
    ).status_code == 200
    form = "CO-DENVER-SALES"
    setup = json.loads((HERE / "period.json").read_bytes())
    assert (
        await rig.client.put("/v1/access/tax/periods/" + form, json=setup)
    ).status_code == 200
    data = json.loads((HERE / "denver_inputs.json").read_bytes())
    route = "/v1/access/tax/returns/" + form + "/" + setup["start"]
    draft = (await rig.client.post(route, json={"supplements": data})).json()
    lines = {row["line"]: Decimal(row["value"]) for row in draft["lines"]}
    assert draft["lines"][0]["line"] == "A1" and draft["lines"][-1]["line"] == "B6"
    assert lines["A1"] == 180 and lines["A5e tax"] == 9
    assert lines["A8"] == lines["B6"] == 5 and draft["amount"] == "14"
    confirmation = {
        "version": draft["version"],
        "confirm": True,
        "due": setup["due"],
        "amount": "14",
    }
    assert (await rig.client.post(route + "/confirm", json=confirmation)).json()[
        "status"
    ] == "ready_to_file"


@pytest.mark.asyncio
async def test_tax_routes_require_enforced_rls_and_a_nonbypass_role(rig, monkeypatch):
    async with rig.pool.acquire() as conn:
        await conn.execute(
            "ALTER TABLE tank.tax_report_nonces DISABLE ROW LEVEL SECURITY"
        )
    response = await change(rig, "enable")
    assert (response.status_code, response.json()["detail"]) == (503, "not configured")
    assert not rig.keys
    async with rig.pool.acquire() as conn:
        await conn.execute(
            "ALTER TABLE tank.tax_report_nonces ENABLE ROW LEVEL SECURITY"
        )
    monkeypatch.setattr(access, "db", lambda: rig.pool)
    response = await change(rig, "enable")
    assert (response.status_code, response.json()["detail"]) == (503, "not configured")
    assert not rig.keys
