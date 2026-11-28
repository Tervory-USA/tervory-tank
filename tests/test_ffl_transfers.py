"""FFL transfer requests: approved email (Figma frame F), signed links, licence-check states, RLS.

Uses the offline journey from test_ffl_dealers (real ATF fixture rows, in-process Base engine,
fixture Census answers, disposable Postgres). Mail is captured; nothing is sent.
"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest

import ffl_transfer_wording
import ffl_transfers
from test_command import command_pool as command_pool
import ffl_dealers
from test_ffl_dealers import KEY, OTHER, ROOM, TENANT, Mailer, journey as journey, workspace

ROOT = Path(__file__).resolve().parents[1]
ADMIN = {**workspace(), "x-tervory-role": "org:admin"}
SHIPPER = {"client_name": "Placeholder Client", "licence_number": "5-43-095-07-8D-02642",
           "contact_email": "help@placeholder.test", "contact_phone": "555 010 0000"}
FRAME_F = """Transfer request

Placeholder Client wants to ship a firearm to your licence for transfer to a buyer.

Order
Order placeholder-order-1
Placeholder rifle · Qty 1
Placeholder case · Qty 2

Buyer
Placeholder Buyer
buyer@placeholder.test · 555 010 0001

Shipping from
Placeholder Client
FFL 5-43-095-07-8D-02642
551 FOREST AVE, KANSAS CITY, MO 64106

Accept
{accept}

Decline
{decline}

