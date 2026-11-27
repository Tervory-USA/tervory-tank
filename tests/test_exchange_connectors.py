import json
from pathlib import Path

import httpx
import pytest
from exchange_connectors import contacts, origin, patch_contact

ROOT = Path(__file__).parent / "fixtures" / "exchange"


@pytest.mark.parametrize("vendor", ["salesforce", "hubspot"])
@pytest.mark.asyncio
async def test_recorded_contact_pull_and_patch(vendor):
    tape = json.loads((ROOT / (vendor + ".json")).read_text())
    events = iter((tape["read"], tape["write"]))

    def replay(request):
        event = next(events)
        assert request.method == event["method"] and request.url.path == event["path"]
        if request.method == "PATCH":
            changes = json.loads(request.content)
            assert changes == (
                {"properties": {"lastname": last}}
                if vendor == "hubspot"
                else {"LastName": last}
            )
        return httpx.Response(event["status"], json=event["response"])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(replay), base_url="https://service.invalid"
    ) as client:
        rows = [row async for row in contacts(client, vendor)]
        assert len(rows) == 1 and rows[0][0] == tape["remote_id"]
        last = json.loads((ROOT / "existing_contacts.json").read_text())[1]["last_name"]
        await patch_contact(client, vendor, rows[0][0], {"last_name": last})
        assert next(events, None) is None


@pytest.mark.parametrize(
    "host",
    ["evil.invalid", "a.my.salesforce.com/path", "a.my.salesforce.com@evil.invalid"],
)
def test_connection_disallows_arbitrary_origins(host):
    with pytest.raises(ValueError):
        origin("salesforce", host)


def test_official_salesforce_instance_domains():
    for host in ("acme.my.salesforce.com", "acme--qa.sandbox.my.salesforce.com"):
        assert origin("salesforce", host) == "https://" + host
    for label in ("a" * 64, "-a", "a-", "a.b", "a:443", ""):
        with pytest.raises(ValueError):
            origin("salesforce", label + ".my.salesforce.com")
