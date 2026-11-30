"""Central user memory: one tenant can never read, change or delete another tenant's rows.

Real Hermes HTTP + PostgreSQL + local Qdrant. The same user id exists in two tenants, and the
agent declares a tenant-wide kind, so neither a shared user id nor a shared kind can carry a row
across the tenant wall. This is the cross-tenant half of the central user memory that Opli
(t51-central-user-memory.patch), Workspace (hermes-central-user-memory.patch) and Zenas
(gates-7-8-central-user-memory.patch) each proposed; tests/test_hermes_user_scope.py holds the
same-tenant, cross-user half.
"""
import httpx
import pytest

from hermes_lifecycle import personal_headers
from test_agent_memory_records import Encoder, memory as memory_fixture

from hermes.service import create_app
from hermes.store import InMemoryStore

memory = memory_fixture
KEY = "placeholder-agent-key"
USER = "placeholder-user-a"
SHARED = "placeholder.shared"


@pytest.mark.asyncio
async def test_one_tenant_never_reads_or_changes_another_tenants_memory(memory, monkeypatch):
    from hermes.user_scope import TENANT_WIDE_KINDS
    m = memory
    monkeypatch.setenv("TANK_KEY_" + m.agent.upper(), KEY)
    monkeypatch.setitem(TENANT_WIDE_KINDS, m.agent, frozenset({SHARED}))
    app = create_app(InMemoryStore(), Encoder(), records=m.records)
    home, other = m.tenant, m.other
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://placeholder") as client:
        async def write(tenant, *, personal):
            body = {"tenant_id": tenant, "text": "placeholder claim", "source": "https://placeholder.example/evidence",
                    "kind": "placeholder.personal" if personal else SHARED,
                    "meta": {"user_id": USER} if personal else {}}
            if personal:
                body["user_id"] = USER
                headers, raw = personal_headers(KEY, "POST", "/memories", tenant=tenant, user=USER, body=body)
                response = await client.post("/memories", headers=headers, content=raw)
            else:
                response = await client.post("/memories", headers={"X-Tank-Key": KEY}, json=body)
            assert response.status_code == 201, response.text
            return response.json()["id"]

        home_rows = {await write(home, personal=True), await write(home, personal=False)}
        other_rows = {await write(other, personal=True), await write(other, personal=False)}

        async def listing(tenant, *, signed):
            params = {"tenant_id": tenant, **({"user_id": USER} if signed else {})}
            headers = (personal_headers(KEY, "GET", "/records", tenant=tenant, user=USER, params=params)[0]
                       if signed else {"X-Tank-Key": KEY})
            response = await client.get("/records", params=params, headers=headers)
            assert response.status_code == 200
            return {row["id"] for row in response.json()["memories"]}

        async def recall(tenant):
            body = {"tenant_id": tenant, "query": "placeholder query", "user_id": USER}
            headers, raw = personal_headers(KEY, "POST", "/recall", tenant=tenant, user=USER, body=body)
            response = await client.post("/recall", headers=headers, content=raw)
            assert response.status_code == 200
            return {row["id"] for row in response.json()["memories"]}

        for tenant, own, foreign in ((home, home_rows, other_rows), (other, other_rows, home_rows)):
            # Signed in as the same user id, each tenant sees exactly its own rows: list and recall.
            assert await listing(tenant, signed=True) == own
            assert await recall(tenant) == own
            # Unsigned (tenant-wide only) reads never reach across either.
            assert not await listing(tenant, signed=False) & foreign
            params = {"tenant_id": tenant, "user_id": USER}
            for row in foreign:
                path = "/records/" + row
                headers, _ = personal_headers(KEY, "GET", path, tenant=tenant, user=USER, params=params)
                assert (await client.get(path, params=params, headers=headers)).status_code == 404
                path = "/memories/" + row
                headers, _ = personal_headers(KEY, "DELETE", path, tenant=tenant, user=USER, params=params)
                assert (await client.delete(path, params=params, headers=headers)).status_code == 404
                bare = {"tenant_id": tenant}
                assert (await client.delete(path, params=bare, headers={"X-Tank-Key": KEY})).status_code == 404

        # A signature for one tenant is refused for the other, whatever the body says.
        body = {"tenant_id": other, "query": "placeholder query", "user_id": USER}
        headers, raw = personal_headers(KEY, "POST", "/recall", tenant=home, user=USER, body=body)
        assert (await client.post("/recall", headers=headers, content=raw)).status_code in (401, 403)

        # Forgetting the whole other tenant, signed and unsigned, leaves the home tenant intact.
        params = {"user_id": USER}
        headers, _ = personal_headers(KEY, "DELETE", "/tenants/" + other, tenant=other, user=USER, params=params)
        assert (await client.delete("/tenants/" + other, params=params, headers=headers)).status_code == 200
        assert (await client.delete("/tenants/" + other, headers={"X-Tank-Key": KEY})).status_code == 200
    for row in home_rows:
        assert await m.records.get(m.agent, home, row) is not None
    for row in other_rows:
        assert await m.records.get(m.agent, other, row) is None
