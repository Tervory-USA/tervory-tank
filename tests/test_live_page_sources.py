"""Actual room read routes, with offline storage doubles. No network, SQL server, or models."""
from __future__ import annotations

import importlib.util
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = UUID('00000000-0000-0000-0000-000000000001')


class Connection:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self.rows

    @asynccontextmanager
    async def acquire(self):
        yield self


def _own_market_packages(monkeypatch) -> None:
    """Skill runs in the same worker can leave another top-level feeds/engines/core in sys.modules
    (market.series_fetch ships its own). Market Lab's app must import its own; restored after the test."""
    room = str(ROOT / "agents" / "market_lab")
    monkeypatch.syspath_prepend(room)
    for name, module in list(sys.modules.items()):
        if name.split(".", 1)[0] in {"feeds", "engines", "core"} and not str(getattr(module, "__file__", "") or "").startswith(room):
            monkeypatch.delitem(sys.modules, name)

@pytest.mark.asyncio
async def test_market_quarantine_route_uses_existing_catalogue_name_and_state(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'agents' / '_chassis'))
    monkeypatch.syspath_prepend(str(ROOT / 'agents' / 'market_lab'))
    # Other room tests share a top-level core package. Load this route in its own test command.
    _own_market_packages(monkeypatch)
    spec = importlib.util.spec_from_file_location('market_live_page_sources', ROOT / 'agents/market_lab/app.py')
    room = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(room)
    conn = Connection([{
        'id': 'offline-batch', 'series_id': f'{PLATFORM}:check_counts:total:AL',
        'source': 'check_counts', 'ref': 'total:AL', 'engine': 'ffl', 'status': 'held',
    }])

    @asynccontextmanager
    async def ledger():
        yield SimpleNamespace(conn=conn)

    monkeypatch.setattr(room, '_ledger', ledger)
    monkeypatch.setattr(room, '_room_key_ok', lambda _: True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=room.app), base_url='http://test') as client:
        result = await client.get('/quarantine')
        assert result.status_code == 200
        assert '00000000-0000-0000-0000' not in result.text
        assert result.json()['batches'][0]['series_name'] == 'Monthly background-check counts by state and type · Alabama'
        sql, args = conn.calls[0]
        assert args == (PLATFORM,)
        assert 's.tenant_id = b.tenant_id' in sql and 'b.tenant_id = $1' in sql
        conn.rows[0]['source'] = 'no-such-source'
        skipped = await client.get('/quarantine')
        assert skipped.status_code == 200
        assert skipped.json() == {'batches': []}


@pytest.mark.parametrize(('bad_fields', 'reason'), [
    ({'ref': None, 'engine': None}, 'series reference or engine missing'),
    ({'ref': None}, 'series reference or engine missing'),
    ({'source': 'no-such-source'}, 'series source unavailable'),
    ({'engine': 'no_such_engine'}, 'series engine unavailable'),
    ({'engine': '../invalid'}, 'series engine unavailable'),
])
@pytest.mark.asyncio
async def test_market_quarantine_skips_only_unlabelled_row(monkeypatch, caplog, bad_fields, reason):
    monkeypatch.syspath_prepend(str(ROOT / 'agents' / '_chassis'))
    monkeypatch.syspath_prepend(str(ROOT / 'agents' / 'market_lab'))
    _own_market_packages(monkeypatch)
    spec = importlib.util.spec_from_file_location('market_quarantine_mixed_rows', ROOT / 'agents/market_lab/app.py')
    room = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(room)
    good = {'id': 'good-batch', 'series_id': f'{PLATFORM}:check_counts:total:AL',
            'source': 'check_counts', 'ref': 'total:AL', 'engine': 'ffl', 'status': 'held'}
    orphan = {**good, 'id': 'orphan-batch', **bad_fields}
    conn = Connection([orphan, good])

    @asynccontextmanager
    async def ledger():
        yield SimpleNamespace(conn=conn)

    monkeypatch.setattr(room, '_ledger', ledger)
    monkeypatch.setattr(room, '_room_key_ok', lambda _: True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=room.app), base_url='http://test') as client:
        result = await client.get('/quarantine')
    assert result.status_code == 200
    assert [row['id'] for row in result.json()['batches']] == ['good-batch']
    assert result.json()['batches'][0]['series_name'] == 'Monthly background-check counts by state and type · Alabama'
    assert 'orphan-batch' in caplog.text and reason in caplog.text
    assert str(PLATFORM) not in caplog.text
    assert conn.rows == [orphan, good]  # Read-only: skipped batches remain stored.
