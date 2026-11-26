import asyncio
import json
from pathlib import Path

from fastapi import FastAPI
import httpx
import pytest

import client_signon
import command
import signon_registration as registration
from fixtures.client_signon.native import Directory
from trigger_signin_fakes import native_provider
from trigger_signin_guard import TriggerSigninMiddleware

pytest_plugins = ("test_command",)


@pytest.mark.asyncio
async def test_private_signup_to_active_and_team_invitations(command_pool, runtime, monkeypatch):
    fixture = json.loads(Path("tests/fixtures/client_signon/registration.json").read_text())
    terms = json.loads(Path("tests/fixtures/client_signon/terms.json").read_text())["version"]
    for name, value in fixture["policy"].items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CLIENT_SIGNON_TERMS_VERSION", terms)
    for module in (registration, client_signon, command):
        monkeypatch.setattr(module, "db", lambda: command_pool)
    provider = native_provider(monkeypatch, {})
    await command_pool.execute("""INSERT INTO tank.trigger_signin_config VALUES('us-east',$1,$2,$2,$3)""",
                               provider.issuer, provider.claims["aud"], registration.config("us-east")["project_id"])
    directory = Directory()
    monkeypatch.setattr(registration, "native_client", lambda: httpx.AsyncClient(
        base_url=provider.issuer, transport=httpx.MockTransport(directory)))
    app = FastAPI()
    app.include_router(registration.router)
    app.include_router(client_signon.router)
    app.add_middleware(TriggerSigninMiddleware)
    address, second, third, external = fixture["addresses"]
    path = "/v1/workspace/registration"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                                 headers={"x-tank-key": runtime.TANK_API_KEY}) as client:
        async def register(contact, ip):
            return await client.post(path, headers={"x-signon-address": ip}, json=contact)
        assert (await client.post(path, json=fixture["admin"])).status_code == 503
        assert (await register(fixture["admin"], address)).status_code == 202
        assert (await register(fixture["admin"], second)).status_code == 202
        assert (await register(fixture["admin"], external)).status_code == 429
        assert len(directory.sent) == 1
        org, subject = directory.sent[0]
        tenant = await command_pool.fetchval("SELECT tenant_id FROM tank.trigger_signin_organisations WHERE org_id=$1", org)
        assert (await register(fixture["member"], second)).status_code == 202
        assert (await register(fixture["member"], third)).status_code == 429
        assert await command_pool.fetchval("SELECT count(*) FROM tank.signon_events WHERE tenant_id=$1 AND decision='rate_limited'", registration.PLATFORM) == 2
        assert len(directory.sent) == 2
        assert (await command_pool.fetchval("SELECT count(*) FROM tank.tenant_squad")) == 0

        assert registration.config("us-east")["organisations"][org] == str(tenant)
        provider.claims["email_verified"] = True
        headers = provider.workspace_headers(subject, tenant)
        products = await client.post("/v1/workspace/signon/products", json={
            "products": ["zinzan", "rig"], "terms_version": terms, "accepted": True}, headers=headers)
        assert products.json() == {"active": ["rig", "zinzan"]}
        team = "/v1/workspace/signon/team"
        body = {**fixture["member"], "role": "member"}
        accepted = await asyncio.gather(*(client.post(team, json=body, headers=headers) for _ in range(2)))
        assert [r.status_code for r in accepted] == [202, 202]
        assert len(directory.sent) == 3
        _, member_id = directory.sent[-1]
        assert directory.roles[org, member_id]["roleKeys"] == ["member"]
        member_headers = provider.workspace_headers(member_id, tenant, role="member")
        assert (await client.post(team, json=body, headers=member_headers)).status_code == 403
    assert all(fixture["admin"]["email"] not in url and fixture["member"]["email"] not in url for url in directory.paths)


@pytest.mark.asyncio
async def test_distinct_emails_share_an_address_and_a_network(command_pool):
    import ipaddress
    fixture = json.loads(Path("tests/fixtures/client_signon/registration.json").read_text())
    key = fixture["policy"]["CLIENT_SIGNON_RATE_KEY"].encode()

    async def try_signup(address, email, limits):
        person = registration.Contact(**{**fixture["admin"], "email": email})
        return await registration.reserve(command_pool, key, person, ipaddress.ip_address(address), limits)

    one, two, three = fixture["other_contacts"]
    same_address = (2, 3, 300)
    assert await try_signup(fixture["addresses"][0], one, same_address)
    assert await try_signup(fixture["mapped_address"], two, same_address)
    assert await try_signup(fixture["addresses"][0], three, same_address) is None
    assert await try_signup(fixture["addresses"][1], three, same_address)
    v6a, v6b, outside = fixture["ipv6_addresses"]
    one_per_network = (4, 1, 300)
    assert await try_signup(v6a, one, one_per_network)
    assert await try_signup(v6b, two, one_per_network) is None
    assert await try_signup(outside, two, one_per_network)
    await command_pool.execute("UPDATE tank.signon_attempts SET attempted_at=attempted_at-interval '301 seconds'")
    assert await try_signup(v6b, three, one_per_network)
