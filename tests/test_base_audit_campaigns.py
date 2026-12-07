"""The Base case-study audit page lists campaigns, their progress and saved audits (counts only)."""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from types import SimpleNamespace
import uuid

import pytest

import base_audit

T = uuid.uuid4()
DONE, RUNNING = uuid.uuid4(), uuid.uuid4()
NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


class Conn:
    def __init__(self):
        self.calls = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        assert args[0] == T, "every read is tenant scoped"
        if "FROM tank.base_campaigns" in sql:
            return [{"id": DONE, "name": "Texas FFLs", "created_at": NOW, "created_by": "u1"},
                    {"id": RUNNING, "name": "Nevada FFLs", "created_at": NOW, "created_by": "u1"}]
        if "FROM tank.base_campaign_states" in sql:
            return [{"campaign_id": DONE, "state": "TX", "status": "done", "records_count": 300, "finished_at": NOW},
                    {"campaign_id": DONE, "state": "OK", "status": "failed", "records_count": 20, "finished_at": NOW},
                    {"campaign_id": RUNNING, "state": "NV", "status": "running", "records_count": 90, "finished_at": None}]
        if "FROM tank.base_audits" in sql:
            verdicts = {str(i): "correct" for i in range(150)} | {str(i): "wrong" for i in range(150, 160)}
            return [{"id": uuid.uuid4(), "campaign_id": DONE, "seed": 7, "population_size": 250, "created_at": NOW,
                     "created_by": "u1", "reviewed_at": NOW, "reviewed_by": "u1", "verdicts": json.dumps(verdicts)}]
        raise AssertionError(sql)


@pytest.mark.asyncio
async def test_campaigns_list_progress_and_audit_measurements_without_records(monkeypatch):
    conn = Conn()

    @asynccontextmanager
    async def transaction(pool, **kwargs):
        assert kwargs == {"isolation": "repeatable_read", "readonly": True}
        yield conn

    monkeypatch.setattr(base_audit, "tenant_transaction", transaction)
    rows = await base_audit.AuditStore(SimpleNamespace(pool=lambda: None)).campaigns(T, 25)
    assert [row["name"] for row in rows] == ["Texas FFLs", "Nevada FFLs"]
    done, running = rows
    assert done["finished"] is True and running["finished"] is False
    assert done["records"] == 320 and running["records"] == 90
    assert [state["state"] for state in done["states"]] == ["TX", "OK"]
    assert running["audits"] == []
    audit = done["audits"][0]
    assert "records" not in audit and "verdicts" not in audit
    assert audit["measurement"]["reviewed"] == 160 and audit["measurement"]["correct"] == 150
    assert audit["measurement"]["unreviewed"] == 40
    assert conn.calls[0][1] == (T, 25)
