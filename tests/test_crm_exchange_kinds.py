import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import command
import httpx
import pytest
import trigger_commands
import trigger_crm
import trigger_routes
from fastapi import FastAPI
from pydantic import ValidationError

KINDS = json.loads((Path(__file__).parent / "fixtures/crm_exchange_kinds.json").read_text())


@pytest.mark.parametrize("kind", KINDS)
def test_command_and_route_require_pinned_schema(kind):
    data = KINDS[kind]
    for model in (command.TriggerCRMWriteArgs, trigger_crm.CRMWriteArgs):
        assert model.model_validate({"resource": kind, "data": data}).data == data
        for invalid in ({**data, "name": ""}, {**data, "custom_fields": {}},
                        {k: v for k, v in data.items() if k != "name"}):
            with pytest.raises(ValidationError):
                model.model_validate({"resource": kind, "data": invalid})


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_new_crm_writes_require_bound_confirmation(kind, monkeypatch):
    actor = command.Actor(uuid4(), str(uuid4()), True)
    record, receipt = uuid4(), uuid4()
    app = FastAPI()
    app.include_router(trigger_crm.router)
    app.dependency_overrides[command.identity] = lambda: actor
    monkeypatch.setattr(trigger_crm, "authorized_actor", AsyncMock(return_value=actor))
    transport = AsyncMock(return_value={"error": False, "id": str(record)})
    monkeypatch.setattr(trigger_crm, "upstream", transport)
    ledger = AsyncMock(return_value=receipt)
    monkeypatch.setattr(trigger_routes, "code_receipt", ledger)
    args = {"resource": kind, "data": KINDS[kind]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        url = "/v1/trigger/crm/write"
        assert (await client.post(url, json=args)).status_code == 409
        token = trigger_commands.CONFIRMED.set((actor.tenant_id, actor.user_id, uuid4(), "trigger.crm.write", args))
        try:
            assert (await client.post(url, json={**args, "tenant_id": str(uuid4())})).status_code == 403
            transport.assert_not_awaited()
            ledger.assert_not_awaited()
            response = await client.post(url, json=args)
            assert response.status_code == 200
            assert response.json()["item"] == {"id": str(record)}
            assert response.json()["ledger_id"] == str(receipt)
            transport.assert_awaited_once_with(actor, kind, record_id=None, method="POST", data=args["data"])
            sent = trigger_crm.CRMWriteArgs.model_validate(args).model_dump(mode="json", exclude_none=True)
            ledger.assert_awaited_once_with(
                actor.tenant_id, "trigger.crm.write",
                messages=[{"role": "user", "content": json.dumps(sent, default=str)}],
                content=json.dumps({"id": str(record)}, default=str))
        finally:
            trigger_commands.CONFIRMED.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("undo,method", [("delete", "DELETE"), ("restore", "PATCH")])
async def test_undo_requires_confirmation_for_exact_import_and_actor(undo, method, monkeypatch):
    actor = command.Actor(uuid4(), str(uuid4()), True)
    identifier = str(uuid4())
    args = {"resource":"companies", "record_id":identifier, "import_id":str(uuid4()), "row_number":1, "undo":undo}
    app = FastAPI()
    app.include_router(trigger_crm.router)
    app.dependency_overrides[command.identity] = lambda: actor
    monkeypatch.setattr(trigger_crm, "authorized_actor", AsyncMock(return_value=actor))
    transport = AsyncMock(return_value={"id":identifier})
    monkeypatch.setattr(trigger_crm, "upstream", transport)
    monkeypatch.setattr(trigger_routes, "code_receipt", AsyncMock(return_value=uuid4()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
        url = "/v1/trigger/crm/write"
        assert (await client.post(url, json=args)).status_code == 409
        transport.assert_not_awaited()
        token = trigger_commands.CONFIRMED.set((actor.tenant_id, actor.user_id, uuid4(), "trigger.crm.write", args))
        try:
            assert (await client.post(url, json={**args,"row_number":2})).status_code == 409
            assert (await client.post(url, json=args)).status_code == 200
            assert transport.await_args.kwargs["method"] == method
            assert transport.await_args.kwargs["import_headers"]["X-Tervory-Import-Tenant"] == str(actor.tenant_id)
        finally:
            trigger_commands.CONFIRMED.reset(token)
