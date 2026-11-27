"""Quotes on the box: saved to the store's journal first, delivered only by sync."""
from __future__ import annotations

from typing import Any

from rigbox.quotes.store import MemoryQuotes


class JournalQuotes(MemoryQuotes):
    """The existing quote flow, with the journal as its durable record.

    The box never contacts a retailer: claim() returns nothing, so the existing
    delivery step is skipped and the shopper sees the existing pending wording.
    """

    def __init__(self, store: Any, journals: Any) -> None:
        super().__init__(store)
        self.journals = journals

    async def create(self, tenant: str, quote: dict[str, Any], *, hold: bool = False) -> None:
        # Fails loudly before any success is shown if the journal cannot be written.
        await self.journals(tenant).append(
            "quote", quote["id"], {"payload": quote["payload"], "contact": quote["contact"], "hold": bool(hold)},
            stream="quote:" + quote["id"])
        await super().create(tenant, quote, hold=hold)

    async def claim(self, tenant: str, quote_id: str) -> dict[str, Any] | None:
        return None

    async def pending(self, tenant: str) -> list[str]:
        return []

    async def status(self, tenant: str, quote_id: str) -> dict[str, Any] | None:
        row = await self.journals(tenant).get(quote_id)
        if row is None or row["kind"] != "quote":
            return None
        delivery = (row["result"] or {}).get("delivery") if row["status"] == "synced" else None
        if delivery not in {"sent", "pending", "needs_person"}:
            delivery = "needs_person" if row["body"].get("hold") and row["status"] != "synced" else "pending"
        return {"status": delivery, "error": row["reason"], "attempts": row["attempts"], "next_attempt_at": None}
