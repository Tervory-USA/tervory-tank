"""approved_version() picks the same version whatever order Postgres returns the rows in.

Gate 7/8's Base fixture approves every on-disk base.* version with no approved_at. The old
ORDER BY approved_at DESC LIMIT 1 then returned an arbitrary row, so a concurrent upsert of
tank.skills (another xdist worker on the shared database) could change a batch's pinned refs
between two identical runs and turn an exact repeat into a second paid call.
"""
from __future__ import annotations

import itertools
import os
from datetime import datetime, timedelta, timezone

import pytest

# main reads these at import. Collected before a fixture that sets them (the tenant boundary
# and ladder tests in the same worker), a bare import left LITELLM_MASTER_KEY unset and every
# later request answered 503 "unconfigured". Same defaults as the other module-level importers.
os.environ.setdefault("DATABASE_URL", "postgresql://x:y@localhost/z")
os.environ.setdefault("LITELLM_MASTER_KEY", "test")
os.environ.setdefault("TANK_API_KEY", "test")
import main


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def fetch(self, query, skill_id):
        assert "state='approved'" in query and "present" in query
        return [row for row in self.rows if row["id"] == skill_id]


class _Pool:
    def __init__(self, rows):
        self.rows = rows

    def acquire(self):
        return _Conn(self.rows)


def _rows(*pairs):
    return [{"id": "base.contacts", "version": version, "approved_at": at} for version, at in pairs]


async def _every_order(monkeypatch, rows):
    seen = set()
    for order in itertools.permutations(rows):
        monkeypatch.setattr(main, "pool", lambda order=order: _Pool(list(order)))
        seen.add(await main.approved_version("base.contacts"))
    return seen


@pytest.mark.asyncio
async def test_undated_approvals_pin_the_highest_version_in_any_row_order(monkeypatch):
    rows = _rows(("1.0.0", None), ("1.10.0", None), ("1.3.0", None), ("1.4.0", None))
    assert await _every_order(monkeypatch, rows) == {"1.10.0"}


@pytest.mark.asyncio
async def test_dated_order_is_unchanged_and_ties_break_by_version(monkeypatch):
    now = datetime(2026, 11, 26, tzinfo=timezone.utc)
    # Latest approval wins, as ORDER BY approved_at DESC did.
    assert await _every_order(monkeypatch, _rows(("1.4.0", now - timedelta(days=1)), ("1.1.0", now))) == {"1.1.0"}
    # An undated approval still sorts first under DESC, as before.
    assert await _every_order(monkeypatch, _rows(("1.4.0", now), ("1.0.0", None))) == {"1.0.0"}
    # Equal timestamps no longer depend on row order.
    assert await _every_order(monkeypatch, _rows(("1.2.0", now), ("1.3.0", now))) == {"1.3.0"}


@pytest.mark.asyncio
async def test_no_approved_row_is_none(monkeypatch):
    monkeypatch.setattr(main, "pool", lambda: _Pool([]))
    assert await main.approved_version("base.contacts") is None
