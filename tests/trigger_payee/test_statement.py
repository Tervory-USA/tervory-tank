from uuid import uuid4

import pytest

import trigger_statement_review as review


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
async def test_csv_waits_for_shared_reader_and_uses_explicit_column_mapping(clients, monkeypatch):
    import sys
    from contextlib import contextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    f = clients
    endpoint = "/v1/trigger/crm/statements/review"
    ref = uuid4().hex
    data = f"Memo,Credit,CCY\n{ref},15.25,USD\n".encode()
    upload = {"files": {"file": ("statement.csv", data, "text/csv")},
              "data": {"reference": "Memo", "amount": "Credit", "currency": "CCY"}}
    monkeypatch.setitem(sys.modules, "exchange_formats", None)
    no_engine = await f.client.post(endpoint, **upload)
    assert no_engine.status_code == 503 and ref not in no_engine.text

    @contextmanager
    def reader(file, fmt):
        assert fmt == "csv" and file.read() == data
        yield {}, [({"Memo": ref, "Credit": "15.25", "CCY": "USD"}, None), (None, "invalid")]

    monkeypatch.setitem(sys.modules, "exchange_formats", SimpleNamespace(read_rows=reader))
    monkeypatch.setattr(review, "upstream", AsyncMock(return_value={"results": [], "count": 0}))
    result = await f.client.post(endpoint, **upload)
    assert result.json() == {"rows": [{"row": 1, "result": "unknown_reference", "invoice_id": None},
                                      {"row": 2, "result": "invalid_row", "invoice_id": None}]}
    assert ref not in result.text
