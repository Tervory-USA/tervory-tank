"""Cart on the box. Lines and the store-cart hand-off are saved in order; no payment, ever.

Same routes and API shapes as the US cart (rigbox.cart_api). The store's own
checkout receives the cart when the box syncs; Rig adds nothing to it and never
creates a checkout link or takes a payment while offline.
"""
from __future__ import annotations

import hashlib
import secrets
from typing import Any

from rigbox.cart import session_id
from rigbox.commerce import CommerceError


class BoxCart:
    def __init__(self, service: Any, journals: Any, commerce: dict[str, dict[str, Any]]) -> None:
        self.service, self.store, self.journals = service, service.store, journals
        self.commerce = commerce

    async def config(self, tenant: str) -> dict[str, Any]:
        config = self.commerce.get(str(tenant)) or {}
        # Only a store that sells through its own cart gets one; quote stores stay quote-only.
        if config.get("mode") != "cart":
            raise CommerceError("cart_disabled")
        return config

    @staticmethod
    def _stream(token: str) -> str:
        return "cart:" + session_id(token)

    async def _state(self, tenant: str, token: str) -> tuple[list[dict], dict | None]:
        rows = await self.journals(tenant).stream(self._stream(token))
        adds = [row for row in rows if row["kind"] == "cart_add"]
        handoff = next((row for row in rows if row["kind"] == "cart_handoff"), None)
        return adds, handoff

    async def view(self, tenant: str, token: str, *, product_id: str | None = None, recheck: bool = False) -> dict:
        await self.config(tenant)
        if recheck:
            raise CommerceError("offline")
        adds, handoff = await self._state(tenant, token)
        result = {"lines": [row["body"]["line"] for row in adds],
                  "checkout_id": handoff["key"] if handoff else None, "recheck_state": None,
                  "saved": {"queued": sum(row["status"] == "queued" for row in adds + ([handoff] if handoff else [])),
                            "synced": sum(row["status"] == "synced" for row in adds + ([handoff] if handoff else []))}}
        if product_id is not None:
            result["product_line"] = next((row["body"]["line"] for row in adds
                                           if row["body"]["line"]["product_id"] == product_id), None)
        return result

    async def add(self, tenant: str, token: str, sku: Any, quantity: Any, *, back_order: bool = False,
                  line_id: Any = None) -> dict:
        await self.config(tenant)
        identity = session_id(token)
        if back_order or line_id is not None:
            # Back orders and line edits need the store's live stock; they wait for a connection.
            raise CommerceError("offline")
        if type(quantity) is not int or not 1 <= quantity <= 100:
            raise CommerceError("quantity")
        if not isinstance(sku, str) or not sku:
            raise CommerceError("product")
        deleted = await self.store.deleted_skus(tenant)
        product = next((p for p in await self.store.products(tenant)
                        if p["sku"] == sku and sku not in deleted and p.get("active", True) is not False), None)
        if product is None:
            raise CommerceError("product")
        adds, handoff = await self._state(tenant, token)
        if handoff is not None or len(adds) >= 50:
            raise CommerceError("cart_locked")
        if any(row["body"]["line"]["product_id"] == sku for row in adds):
            raise CommerceError("duplicate_product")
        # The local catalogue price. The store's cart re-prices it when the box syncs.
        line = {"id": "li_" + secrets.token_hex(16), "product_id": sku, "title": product.get("name", ""),
                "quantity": quantity, "price": str(product.get("price")), "currency": product.get("currency", ""),
                "kind": "saved", "delivery": {}}
        await self.journals(tenant).append("cart_add", "add_" + line["id"],
                                           {"session": token, "product_id": sku, "quantity": quantity, "line": line},
                                           stream="cart:" + identity)
        return await self.view(tenant, token)

    async def remove(self, tenant: str, token: str, line_id: Any) -> dict:
        await self.config(tenant)
        session_id(token)
        raise CommerceError("offline")

    async def checkout(self, tenant: str, token: str) -> dict:
        """Save the store-cart hand-off. No checkout link, no payment: the store's checkout owns money."""
        await self.config(tenant)
        identity = session_id(token)
        adds, handoff = await self._state(tenant, token)
        if not adds:
            raise CommerceError("empty")
        if handoff is None:
            key = "co_box_" + hashlib.sha256(identity.encode()).hexdigest()[:32]
            handoff = await self.journals(tenant).append("cart_handoff", key, {"session": token},
                                                         stream="cart:" + identity)
        return self._public(handoff)

    async def order(self, tenant: str, token: str, checkout_id: Any) -> dict:
        await self.config(tenant)
        _, handoff = await self._state(tenant, token)
        if handoff is None or handoff["key"] != checkout_id:
            raise CommerceError("not_found")
        return self._public(handoff)

    @staticmethod
    def _public(row: dict) -> dict:
        result = {"id": row["key"], "state": "saved" if row["status"] == "queued" else "handed_off",
                  "expires_at": None, "payment_confirmed": False}
        if row["status"] == "synced":
            remote = row["result"] or {}
            # The store's own checkout, created by the cloud cart after reconnecting.
            for name in ("checkout_url", "total", "currency", "number"):
                if name in remote:
                    result[name] = remote[name]
        return result
