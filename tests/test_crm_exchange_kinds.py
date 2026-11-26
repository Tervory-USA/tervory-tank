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
            ledger.assert_awaited_once_with(actor.tenant_id, "trigger.crm.write")
        finally:
            trigger_commands.CONFIRMED.reset(token)
