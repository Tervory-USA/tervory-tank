"""Exercise the registered access routes against an ephemeral PostgreSQL schema."""
import json
from pathlib import Path
from uuid import uuid4

import asyncpg
import ffl_dealers
import httpx
import jurisdiction_rules as rules
import pgserver
import pytest
from command import Actor
from fastapi import FastAPI
from routes_registry import ROUTES

HERE = Path(__file__).parent
DATA = json.loads((HERE / "fixtures/jurisdiction_rules.json").read_text())


@pytest.fixture
def local_postgres(tmp_path):
    server = pgserver.get_server(tmp_path / "pg", cleanup_mode="delete")
    try:
        yield server.get_uri()
    finally:
        server.cleanup()


@pytest.mark.asyncio
async def test_jurisdiction_access(local_postgres, monkeypatch):
    pool = await asyncpg.create_pool(local_postgres, min_size=1, max_size=2)
    founder = Actor(uuid4(), "founder", True)
    member = Actor(uuid4(), "member", False, frozenset({"rig"}))

    async def identity(request):
        return founder if request.headers.get("x-test-role") == "founder" else member

    monkeypatch.setattr(rules, "db", lambda: pool)
    monkeypatch.setattr(rules, "identity", identity)
    monkeypatch.setattr(ffl_dealers, "identity", identity)
    assert ("late", "jurisdiction_rules", "router", None, True) in ROUTES
    app = FastAPI()
    app.include_router(rules.router)
    prefix = "/v1/access/jurisdiction-rules"
    citation = {k: DATA[k] for k in ("as_of", "confirmed_by", "confirmed_on", "citation_url")}
    state_rule = {**citation, "state": DATA["state"], "regulated_class": DATA["class"], "rule": "not_allowed"}
    city_rule = {**state_rule, "city": DATA["city"], "rule": "allowed_with_conditions", "conditions": DATA["conditions"]}
    query = {"state": DATA["state"], "city": DATA["city"], "regulated_classes": [DATA["class"], DATA["unlisted"]]}
    headers = {"x-test-role": "founder"}
    try:
        schema = (HERE.parent / "schema.sql").read_text()
        start = schema.index("CREATE TABLE IF NOT EXISTS tank.jurisdiction_rules")
        ddl = schema[start:schema.index(");", start) + 2]
        await pool.execute("CREATE SCHEMA tank")
        await pool.execute(ddl)
        await pool.execute(ddl)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            payload = {"rules": [state_rule, city_rule]}
            assert (await client.post(prefix, json=payload)).status_code == 403
            saved = await client.post(prefix, headers=headers, json=payload)
            assert saved.status_code == 200 and saved.json() == {"saved": 2}
            assert (await client.post(prefix, headers=headers, json=payload)).status_code == 200
            assert await pool.fetchval("SELECT count(*) FROM tank.jurisdiction_rules") == 2
            for field in ("as_of", "citation_url"):
                invalid = {k: v for k, v in state_rule.items() if k != field}
                assert (await client.post(prefix, headers=headers, json={"rules": [invalid]})).status_code == 422
            lookup = prefix + "/lookup"
            result = await client.post(lookup, json={**query, "city": DATA["city"].upper()})
            assert result.status_code == 200
            city, unknown = result.json()["items"]
            assert (city["rule"], city["conditions"]) == ("allowed_with_conditions", DATA["conditions"])
            assert (city["citation_url"], city["as_of"]) == (DATA["citation_url"], DATA["as_of"])
            assert city["condition_id"] and city["condition_version"] == 1
            revised = {**city_rule, "conditions": DATA["revised_conditions"]}
            assert (await client.post(prefix, headers=headers, json={"rules": [revised]})).status_code == 200
            changed = (await client.post(lookup, json=query)).json()["items"][0]
            assert changed["condition_id"] == city["condition_id"]
            assert changed["condition_version"] == 2 and changed["conditions"] == DATA["revised_conditions"]
            assert unknown == {"regulated_class": DATA["unlisted"], "rule": "unknown"}
            state = await client.post(lookup, json={**query, "city": DATA["state"]})
            assert state.json()["items"][0]["rule"] == "not_allowed"
            assert (await client.post(lookup, json={**query, "city": " "})).status_code == 422
            assert (await client.post(lookup, json={**query, "tenant_id": str(founder.tenant_id)})).status_code == 403
    finally:
        await pool.close()
