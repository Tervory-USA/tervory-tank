"""The offline box: the whole shopper journey on one machine with no outside network.

Run: uvicorn rigbox.offline_box.app:app (only with RIG_OFFLINE_BOX_ENABLED=true).

Catalogue: each store's local file goes through the existing CSV/XLSX/JSON
import at every cold start; nothing is pulled from a feed. Search, Complete my
setup, product detail and quotes use the existing service and routes. 3D uses
the existing engine over the store's local approved pack. Quotes, cart adds and
store-cart hand-offs are journalled per store before success is shown, and
synced once, in order, when the network returns.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from rigbox.quotes.senders import DeliveryError
from rigbox.quotes.service import QuoteService
from rigbox.retailer import Retailer
from rigbox.store import MemoryStore

from . import settings
from .cart import BoxCart
from .journal import Journals
from .quotes import JournalQuotes
from .sync import Syncer, http_post
from .three_d import LocalAssets, LocalThreeD

SYNC_SECONDS = 15
FORMATS = {"csv", "tsv", "xlsx", "json"}


class OfflineHandoff:
    """The box never sends to a retailer itself; sync does, through the cloud."""

    async def send(self, **_: Any) -> None:
        raise DeliveryError("offline")


class ConfigError(RuntimeError):
    pass


def read_manifest(path: Path) -> list[dict[str, Any]]:
    try:
        stores = json.loads(path.read_text())["stores"]
        if not isinstance(stores, list) or not stores:
            raise ValueError
        seen = set()
        for row in stores:
            row["tenant_id"] = settings.tenant(row["tenant_id"])
            if row["tenant_id"] in seen or row["catalogue"]["format"] not in FORMATS:
                raise ValueError
            seen.add(row["tenant_id"])
        return stores
    except (OSError, ValueError, KeyError, TypeError, settings.SettingError):
        raise ConfigError(settings.MANIFEST) from None


async def load_store(service: QuoteService, root: Path, row: dict[str, Any]) -> dict[str, int]:
    """One store's catalogue, keys and approvals, from local files through existing paths."""
    tenant, store = row["tenant_id"], service.store
    source = row["catalogue"]
    path = root / source["file"]
    if path.resolve().parent != root.resolve():
        raise ConfigError(settings.MANIFEST)
    raw = path.read_bytes()
    kind = source["format"]
    currency = source.get("currency", "USD")
    retailer = Retailer(service)
    await retailer.set_rule(tenant, {"freight": "0", "duty_percent": "0", "margin_percent": "0",
                                     "shop_currency": currency})
    data = {"provider": "catalogue", "site": "local:" + path.name, "feed_id": "offline-box", "format": kind,
            "currency": currency, "country": source.get("country", "US"), "price_basis": "selling",
            "records_path": source.get("records_path", ""),
            "encoding": "base64" if kind == "xlsx" else "text",
            "contents": base64.b64encode(raw).decode() if kind == "xlsx" else raw.decode("utf-8-sig")}
    if source.get("columns"):
        data["columns"] = source["columns"]
    else:
        from rigbox.feeds.catalogue import suggest_mapping
        data["columns"] = suggest_mapping(data, data["contents"])["columns"]
    imported = await retailer.import_file(tenant, data)
    if not imported.get("ok"):
        raise ConfigError("catalogue")
    # The store's own earlier approvals travel with its snapshot; nothing is approved here.
    for fit in row.get("approved_fits", []):
        await service.approve(tenant, fit["part_sku"], fit.get("fits_sku") or None, fit.get("fits_family") or None)
    await store.put_retailer(tenant, row.get("slug", "store"), None, None, name=row.get("name", ""),
                             theme=row.get("theme", "neutral"), quote_notice=row.get("quote_notice"))
    for key in row.get("keys", []):
        digest = str(key["sha256"])
        if len(digest) != 64:
            raise ConfigError(settings.MANIFEST)
        await store.put_key(tenant, digest, "publishable", list(key.get("origins", [])))
    return {"products": len(await store.products(tenant))}


