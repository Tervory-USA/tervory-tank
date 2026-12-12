"""Web-form intake: per-form key, create-only, fixed source, no browser secrets."""
import json
import secrets
from uuid import UUID, uuid4

import pytest
import trigger_crm
import trigger_crm_intake as intake
import trigger_routes
from fastapi import FastAPI
from fastapi.testclient import TestClient

TENANT = UUID("11111111-1111-4111-8111-111111111111")
KEY = secrets.token_urlsafe(24)  # generated per run, never a fixed value


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("TRIGGER_CRM_INTAKE_FORMS", json.dumps({"customnation-quote": {
        "tenant_id": str(TENANT), "token_env": "TRIGGER_CRM_INTAKE_KEY_CUSTOMNATION",
        "source": "customnation.co.za", "kind": "quote"}}))
    monkeypatch.setenv("TRIGGER_CRM_INTAKE_KEY_CUSTOMNATION", KEY)
    intake._recent.clear()
    calls, receipts = [], []
    lead_id = str(uuid4())

    async def upstream(actor, resource, **kwargs):
        calls.append((actor, resource, kwargs))
        assert await kwargs["_authorize"](actor) is actor
        return {"error": False, "lead_obj": {"id": lead_id, "title": kwargs["data"]["title"], "api_token": "x"}}

    async def receipt(tenant, task, **kwargs):
        receipts.append((tenant, task, kwargs))
        return uuid4()

    monkeypatch.setattr(trigger_crm, "upstream", upstream)
    monkeypatch.setattr(trigger_routes, "code_receipt", receipt)
    app = FastAPI()
    app.include_router(intake.router)
    test = TestClient(app)
    test.calls, test.receipts, test.lead_id = calls, receipts, lead_id
    return test


QUOTE = {"first_name": "Ana", "last_name": "Smit", "email": "ana@example.com", "phone": "+27 82 123 4567",
         "message": "Please quote delivery to Cape Town.", "ref": "zz_abc123", "submission_id": "q-42",
         "lines": [{"sku": "CN-100", "name": "Stock", "qty": 2, "price_cents": 1249900, "currency": "ZAR"},
                   {"sku": "CN-200", "name": "Scope mount", "qty": 1, "price_cents": 99900, "currency": "ZAR"}]}


def post(client, body, key=KEY, form="customnation-quote"):
    headers = {"Authorization": f"Bearer {key}"} if key is not None else {}
    return client.post(f"/v1/trigger/crm/intake/{form}", json=body, headers=headers)


def test_quote_files_one_lead_in_the_bound_tenant(client):
    response = post(client, QUOTE)
    assert response.status_code == 200, response.text
    assert response.json()["lead_id"] == client.lead_id and response.json()["kind"] == "quote"
    assert response.json()["model_calls"] == 0
    [(actor, resource, kwargs)] = client.calls
    assert actor.tenant_id == TENANT and not actor.founder and not actor.tenant_admin
    assert resource == "leads" and kwargs["method"] == "POST" and "record_id" not in kwargs
    data = kwargs["data"]
    assert data["source"] == "customnation.co.za" and data["source_detail"] == "quote"
    assert data["source_ref"] == "zz_abc123" and data["title"] == "Quote request from Ana Smit"
    assert "2 x Stock (CN-100) at ZAR 12,499.00 each" in data["description"]
    assert "Total as listed: ZAR 25,997.00" in data["description"]
    assert "Site submission: q-42" in data["description"]
    [(tenant, task, _)] = client.receipts
    assert tenant == TENANT and task == "trigger.crm.intake"


def test_the_site_cannot_choose_source_tenant_or_extra_fields(client):
    for extra in ({"source": "other"}, {"tenant_id": str(uuid4())}, {"record_id": str(uuid4())}):
        assert post(client, {**QUOTE, **extra}).status_code == 422
    assert client.calls == []


@pytest.mark.parametrize("key", [None, "", "wrong", KEY + "x"],
                         ids=["missing", "empty", "wrong", "altered-valid-key"])
def test_wrong_or_missing_key_is_refused_before_any_crm_call(client, key):
    assert post(client, QUOTE, key=key).status_code == 401
    assert client.calls == []


def test_unknown_form_and_unconfigured_key(client, monkeypatch):
    assert post(client, QUOTE, form="other-form").status_code == 404
    assert post(client, QUOTE, form="Bad Form").status_code in {404, 405}
    monkeypatch.delenv("TRIGGER_CRM_INTAKE_KEY_CUSTOMNATION")
    assert post(client, QUOTE).status_code == 503
    assert client.calls == []


def test_bad_fields_and_limits(client):
    assert post(client, {**QUOTE, "first_name": ""}).status_code == 422
    assert post(client, {**QUOTE, "email": "not-an-email"}).status_code == 422
    assert post(client, {**QUOTE, "lines": [{"sku": "A", "qty": 0}]}).status_code == 422
    assert post(client, {**QUOTE, "lines": [{"sku": "A", "qty": 1}] * 51}).status_code == 422
    assert client.calls == []


def test_rate_limit_per_form(client, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(intake.time, "monotonic", lambda: clock[0])
    for _ in range(intake.PER_MINUTE):
        assert post(client, QUOTE).status_code == 200
    assert post(client, QUOTE).status_code == 429
    assert len(client.calls) == intake.PER_MINUTE
    clock[0] += 61
    assert post(client, QUOTE).status_code == 200


def test_plain_lead_without_lines(client, monkeypatch):
    monkeypatch.setenv("TRIGGER_CRM_INTAKE_FORMS", json.dumps({"site-contact": {
        "tenant_id": str(TENANT), "token_env": "TRIGGER_CRM_INTAKE_KEY_CUSTOMNATION"}}))
    response = post(client, {"first_name": "Sam", "email": "sam@example.com", "message": "Call me"}, form="site-contact")
    assert response.status_code == 200, response.text
    data = client.calls[0][2]["data"]
    assert data["title"] == "Web enquiry from Sam" and data["source"] == "site-contact"
    assert data["description"] == "Call me" and "source_ref" not in data
