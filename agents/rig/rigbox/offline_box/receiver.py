"""Cloud side: accept signed items from a registered box, apply each exactly once.

Mounted only when RIG_OFFLINE_BOX_ENABLED is literally true; otherwise main's
routes are unchanged. Receipts live in the existing tenant-scoped commerce_state
rows under the existing per-tenant lock, so no new table or policy is needed.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from chassis.tenant_db import activate_tenant, tenant_scope
from rigbox.cart_store import CartStore
from rigbox.commerce import CommerceError
from rigbox.service import RigError

from . import settings
from .signing import FIELDS, VERSION, verify
from .sync import PATH

LIMIT = 65536


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code}}, status_code=status, headers={"Cache-Control": "no-store"})


def _id(*parts: str) -> str:
    return "obx_" + hashlib.sha256("\x00".join(parts).encode()).hexdigest()


async def apply(service: Any, tenant: str, kind: str, body: dict[str, Any]) -> dict[str, Any]:
    """The existing quote and cart paths. The store's checkout owns any money."""
    if kind == "quote":
        payload, contact = body.get("payload"), body.get("contact")
        if not isinstance(payload, dict) or not isinstance(contact, dict):
            raise RigError("invalid", "The request is not valid.", 422)
        if payload.get("kind") == "setup":
            await service.validate_setup(tenant, payload.get("setup") or {})
        elif payload.get("kind") == "product":
            await service.product(tenant, str((payload.get("product") or {}).get("id") or ""))
        else:
            raise RigError("invalid", "The request is not valid.", 422)
        stored = await service._store_quote(tenant, payload, contact, hold=body.get("hold") is True)
        return {"request_id": stored["request_id"], "delivery": stored["delivery"]}
    cart = getattr(service, "cart", None)
    if cart is None:
        raise CommerceError("cart_unavailable")
    if kind == "cart_add":
        result = await cart.add(tenant, body.get("session"), body.get("product_id"), body.get("quantity"))
        return {"lines": len(result.get("lines", []))}
    if kind == "cart_handoff":
        checkout = await cart.checkout(tenant, body.get("session"))
        return {k: checkout[k] for k in ("id", "state", "checkout_url", "total", "currency", "number") if k in checkout}
    raise RigError("invalid", "The request is not valid.", 422)


async def receive(request: Request) -> JSONResponse:
    raw = await request.body()
    if len(raw) > LIMIT:
        return _error(413, "invalid")
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != set(FIELDS) or value["v"] != VERSION:
            raise ValueError
        tenant = settings.tenant(value["tenant_id"])
        seq, prev = value["seq"], value["prev"]
        if type(seq) is not int or seq < 1 or (prev is not None and (type(prev) is not int or not 0 < prev < seq)):
            raise ValueError
        if not all(isinstance(value[k], str) and value[k] for k in ("box_id", "stream", "kind", "key")):
            raise ValueError
        if not isinstance(value["body"], dict):
            raise ValueError
    except (ValueError, TypeError, KeyError, settings.SettingError):
        return _error(422, "invalid")
    try:
        registered = settings.registry()
    except settings.SettingError:
        return _error(503, "unavailable")
    key = registered.get((value["box_id"], tenant))
    # Unknown box, another store's box, or a changed item: one answer for all.
    if key is None or not verify(key, value, request.headers.get("x-rig-box-signature", "")):
        return _error(401, "signature")
    service = getattr(request.app.state, "rig", None)
    if service is None:
        return _error(503, "unavailable")
    from rigbox.rooms import require_owner
    try:
        require_owner(tenant)
    except RigError:
        return _error(403, "forbidden")
    activate_tenant(tenant)
    box, item_id = value["box_id"], value["key"]
    receipt_id, stream_id = _id(box, "item", item_id), _id(box, "stream", value["stream"])
    rows = CartStore(service.store)
    with tenant_scope(tenant):
        async with rows.lock(tenant, "offline-box:" + box) as locked:
            done = await locked.get(tenant, receipt_id)
            if done is not None and done.get("state") != "refused":
                if done.get("state") == "done" and done.get("seq") == value["seq"]:
                    return JSONResponse({"status": "duplicate", "result": done["result"]}, headers={"Cache-Control": "no-store"})
                # Applying when a previous attempt stopped: never repeat uncertain work.
                return _error(409, "uncertain" if done.get("state") == "applying" else "out_of_order")
            position = await locked.get(tenant, stream_id) or {"last": None}
            if value["prev"] != position["last"]:
                return _error(409, "out_of_order")
            await locked.put(tenant, receipt_id, {"state": "applying", "seq": value["seq"]})
        try:
            result = await apply(service, tenant, value["kind"], value["body"])
        except (RigError, CommerceError) as exc:
            # A refused item created nothing: release it so the box may retry it later.
            code = exc.code if isinstance(exc, RigError) else str(exc)
            async with rows.lock(tenant, "offline-box:" + box) as locked:
                await locked.put(tenant, receipt_id, {"state": "refused", "seq": value["seq"]})
            return _error(422, code if code.replace("_", "").isalpha() and len(code) <= 40 else "invalid")
        async with rows.lock(tenant, "offline-box:" + box) as locked:
            await locked.put(tenant, receipt_id, {"state": "done", "seq": value["seq"], "result": result})
            await locked.put(tenant, stream_id, {"last": value["seq"]})
    return JSONResponse({"status": "accepted", "result": result}, headers={"Cache-Control": "no-store"})


def mount(app: FastAPI, env=None) -> bool:
    if not settings.enabled(env):
        return False
    app.add_api_route(PATH, receive, methods=["POST"], include_in_schema=False)
    return True
