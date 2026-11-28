"""Durable, ordered, per-store outbox. Written before any success is shown.

Each store has its own SQLite file under its own folder, so one store's rows
never share a file, query or lock with another store's. Writes use WAL and
synchronous=FULL: an acknowledged quote, cart add or hand-off survives a power
cut. Items are only ever marked synced, never deleted, before the cloud
confirms them.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .settings import tenant as checked_tenant

KINDS = ("quote", "cart_add", "cart_handoff")
# Safe failure reasons only: codes, never remote bodies, contacts or exceptions.
REASON = re.compile(r"^(offline|server|signature|uncertain|out_of_order|rejected:[a-z_]{1,40})$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK(kind IN ('quote','cart_add','cart_handoff')),
  key TEXT NOT NULL UNIQUE,
  stream TEXT NOT NULL,
  prev INTEGER,
  body TEXT NOT NULL,
  created_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','synced')),
  reason TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  result TEXT,
  synced_at TEXT
);
CREATE INDEX IF NOT EXISTS outbox_queued ON outbox(status, seq);
CREATE INDEX IF NOT EXISTS outbox_stream ON outbox(stream, seq);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["body"] = json.loads(item["body"])
    item["result"] = json.loads(item["result"]) if item["result"] else None
    return item


class Journal:
    def __init__(self, root: Path, tenant_id: str) -> None:
        self.tenant_id = checked_tenant(tenant_id)
        folder = Path(root) / self.tenant_id
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = folder / "outbox.sqlite3"
        self._lock = asyncio.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    async def _run(self, work):
        async with self._lock:
            return await asyncio.to_thread(work)

    async def append(self, kind: str, key: str, body: dict[str, Any], *, stream: str) -> dict[str, Any]:
        """Idempotent by key: a retried request returns the row already saved."""
        if kind not in KINDS or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key) or not stream:
            raise ValueError("invalid outbox item")
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)

        def work():
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                found = self._db.execute("SELECT * FROM outbox WHERE key=?", (key,)).fetchone()
                if found is not None:
                    return _row(found)
                prev = self._db.execute("SELECT MAX(seq) FROM outbox WHERE stream=?", (stream,)).fetchone()[0]
                self._db.execute("INSERT INTO outbox(kind,key,stream,prev,body,created_at) VALUES(?,?,?,?,?,?)",
                                 (kind, key, stream, prev, encoded, _now()))
                return _row(self._db.execute("SELECT * FROM outbox WHERE key=?", (key,)).fetchone())
        return await self._run(work)

    async def get(self, key: str) -> dict[str, Any] | None:
        def work():
            found = self._db.execute("SELECT * FROM outbox WHERE key=?", (key,)).fetchone()
            return _row(found) if found else None
        return await self._run(work)

    async def stream(self, stream: str) -> list[dict[str, Any]]:
        def work():
            return [_row(r) for r in self._db.execute("SELECT * FROM outbox WHERE stream=? ORDER BY seq", (stream,))]
        return await self._run(work)

    async def stream_all(self, limit: int = 500) -> list[dict[str, Any]]:
        """The latest items of every stream, in order (the staff view reads, never changes them)."""
        def work():
            rows = [_row(r) for r in self._db.execute("SELECT * FROM outbox ORDER BY seq DESC LIMIT ?", (limit,))]
            return rows[::-1]
        return await self._run(work)

    async def queued(self, limit: int = 500) -> list[dict[str, Any]]:
        def work():
            return [_row(r) for r in self._db.execute(
                "SELECT * FROM outbox WHERE status='queued' ORDER BY seq LIMIT ?", (limit,))]
        return await self._run(work)

    async def synced(self, seq: int, result: dict[str, Any]) -> None:
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), default=str)

        def work():
            with self._db:
                self._db.execute("UPDATE outbox SET status='synced', reason=NULL, result=?, synced_at=? "
                                 "WHERE seq=? AND status='queued'", (encoded, _now(), seq))
        await self._run(work)

    async def failed(self, seq: int, reason: str) -> None:
        if not REASON.fullmatch(reason):
            reason = "server"

        def work():
            with self._db:
                self._db.execute("UPDATE outbox SET reason=?, attempts=attempts+1 WHERE seq=? AND status='queued'",
                                 (reason, seq))
        await self._run(work)

    async def counts(self) -> dict[str, int]:
        def work():
            row = self._db.execute(
                "SELECT SUM(status='queued'), SUM(status='queued' AND reason IS NOT NULL AND reason<>'offline'), "
                "SUM(status='synced') FROM outbox").fetchone()
            return {"queued": row[0] or 0, "failed": row[1] or 0, "synced": row[2] or 0}
        return await self._run(work)


class Journals:
    """Only the stores configured on this box have a journal."""

    def __init__(self, root: Path, tenants: list[str]) -> None:
        self.root = Path(root)
        self._by_tenant = {checked_tenant(t): Journal(self.root, t) for t in tenants}

    def __call__(self, tenant_id: str) -> Journal:
        journal = self._by_tenant.get(checked_tenant(tenant_id))
        if journal is None:
            raise KeyError("store not configured on this box")
        return journal

    def tenants(self) -> list[str]:
        return list(self._by_tenant)

    def close(self) -> None:
        for journal in self._by_tenant.values():
            journal.close()
