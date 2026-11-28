"""When the network returns: send each saved item once, in order, signed by this box.

Order is kept per stream: one stream per quote, one per cart session (its adds,
then its hand-off). A failed item stays queued with a safe reason and holds back
only the later items of its own stream. A lost connection stops the run; the
next run resumes from the first unsynced item. The cloud's receipts make a
replay of an already-applied item return the original result instead of a
second quote, cart or order.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable

import httpx

from .signing import envelope, sign

PATH = "/v1/rig/offline-box/sync"
_CODE = re.compile(r"^[a-z_]{1,40}$")

Post = Callable[[dict[str, Any], str], Awaitable[tuple[int, Any]]]


class Offline(Exception):
    pass


def http_post(base_url: str, client: httpx.AsyncClient) -> Post:
    async def post(value: dict[str, Any], signature: str) -> tuple[int, Any]:
        try:
            response = await client.post(base_url.rstrip("/") + PATH, json=value,
                                         headers={"X-Rig-Box-Signature": signature},
                                         timeout=20, follow_redirects=False)
        except (httpx.TransportError, OSError, asyncio.TimeoutError):
            raise Offline() from None
        try:
            body = response.json()
        except ValueError:
            body = None
        return response.status_code, body
    return post


class Syncer:
    def __init__(self, box_id: str, journals: Any, key_for: Callable[[str], bytes], post: Post) -> None:
        self.box_id, self.journals, self.key_for, self.post = box_id, journals, key_for, post
        self._lock = asyncio.Lock()
        self.last: dict[str, Any] = {"online": None, "synced": 0}

    async def run_once(self) -> dict[str, Any]:
        async with self._lock:  # One sync at a time: never two sends of the same item.
            report = {"synced": 0, "failed": 0, "online": True}
            for tenant in self.journals.tenants():
                try:
                    await self._tenant(tenant, report)
                except Offline:
                    report["online"] = False
                    break
            self.last = report
            return report

    async def _tenant(self, tenant: str, report: dict[str, Any]) -> None:
        journal = self.journals(tenant)
        key = self.key_for(tenant)
        held: set[str] = set()
        for item in await journal.queued():
            if item["stream"] in held:
                continue
            if item["reason"] == "uncertain":
                # The cloud could not confirm it: never sent again automatically.
                # It holds its own stream until staff check it.
                held.add(item["stream"])
                continue
            value = envelope(self.box_id, tenant, item)
            try:
                status, body = await self.post(value, sign(key, value))
            except Offline:
                await journal.failed(item["seq"], "offline")
                raise
            outcome = body.get("status") if isinstance(body, dict) else None
            if status == 200 and outcome in {"accepted", "duplicate"} and isinstance(body.get("result"), dict):
                await journal.synced(item["seq"], body["result"])
                report["synced"] += 1
                continue
            code = (body or {}).get("error", {}).get("code") if isinstance(body, dict) and isinstance(body.get("error"), dict) else None
            if status == 401:
                reason = "signature"
            elif status == 409 and code in {"uncertain", "out_of_order"}:
                reason = code
            elif 400 <= status < 500 and isinstance(code, str) and _CODE.fullmatch(code):
                reason = "rejected:" + code
            else:
                reason = "server"
            await journal.failed(item["seq"], reason)
            report["failed"] += 1
            held.add(item["stream"])