Questions? Contact Placeholder Client at help@placeholder.test or 555 010 0000."""


def order(**changes):
    return {"order_reference": "placeholder-order-1", "licence_key": "5-48-05600", "reply_hours": 48,
            "items": [{"name": "Placeholder rifle", "quantity": 1}, {"name": "Placeholder case", "quantity": 2}],
            "buyer": {"name": "Placeholder Buyer", "email": "buyer@placeholder.test", "phone": "555 010 0001", "state": "KS"},
            **changes}


def mail_env(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "placeholder-smtp")
    monkeypatch.setenv("FFL_TRANSFER_SENDERS", json.dumps({str(TENANT): "orders@placeholder.test"}))
    monkeypatch.setenv("FFL_TRANSFER_REPLY_TO", json.dumps({str(TENANT): "help@placeholder.test"}))
    monkeypatch.setenv("FFL_TRANSFER_LINK_KEY", KEY)
    monkeypatch.setenv("FFL_TRANSFER_DECISION_URL", "https://placeholder.test/ffl/decision")


def links(letter):
    accept, decline = re.findall(r"^(https://placeholder\.test/ffl/decision\?token=\S+)$", letter["text"], re.M)
    return accept.split("token=")[1], decline.split("token=")[1]


async def ready(journey, monkeypatch):
    mail_env(monkeypatch)
    saved = await journey.client.put("/v1/access/ffl/shipper", headers=ADMIN, json=SHIPPER)
    assert saved.status_code == 200, saved.text


def test_wording_is_the_approved_frame():
    assert ffl_transfer_wording.missing() == []
    assert ffl_transfer_wording.LICENCE_CHECK == {"matched": "Matched our records",
                                                  "ezcheck_confirmed": "Confirmed in FFL eZ Check",
                                                  "not_on_record": "Not on our records"}
    assert ffl_transfer_wording.EZCHECK_ACTION == "I checked it in FFL eZ Check"
    assert "770:1210" in ffl_transfer_wording.__doc__ and "770:1239" in ffl_transfer_wording.__doc__


@pytest.mark.asyncio
async def test_shipper_is_set_by_a_client_admin_from_our_records(journey):
    assert (await journey.client.put("/v1/access/ffl/shipper", headers=workspace(), json=SHIPPER)).json()["detail"] == "tenant_admin_only"
    ammo = await journey.client.put("/v1/access/ffl/shipper", headers=ADMIN, json={**SHIPPER, "licence_number": "5-48-125-06-7G-05487"})
    assert ammo.status_code == 409 and ammo.json()["detail"] == "licence_not_eligible"
    saved = (await journey.client.put("/v1/access/ffl/shipper", headers=ADMIN, json=SHIPPER)).json()["shipper"]
    assert saved["licence_number"] == "5-43-095-07-8D-02642" and saved["premises"]["street"] == "551 FOREST AVE"
    assert (await journey.client.get("/v1/access/ffl/shipper", headers=workspace(OTHER))).json() == {"shipper": None}


@pytest.mark.asyncio
async def test_send_refuses_while_anything_is_missing_and_writes_nothing(journey, monkeypatch):
    approved = ffl_transfer_wording.WORDING
    monkeypatch.setattr(ffl_transfer_wording, "WORDING", dict(approved, intro=None))
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())).json() == {
        "status": "wording_not_approved", "missing": ["intro"]}
    monkeypatch.setattr(ffl_transfer_wording, "WORDING", approved)
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())).json() == {"status": "shipper_not_set"}
    await journey.client.put("/v1/access/ffl/shipper", headers=ADMIN, json=SHIPPER)
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())).json() == {
        "status": "mail_not_configured", "missing": ["FFL_TRANSFER_DECISION_URL", "FFL_TRANSFER_LINK_KEY", "FFL_TRANSFER_SENDERS", "SMTP_HOST"]}
    async with journey.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM tank.ffl_transfer_requests") == 0
    assert Mailer.sent == []


@pytest.mark.asyncio
async def test_email_matches_frame_f_and_the_lifecycle_holds(journey, monkeypatch):
    await ready(journey, monkeypatch)
    created = await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())
    assert created.status_code == 200, created.text
    item = created.json()["transfer"]
    assert item["status"] == "requested" and item["channel"] == "email" and item["mail_state"] == "sent"
    assert item["licence_check"] == "matched" and item["licence_check_label"] == "Matched our records"
    assert item["check_state_law"] is False
    assert item["ezcheck"] == {"url": "https://fflezcheck.atf.gov", "first_three": "5-48", "last_five": "05600",
                               "licence_number": "5-48-209-01-7E-05600", "expires_on": "2027-05-31", "checked_at": None}
    letter = Mailer.sent[-1]
    accept, decline = links(letter)
    assert letter["subject"] == "Transfer request"
    assert letter["text"] == FRAME_F.format(accept="https://placeholder.test/ffl/decision?token=" + accept,
                                            decline="https://placeholder.test/ffl/decision?token=" + decline)
    assert letter["to"] == "placeholder@dealer.test" and letter["from"] == "orders@placeholder.test"
    assert letter["reply_to"] == "help@placeholder.test"
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order())).json()["detail"] == "order_has_open_request"
    # Other tenants cannot read or act on it.
    assert (await journey.client.get(f"/v1/access/ffl/transfers/{item['id']}", headers=workspace(OTHER))).status_code == 404
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/resend", headers=workspace(OTHER))).status_code == 404
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/ezcheck", headers=workspace(OTHER))).status_code == 404
    assert (await journey.client.get("/v1/access/ffl/transfers", headers=workspace(OTHER))).json() == {"transfers": []}
    # Resend: new links, the old ones stop working, then the limit holds.
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/resend", headers=workspace())).json()["transfer"]["send_count"] == 2
    assert (await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": accept})).json()["detail"] == "link_expired"
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/resend", headers=workspace())).status_code == 200
    limit = await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/resend", headers=workspace())
    assert limit.status_code == 429 and limit.json()["detail"] == "resend_limit"
    # Tampered, then accepted once, then reused.
    accept, decline = links(Mailer.sent[-1])
    tampered = accept[:-1] + ("A" if accept[-1] != "A" else "B")
    assert (await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": tampered})).status_code == 403
    accepted = await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": accept},
                                         headers={"user-agent": "placeholder-mail-client", "x-forwarded-for": "8.8.8.8"})
    assert accepted.json() == {"status": "accepted"}
    reused = await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": decline})
    assert reused.status_code == 409 and reused.json()["detail"] == "link_used"
    async with journey.pool.acquire() as conn:
        event = await conn.fetchrow("SELECT * FROM tank.ffl_transfer_events WHERE kind='accepted'")
        kinds = sorted(r["kind"] for r in await conn.fetch("SELECT kind FROM tank.ffl_transfer_events"))
    assert event["user_agent"] == "placeholder-mail-client" and event["ip_class"] == "8.8.8.0/24" and event["at"] is not None
    assert kinds == ["accepted", "resent", "resent", "sent"]
    # "I checked it in FFL eZ Check" -> "Confirmed in FFL eZ Check". Tank never contacts eZ Check.
    checked = (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/ezcheck", headers=workspace())).json()["transfer"]
    assert checked["licence_check"] == "ezcheck_confirmed" and checked["licence_check_label"] == "Confirmed in FFL eZ Check"
    assert checked["ezcheck"]["checked_at"] is not None
    assert "fflezcheck.atf.gov" not in journey.corridor.calls


@pytest.mark.asyncio
async def test_decline_expired_link_no_reply_and_call_channel(journey, monkeypatch):
    await ready(journey, monkeypatch)
    created = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="placeholder-order-2"))).json()
    declined = await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": links(Mailer.sent[-1])[1]})
    assert declined.json() == {"status": "declined"}
    stale = ffl_transfers.sign(KEY, {"t": str(TENANT), "r": created["transfer"]["id"], "n": "x", "a": "accept", "e": 1})
    assert (await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": stale})).json()["detail"] == "link_expired"
    again = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="placeholder-order-3"))).json()
    letter = Mailer.sent[-1]
    async with journey.pool.acquire() as conn:
        await conn.execute("UPDATE tank.ffl_transfer_requests SET reply_by=now()-interval '1 minute' WHERE id=$1", uuid.UUID(again["transfer"]["id"]))
        await conn.execute("UPDATE tank.ffl_transfer_links SET expires_at=now()+interval '1 day' WHERE request_id=$1", uuid.UUID(again["transfer"]["id"]))
    listed = (await journey.client.get("/v1/access/ffl/transfers", headers=workspace(), params={"order_reference": "placeholder-order-3"})).json()
    assert listed["transfers"][0]["status"] == "no_reply"
    late = await journey.client.post("/v1/access/ffl/transfers/decision", json={"token": links(letter)[0]})
    assert late.status_code == 409 and late.json()["detail"] == "link_expired"
    # No dealer email on file: the request is a phone call and the status tracks it.
    call = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(),
                                      json=order(order_reference="placeholder-order-4", licence_key="5-48-06199"))).json()["transfer"]
    assert call["channel"] == "call" and call["dealer"]["phone"] == "9132878922" and call["sends_left"] == 0
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{call['id']}/resend", headers=workspace())).status_code == 409
    logged = (await journey.client.post(f"/v1/access/ffl/transfers/{call['id']}/call", headers=workspace(), json={"outcome": "accepted"})).json()
    assert logged["status"] == "accepted"
    # Out-of-state, expired and ammunition-only dealers cannot be chosen.
    for key, reason in (("5-43-10932", "dealer_out_of_state"), ("5-43-17943", "dealer_not_eligible"), ("5-48-05487", "dealer_not_eligible")):
        refused = await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="placeholder-order-5", licence_key=key))
        assert refused.json()["detail"] == reason


@pytest.mark.asyncio
async def test_any_other_dealer_is_not_on_our_records_until_checked(journey, monkeypatch):
    await ready(journey, monkeypatch)
    other = {"name": "Placeholder Other Dealer", "licence_number": "5-48-091-01-7C-99001", "state": "KS",
             "street": "1 Placeholder Rd", "city": "Olathe", "zip": "66061", "phone": "555 010 0002"}
    made = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(),
                                      json=order(order_reference="placeholder-order-7", licence_key=None, dealer=other))).json()["transfer"]
    assert made["licence_check"] == "not_on_record" and made["licence_check_label"] == "Not on our records"
    assert made["dealer"]["licence_key"] is None and made["channel"] == "call" and made["ezcheck"]["last_five"] == "99001"
    # A number that is in our list is treated as our record, whatever name was typed.
    listed = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(
        order_reference="placeholder-order-8", licence_key=None, dealer={**other, "licence_number": "5-48-209-01-7E-05600"}))).json()["transfer"]
    assert listed["licence_check"] == "matched" and listed["dealer"]["name"] == "BASS PRO OUTDOOR WORLD 408"
    for number, reason in (("5-48-091-06-7C-99001", "dealer_not_eligible"), ("not-a-licence-number", "licence_number_invalid")):
        refused = await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(
            order_reference="placeholder-order-9", licence_key=None, dealer={**other, "licence_number": number}))
        assert refused.json()["detail"] == reason
    both = await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="x", dealer=other))
    assert both.status_code == 422


@pytest.mark.asyncio
async def test_uncertain_smtp_is_not_resent_silently(journey, monkeypatch):
    await ready(journey, monkeypatch)
    Mailer.fail = TimeoutError
    created = (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(), json=order(order_reference="placeholder-order-6"))).json()
    assert created["transfer"]["mail_state"] == "uncertain" and Mailer.sent == []


@pytest.mark.asyncio
async def test_show_console_room_creates_and_reads_by_order_reference_in_its_tenant_only(journey, monkeypatch):
    await ready(journey, monkeypatch)
    room_order = order(tenant_id=str(TENANT), order_reference="placeholder-show-1")
    # Without a named tenant, or with any other key, the room key is not a caller here.
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=ROOM, json=order())).status_code == 401
    assert (await journey.client.post("/v1/access/ffl/transfers", headers={"x-tank-key": "placeholder-wrong"}, json=room_order)).status_code == 401
    stranger = await journey.client.post("/v1/access/ffl/transfers", headers=ROOM, json={**room_order, "tenant_id": str(uuid.uuid4())})
    assert stranger.status_code == 403
    machine_gun = order(tenant_id=str(TENANT), items=[{"name": "Placeholder", "quantity": 1, "item_class": "machine_gun"}])
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=ROOM, json=machine_gun)).status_code == 422
    created = await journey.client.post("/v1/access/ffl/transfers", headers=ROOM, json=room_order)
    assert created.status_code == 200, created.text
    item = created.json()["transfer"]
    assert item["status"] == "requested" and item["mail_state"] == "sent" and Mailer.sent[-1]["to"] == "placeholder@dealer.test"
    async with journey.pool.acquire() as conn:
        assert await conn.fetchval("SELECT created_by FROM tank.ffl_transfer_requests WHERE id=$1", uuid.UUID(item["id"])) == "rig-room"
    # The room reads one order at a time, by order_reference, in its own tenant.
    query = {"tenant_id": str(TENANT), "order_reference": "placeholder-show-1"}
    listed = (await journey.client.get("/v1/access/ffl/transfers", headers=ROOM, params=query)).json()["transfers"]
    assert [(t["id"], t["status"], t["licence_check"], t["reply_by"]) for t in listed] == [
        (item["id"], "requested", "matched", item["reply_by"])]
    assert (await journey.client.get("/v1/access/ffl/transfers", headers=ROOM, params={**query, "tenant_id": str(OTHER)})).json() == {"transfers": []}
    assert (await journey.client.get("/v1/access/ffl/transfers", headers=ROOM, params={"tenant_id": str(TENANT)})).status_code == 422
    assert (await journey.client.get("/v1/access/ffl/transfers", headers=ROOM, params={"order_reference": "placeholder-show-1"})).status_code == 401
    assert (await journey.client.get(f"/v1/access/ffl/transfers/{item['id']}", headers=ROOM, params=query)).status_code == 401
    assert (await journey.client.post(f"/v1/access/ffl/transfers/{item['id']}/ezcheck", headers=ROOM, json={})).status_code == 401
    # The Workspace console sees the room's transfer; another tenant's console does not; a user names only their own tenant.
    assert [t["id"] for t in (await journey.client.get("/v1/access/ffl/transfers", headers=workspace(),
                                                       params={"order_reference": "placeholder-show-1"})).json()["transfers"]] == [item["id"]]
    assert (await journey.client.get("/v1/access/ffl/transfers", headers=workspace(OTHER))).json() == {"transfers": []}
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=workspace(),
                                      json={**room_order, "tenant_id": str(OTHER)})).status_code == 403
    # The other tenant's room call writes only there (no shipper set there, so nothing at all).
    assert (await journey.client.post("/v1/access/ffl/transfers", headers=ROOM,
                                      json={**room_order, "tenant_id": str(OTHER)})).json() == {"status": "shipper_not_set"}
    # Room calls are rate-limited per tenant and route, like the dealer lookups; Workspace calls are not counted.
    async with journey.pool.acquire() as conn:
        for route in ("transfers", "transfers_list"):
            await conn.execute("""INSERT INTO tank.ffl_lookup_limits(tenant_id,route,window_start,hits)
                VALUES($1,$2,date_trunc('minute',now()),$3) ON CONFLICT(tenant_id,route,window_start) DO UPDATE SET hits=$3""",
                TENANT, route, ffl_dealers.LOOKUPS_PER_MINUTE)
    limited = await journey.client.get("/v1/access/ffl/transfers", headers=ROOM, params=query)
    assert limited.status_code == 429 and limited.json()["detail"] == "rate_limited"
    again = await journey.client.post("/v1/access/ffl/transfers", headers=ROOM, json={**room_order, "order_reference": "placeholder-show-2"})
    assert again.status_code == 429
    assert (await journey.client.get("/v1/access/ffl/transfers", headers=ROOM, params={**query, "tenant_id": str(OTHER)})).status_code == 200
    assert (await journey.client.get("/v1/access/ffl/transfers", headers=workspace(), params={"order_reference": "placeholder-show-1"})).status_code == 200
    async with journey.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM tank.ffl_transfer_requests WHERE tenant_id=$1", TENANT) == 1
        assert await conn.fetchval("SELECT count(*) FROM tank.ffl_transfer_requests WHERE tenant_id=$1", OTHER) == 0


def test_schema_region_and_rls_rollout_text():
    schema = (ROOT / "tank/schema.sql").read_text()
    block = schema[schema.index("-- BEGIN base"):schema.index("-- END base")]
    for table in ("ffl_lookup_limits", "ffl_transfer_shippers", "ffl_transfer_requests", "ffl_transfer_links", "ffl_transfer_events"):
        assert f"CREATE TABLE IF NOT EXISTS tank.{table}" in block and f"'{table}'" in block
    assert "FORCE ROW LEVEL SECURITY" in block and "AS RESTRICTIVE" in block
    assert "DROP " not in block and "RENAME" not in block


@pytest.mark.asyncio
async def test_rls_on_every_new_tenant_table(command_pool):
    tables = ("ffl_lookup_limits", "ffl_transfer_shippers", "ffl_transfer_requests", "ffl_transfer_links", "ffl_transfer_events")
    async with command_pool.acquire() as conn:
        await conn.execute("ALTER TABLE tank.ledger ENABLE ROW LEVEL SECURITY")
        schema = (ROOT / "tank/schema.sql").read_text()
        await conn.execute(schema)
        await conn.execute(schema)
        rows = await conn.fetch("SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class WHERE relname = ANY($1::text[])", list(tables))
        assert len(rows) == len(tables) and all(r["relrowsecurity"] and r["relforcerowsecurity"] for r in rows)
        await conn.execute("DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='placeholder_ffl_reader') THEN "
                           "CREATE ROLE placeholder_ffl_reader NOSUPERUSER NOBYPASSRLS; END IF; END $$")
        await conn.execute("GRANT USAGE ON SCHEMA tank TO placeholder_ffl_reader")
        await conn.execute("GRANT SELECT,INSERT ON " + ",".join("tank." + t for t in tables) + " TO placeholder_ffl_reader")
        ids = {}
        for tenant in (TENANT, OTHER):
            ids[tenant] = await conn.fetchval("""INSERT INTO tank.ffl_transfer_requests(tenant_id,order_reference,licence_number,
                licence_on_record,dealer_name,dealer_state,channel,buyer,status,reply_by,created_by) VALUES($1,'placeholder',
                '5-48-209-01-7E-05600',true,'placeholder','KS','call','{}','requested',now(),'placeholder') RETURNING id""", tenant)
            await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind) VALUES($1,$2,'called')", tenant, ids[tenant])
            await conn.execute("INSERT INTO tank.ffl_transfer_links(tenant_id,request_id,nonce,expires_at) VALUES($1,$2,$3,now())",
                               tenant, ids[tenant], str(tenant))
            await conn.execute("INSERT INTO tank.ffl_lookup_limits(tenant_id,route,window_start,hits) VALUES($1,'search',now(),1)", tenant)
            await conn.execute("""INSERT INTO tank.ffl_transfer_shippers(tenant_id,client_name,licence_key,contact_email,contact_phone,updated_by)
                VALUES($1,'placeholder','5-43-02642','a@placeholder.test','5550100000','placeholder')""", tenant)
        async with conn.transaction():
            await conn.execute("SET LOCAL ROLE placeholder_ffl_reader")
            await conn.execute("SELECT set_config('app.tenant_id',$1,true)", str(TENANT))
            for table in tables:
                assert {r["tenant_id"] for r in await conn.fetch(f"SELECT tenant_id FROM tank.{table}")} == {TENANT}, table
            with pytest.raises(__import__("asyncpg").InsufficientPrivilegeError):
                async with conn.transaction():
                    await conn.execute("INSERT INTO tank.ffl_transfer_events(tenant_id,request_id,kind) VALUES($1,$2,'called')", OTHER, ids[OTHER])