def create_app(env=None, *, post=None) -> FastAPI:
    env = os.environ if env is None else env
    if not settings.enabled(env):
        raise ConfigError(settings.ENABLED)
    started = time.monotonic()
    box = settings.box_id(env)
    manifest = Path(env.get("RIG_OFFLINE_BOX_MANIFEST", ""))
    data_dir = Path(env.get("RIG_OFFLINE_BOX_DATA_DIR", "/data/offline-box"))

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        stores = read_manifest(manifest)
        journals = Journals(data_dir, [row["tenant_id"] for row in stores])
        store = MemoryStore()
        service = QuoteService(store, None, OfflineHandoff(), JournalQuotes(store, journals))
        counts = {}
        for row in stores:
            settings.signing_key(row["tenant_id"], env)  # Refuse to start without each store's key.
            counts[row["tenant_id"]] = await load_store(service, manifest.parent, row)
        service.cart = BoxCart(service, journals, {row["tenant_id"]: row.get("commerce", {"mode": "quote"})
                                                   for row in stores})
        packs = {row["tenant_id"]: manifest.parent / row["three_d"] for row in stores if row.get("three_d")}
        from rigbox.three_d.engine import Engine
        local = LocalThreeD(store, packs)
        application.state.rig = service
        application.state.rig_three_d = Engine(local, service, None, LocalAssets(local))
        application.state.box = {"journals": journals, "counts": counts,
                                 "ready_ms": int((time.monotonic() - started) * 1000)}
        client = None
        sender = post
        base = env.get("RIG_OFFLINE_BOX_SYNC_URL", "")
        if sender is None and base:
            client = httpx.AsyncClient()
            sender = http_post(base, client)
        syncer = Syncer(box, journals, lambda tenant: settings.signing_key(tenant, env), sender) if sender else None
        application.state.box["syncer"] = syncer
        task = asyncio.create_task(_loop(syncer)) if syncer and post is None else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if client:
                await client.aclose()
            journals.close()

    application = FastAPI(title="Rig offline box", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    from rigbox.api import mount as mount_api
    from rigbox.cart_api import mount as mount_cart
    from rigbox.quotes.hosting import mount as mount_widget
    from rigbox.three_d.api import router as three_d_router
    mount_api(application)
    mount_cart(application)
    mount_widget(application)
    application.include_router(three_d_router)
    from .staff import mount as mount_staff
    mount_staff(application)
    from rigbox.three_d.static import ViewerFiles
    bundle = Path(__file__).resolve().parents[1] / "three_d" / "widget"
    if bundle.is_dir():
        application.mount("/3d", ViewerFiles(directory=bundle, html=True), name="rig-three-d")

    @application.get("/health", include_in_schema=False)
    async def health() -> JSONResponse:
        """Local only: counts, never contacts, keys or catalogue content."""
        state = getattr(application.state, "box", None)
        if state is None:
            return JSONResponse({"ok": False}, status_code=503)
        totals = {"queued": 0, "failed": 0, "synced": 0}
        try:
            for tenant in state["journals"].tenants():
                for name, value in (await state["journals"](tenant).counts()).items():
                    totals[name] += value
        except Exception:
            return JSONResponse({"ok": False, "journal": "unavailable"}, status_code=503)
        syncer = state.get("syncer")
        return JSONResponse({"ok": True, "mode": "offline_box", "ready_ms": state["ready_ms"],
                             "stores": len(state["counts"]),
                             "products": sum(c["products"] for c in state["counts"].values()),
                             "saved": totals,
                             "sync": "not_configured" if syncer is None else
                             ("online" if syncer.last.get("online") else "offline")},
                            headers={"Cache-Control": "no-store"})

    return application


async def _loop(syncer: Syncer) -> None:
    while True:
        try:
            await syncer.run_once()
        except Exception:
            # Items stay queued; the next run resumes. No remote body is logged.
            pass
        await asyncio.sleep(SYNC_SECONDS)


def __getattr__(name: str):
    # `uvicorn rigbox.offline_box.app:app` builds the box only when asked to.
    if name == "app":
        return create_app()
    raise AttributeError(name)
