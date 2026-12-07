"""Rig. Public catalogue API for one retailer at a time."""

from __future__ import annotations

import asyncio
import hmac
import importlib.util
import json
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from chassis.app import create_app
from chassis.db import ensure_schedules, schema_for
from chassis.jobs import JobContext
from chassis.logs import log_line
from chassis.tenant_db import activate_tenant, tenant_scope
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from rigbox.tax_keys import mount_store_room, room_key_ok as _room_key_ok
from rigbox.api import mount
from rigbox.page_route import mount_page
from rigbox.retailer_server import serve_retailer
from rigbox.service import RigError, Service
from rigbox.store import PgStore
from rigbox.quotes.api import mount as mount_quotes
from rigbox.quotes.service import QuoteService
from rigbox.quotes.senders import RetailerHandoff
from rigbox.quotes.store import PgQuotes
from rigbox.quotes.hosting import mount as mount_widget
from rigbox.quotes.schedules import refresh as refresh_quote_schedules
from rigbox.quotes.limits import proxy_configured
from rigbox.quotes.store import retention_days

AGENT = os.environ.get("AGENT_NAME", "rig")
from rigbox.rooms import owner, require_owner, RoomGateway, bind_database
HEARTBEAT_TENANT = owner() or "00000000-0000-0000-0000-000000000001"

log = logging.getLogger("agent")


async def ping(ctx: JobContext) -> dict:
    result: dict = {"pong": True, "agent": ctx.agent}
    if ctx.input.get("heartbeat"):
        try:
            saved = await ctx.memory.remember(
                ctx.tenant_id,
                f"{ctx.agent} heartbeat",
                "heartbeat",
                "schedule:*/5",
            )
            result["heartbeats_seen"] = saved.get("seen")
        except Exception as exc:  # noqa: BLE001 — class name only, never the message
            log.warning("heartbeat memory failed (%s)", type(exc).__name__)
            result["memory"] = "unreachable"
    return result


async def pull_feeds(ctx: JobContext) -> dict:
    service: Service = app.state.rig
    http = app.state.http

    async def fetch(url: str) -> Any:
        from rigbox.feed_runtime import fetch as fetch_public_feed
        return await fetch_public_feed(http, url)

    reports = await service.pull_feeds(ctx.tenant_id, fetch)
    log_line(AGENT, json.dumps({"feeds": reports}), tenant_id=ctx.tenant_id, job_id=ctx.job_id)
    return {"pulled": len(reports), "reports": reports}


async def refresh_rates(ctx: JobContext) -> dict:
    """Every six hours: live reference rates for this store's supplier currencies, then reprice."""
    from rigbox.feed_runtime import fetch as fetch_public
    from rigbox.live_rates import ECB_URL, apply, parse
    from rigbox.retailer import Retailer
    day, rates = parse(await fetch_public(app.state.http, ECB_URL))
    result = await apply(Retailer(app.state.rig), str(ctx.tenant_id), day, rates)
    log_line(AGENT, json.dumps({"rates": result}), tenant_id=ctx.tenant_id, job_id=ctx.job_id)
    return result


async def expire_searches(ctx: JobContext) -> dict:
    """Nightly. Deletes saved searches older than the recall window.

    Safe to run twice: the second run finds nothing left to delete.
    It writes only to agent_rig.searches.
    """
    if str(ctx.tenant_id) != HEARTBEAT_TENANT:
        raise PermissionError("Maintenance tenant required")
    service: Service = app.state.rig
    with tenant_scope(None, administrative=True):
        deleted = await service.expire_searches()
    log_line(AGENT, json.dumps({"deleted": deleted}), tenant_id=ctx.tenant_id, job_id=ctx.job_id)
    return {"deleted": deleted}


async def retry_quotes(ctx: JobContext) -> dict:
    return {"attempted": await app.state.rig.retry_pending(ctx.tenant_id)}


async def discover_quote_tenants(ctx: JobContext) -> dict:
    with tenant_scope(None, administrative=True):
        return {"tenants": await refresh_quote_schedules(app.state.pool, app.state.rig.store, ctx.agent)}


app = create_app(
    agent=AGENT,
    handlers={"ping": ping, "pull_feeds": pull_feeds, "refresh_rates": refresh_rates, "expire_searches": expire_searches,
              "retry_quotes": retry_quotes, "discover_quote_tenants": discover_quote_tenants},
    schedules=[
        {
            "tenant_id": HEARTBEAT_TENANT,
            "cron": "*/5 * * * *",
            "kind": "ping",
            "input": {"heartbeat": True},
        },
        {
            "tenant_id": HEARTBEAT_TENANT,
            "cron": "0 3 * * *",
            "kind": "expire_searches",
            "input": {},
        },
        {
            "tenant_id": HEARTBEAT_TENANT,
            "cron": "*/5 * * * *",
            "kind": "discover_quote_tenants",
            "input": {},
        },
    ],
)
mount(app)
from rigbox.cart_api import mount as mount_cart
mount_cart(app)
mount_store_room(app)
from rigbox.bank_transfer import mount_store_room as mount_bank_transfer
mount_bank_transfer(app)
mount_quotes(app)
mount_widget(app)
# Offline box sync receiver: mounted only when RIG_OFFLINE_BOX_ENABLED is literally true.
from rigbox.offline_box.receiver import mount as mount_offline_box
mount_offline_box(app)
app.add_middleware(RoomGateway)

# Chassis job intake and the generated docs are not part of the shopper API.
# The worker and the scheduler still run inside this process.
_CLOSED = {
    "/jobs",
    "/jobs/{job_id}",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/openapi.json",
}


def _close_public_surface(application: FastAPI) -> None:
    application.router.routes = [
        route for route in application.router.routes if getattr(route, "path", None) not in _CLOSED
    ]
    application.openapi_url = None
    application.docs_url = None
    application.redoc_url = None


_close_public_surface(app)
mount_page(app)

# Gates 7+8: memory VIEW/EDIT/FORGET/SWITCH-OFF through signed lifecycle identity.
from rig_memory_api import attach_memory_routes
attach_memory_routes(app)
from rig_actor_context import VerifiedActorMiddleware
app.add_middleware(VerifiedActorMiddleware)


@app.get("/gold/candidates")
async def gold_candidates(
    request: Request,
    tenant_id: str | None = None,
    limit: int = Query(default=200, ge=1, le=200),
    x_tank_key: str = Header(default=""),
) -> list[dict[str, Any]]:
    """Room key only. Private uploaded-product labels for an explicit tenant."""
    key = os.environ.get("TANK_KEY", "")
    # compare_digest on str rejects some headers with TypeError. Bytes compare
    # instead, so a bad or non-ASCII header is 401.
    try:
        matches = bool(key) and bool(x_tank_key) and hmac.compare_digest(key.encode(), x_tank_key.encode())
    except (AttributeError, TypeError, UnicodeError):
        matches = False
    if not matches:
        raise HTTPException(status_code=401, detail="room key required")
    if tenant_id is not None:
        try:
            tenant_id = str(uuid.UUID(tenant_id))
        except ValueError:
            raise HTTPException(status_code=422, detail="The request is not valid.") from None
    with tenant_scope(tenant_id):
        return await _gold_candidates()(_rig_service(request).store, str(tenant_id) if tenant_id else None,
                                        limit, region=os.environ.get("TANK_REGION", "us-east"))


def _gold_candidates():
    """Load this room's gold module by file, not by the shared import name.

    Other rooms also ship a module called gold_sources. Importing by name
    picks up whichever room a test put on the path first.
    """
    cached = getattr(_gold_candidates, "fn", None)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().parent / "gold_sources.py"
    spec = importlib.util.spec_from_file_location("rig_room_gold_sources", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("rig gold sources are missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _gold_candidates.fn = module.candidates
    return module.candidates


# Room-key reads for Tank. Shopper routes stay on X-Rig-Key and are unchanged.
# A request without the room key falls through to those routes. These handlers
# do not write quotes, fits, or keys, and they never put a key in the response.
_ROOM_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ROOM_DROP = frozenset({
    "key", "keys", "key_hash", "secret", "password", "token", "webhook", "email", "origins",
})


def _room_error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _room_tenant(values: list[str]) -> tuple[str | None, JSONResponse | None]:
    named = [value.strip() for value in values if value.strip()]
    if not named:
        return None, _room_error(400, "tenant", "tenant_id is required")
    parsed: list[str] = []
    for value in named:
        try:
            parsed.append(str(uuid.UUID(value)))
        except ValueError:
            return None, _room_error(400, "tenant", "tenant_id is required")
    if any(item != parsed[0] for item in parsed):
        return None, _room_error(403, "tenant", "tenant mismatch")
    require_owner(parsed[0])
    return parsed[0], None


def _query_tenants(request: Request) -> list[str]:
    return [value for key, value in request.query_params.multi_items() if key == "tenant_id"]


def _public_body(value: Any) -> Any:
    """Drop key material. Counts and shopper fields stay."""
    if isinstance(value, list):
        return [_public_body(item) for item in value]
    if not isinstance(value, dict):
        return value
    kept: dict[str, Any] = {}
    for key, item in value.items():
        name = str(key).lower()
        if name in _ROOM_DROP or "secret" in name or name.endswith("_key"):
            continue
        kept[str(key)] = _public_body(item)
    return kept


def _rig_service(request: Request) -> Any:
    service = getattr(request.app.state, "rig", None)
    if service is None:
        raise RigError("unavailable", "Rig is not ready.", 503)
    return service


async def _json_object(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    raw = await request.body()
    if len(raw) > 8192:
        return None, _room_error(413, "invalid", "The request is not valid.")
    if not raw:
        return {}, None
    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        return None, _room_error(422, "invalid", "The request is not valid.")
    if not isinstance(body, dict):
        return None, _room_error(422, "invalid", "The request is not valid.")
    return body, None


async def _catalogue_counts(request: Request) -> JSONResponse:
    """Product and fit counts for the caller's catalogue. No keys."""
    try:
        service = _rig_service(request)
    except RigError as exc:
        return _room_error(exc.status, exc.code, exc.message)
    tenant_id, error = _room_tenant(_query_tenants(request))
    if error is not None or tenant_id is None:
        return error or _room_error(400, "tenant", "tenant_id is required")
    activate_tenant(tenant_id)
    products = await service.store.products(tenant_id)
    fits = await service.store.fits(tenant_id)
    feeds = await service.store.feeds_for(tenant_id)
    retailer = await service.store.retailer(tenant_id)
    from rigbox.catalogue_status import catalogue_status
    # Counts and yes/no facts only: no feed address, email or webhook leaves the room.
    return JSONResponse(catalogue_status(products, fits, feeds, retailer))


async def _room_read(request: Request, kind: str) -> JSONResponse:
    try:
        service = _rig_service(request)
    except RigError as exc:
        return _room_error(exc.status, exc.code, exc.message)
    body: dict[str, Any] = {}
    if request.method == "POST":
        body, error = await _json_object(request)
        if error is not None or body is None:
            return error or _room_error(422, "invalid", "The request is not valid.")
    named = _query_tenants(request)
    if body.get("tenant_id") not in (None, ""):
        named.append(str(body.get("tenant_id")))
    tenant_id, error = _room_tenant(named)
    if error is not None or tenant_id is None:
        return error or _room_error(400, "tenant", "tenant_id is required")
    activate_tenant(tenant_id)
    try:
        if kind == "search":
            raw_limit = request.query_params.get("limit")
            limit = int(raw_limit) if raw_limit and raw_limit.isdigit() else None
            result = await service.search(tenant_id, request.query_params.get("q") or "", limit)
        elif kind == "product":
            result = await service.product(tenant_id, request.url.path.rsplit("/", 1)[-1])
        elif kind == "graph":
            result = await service.graph(tenant_id, request.url.path.rsplit("/", 1)[-1])
        elif kind == "compare":
            ids = body.get("product_ids")
            if not isinstance(ids, list):
                return _room_error(422, "invalid", "The request is not valid.")
            result = await service.compare(tenant_id, [str(item) for item in ids])
        elif kind == "ask":
            product_id = str(body.get("product_id") or "")
            question = body.get("question") if isinstance(body.get("question"), str) else ""
            setup = body.get("setup") if isinstance(body.get("setup"), dict) else None
            # service.ask calls Tank /v1/route with task type rig.ask when a model is needed.
            result = await service.ask(tenant_id, product_id, question, setup)
        else:
            return _room_error(404, "not_found", "No such route.")
    except RigError as exc:
        return _room_error(exc.status, exc.code, exc.message)
    if not isinstance(result, dict):
        return _room_error(502, "unavailable", "Rig did not answer.")
    if request.query_params.get("source_record") == "1" and kind in {"search", "product"}:
        # Bot citations use the exact stored URL/SKU and current facts, never a synthesized link.
        records = await service.store.products(tenant_id)
        indexed = {str(row.get("id") or row.get("sku")): row for row in records
                   if str(row.get("tenant_id", tenant_id)) == tenant_id and row.get("active", True)
                   and not (row.get("attributes") or {}).get("demo_item")}
        def enrich(item):
            row = indexed.get(str(item.get("id"))) if isinstance(item, dict) else None
            if row is None:
                return item
            return {**item, "source_record": {k: str(row[k]) if k == "price" and row[k] is not None else row[k] for k in
                    ("id", "sku", "url", "name", "brand", "price", "currency") if k in row}}
        if kind == "search":
            result = {**result, "results": [enrich(item) for item in result.get("results", [])]}
        else:
            result = enrich(result)
    return JSONResponse(_public_body(result))


def _room_read_kind(method: str, path: str) -> str | None:
    if method == "GET" and path == "/catalogues":
        return "catalogues"
    if method == "GET" and path == "/v1/rig/search":
        return "search"
    if method == "GET":
        prefix, _, item = path.rpartition("/")
        if prefix in {"/v1/rig/products", "/v1/rig/graph"} and _ROOM_ID.fullmatch(item):
            return "product" if prefix.endswith("products") else "graph"
    if method == "POST" and path == "/v1/rig/compare":
        return "compare"
    if method == "POST" and path == "/v1/rig/ask":
        return "ask"
    return None


@app.middleware("http")
async def rig_room_reads(request: Request, call_next):
    """Serve Tank's read with the room key. Shopper calls fall through."""
    if request.url.path == '/health/configuration' and request.method == 'GET':
        from rigbox.configuration import report
        names = getattr(request.app.state, 'missing_settings', [])
        return JSONResponse({**report(), 'startup': {'ready': not names, 'missing_settings': names}},
                            headers={'Cache-Control': 'no-store'})
    missing = getattr(request.app.state, 'missing_settings', [])
    # Static terminal/default config remain useful at day zero without services.
    # The authenticated data and mutation routes retain the startup guard.
    if missing and not (request.method == 'GET' and request.url.path.startswith('/3d/')):
        return JSONResponse(status_code=503, content={"ok": False,
            "error": "Settings unavailable: " + ", ".join(missing), "missing_settings": missing})
    if request.url.path == "/health" and not proxy_configured():
        return JSONResponse(status_code=503, content={"ok": False, "error": "RIG_TRUSTED_PROXY_CIDRS is required"})
    kind = _room_read_kind(request.method.upper(), request.url.path)
    if kind is None or not _room_key_ok(request):
        if kind == "catalogues":
            return JSONResponse(status_code=401, content={"detail": "room key required"})
        return await call_next(request)
    with tenant_scope(None):
        if kind == "catalogues":
            return await _catalogue_counts(request)
        return await _room_read(request, kind)


_inner = app.router.lifespan_context


@asynccontextmanager
async def _lifespan(app: FastAPI):
    from rigbox.configuration import startup_missing
    app.state.missing_settings = await startup_missing(AGENT)
    if app.state.missing_settings:
        log.warning('Settings unavailable: %s', ', '.join(app.state.missing_settings))
        yield
        return
    async with _inner(app):
        store = PgStore(app.state.pool)
        await store.apply_schema()
        await bind_database(app.state.pool)
        retention_days()
        service = QuoteService(store, _TankModels(app.state.tank), RetailerHandoff(app.state.http),
                               PgQuotes(app.state.pool))
        service.models.app = app
        # Locate confirm re-reads offers live: approved-source API, or a Tiger
        # check asked for through Tank and booked to the store. Accept only
        # hands the quote to the store.
        from rigbox.locate_live import product_checkers

        service.locate_checker = product_checkers(app.state.http, store)
        app.state.rig = service
        from rigbox.cart_runtime import install as install_cart
        cart_worker = install_cart(service, app.state.http, app.state.tank)
        if cart_worker is not None:
            service.cart.paid_review = getattr(app.state, 'zinzan_paid_order_review', None)
            # Zin.Zan's dealer step subscribes to Tank's signed bank-transfer events.
            service.cart.bank_paid = getattr(app.state, 'zinzan_bank_paid', None)
            service.cart.bank_expired = getattr(app.state, 'zinzan_bank_expired', None)
        with tenant_scope(None, administrative=True):
            tenants = await store.tenant_ids()
        nightly = [
            {"tenant_id": tenant, "cron": "0 3 * * *", "kind": "pull_feeds", "input": {}}
            for tenant in tenants
        ]
        nightly.extend({"tenant_id": tenant, "cron": "*/5 * * * *", "kind": "retry_quotes", "input": {}}
                       for tenant in tenants)
        async with app.state.pool.acquire() as conn:
            await ensure_schedules(conn, schema_for(AGENT), nightly)
        from rigbox.price_events import consume_loop
        consumer = asyncio.create_task(consume_loop(service, app.state.http))
        from rigbox.savings import worker as savings_worker
        from rig_memory import memory_enabled
        savings_task = asyncio.create_task(savings_worker(service)) if memory_enabled() else None
        try:
            async with serve_retailer(service):
                yield
        finally:
            if savings_task is not None:
                savings_task.cancel()
            pending = list(getattr(service, '_savings_tasks', ()))
            for task in pending:
                task.cancel()
            await asyncio.gather(*([savings_task] if savings_task is not None else []), *pending, return_exceptions=True)
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
            if cart_worker is not None:
                cart_worker.cancel()
                await asyncio.gather(cart_worker, return_exceptions=True)


app.router.lifespan_context = _lifespan


from rigbox.inference import Models


class _TankModels(Models):
    async def complete(self, tenant_id: str, task_type: str, messages: list[dict[str, str]]) -> str:
        from rigbox.savings import model_started, model_result
        from rig_actor_context import get_verified_actor
        from rig_memory import MemoryScopeError, run_with_memory
        from rig_brain_client import brain_then_route
        async with asyncio.timeout(150):
            # Code/free passes first; brain only for gaps; Tank route carries the paid call.
            http = getattr(getattr(self, "app", None), "state", None)
            http_client = getattr(http, "http", None) if http is not None else None
            if http_client is None:
                http_client = getattr(self, "http", None)
            app_state = getattr(getattr(self, "app", None), "state", None)
            memory = getattr(app_state, "memory", None) if app_state is not None else None
            if memory is None:
                memory = getattr(self, "memory", None)

            async def paid(task):
                model_started()
                # Keep Tank ledger path explicit for the room ask contract.
                class _TankRoute:
                    async def route(inner, tenant, kind, msgs):
                        return await self.tank.route(tenant, kind, msgs)

                    async def delegate_task(inner, actor, run_id, kind, payload, recall):
                        return await self.tank.delegate_task(actor, run_id, kind, payload, recall)
                routed = await brain_then_route(
                    http_client,
                    _TankRoute(),
                    tenant_id=tenant_id,
                    task_type=task_type,
                    messages=messages,
                )
                return {
                    "cost_usd": routed.get("cost_usd"),
                    "tokens_in": int(routed.get("tokens_in") or 0),
                    "tokens_out": int(routed.get("tokens_out") or 0),
                    "paid_calls": routed.get("paid_calls", 1),
                    "ledger_ids": routed.get("ledger_ids", []),
                    "result": {
                        "answered_from_memory": bool(routed.get("answered_from_memory")),
                        "content": routed.get("content") or "",
                        "brain": routed.get("brain"),
                        "past_builds": list((task or {}).get("past_builds") or []),
                        "quotes": list((task or {}).get("quotes") or []),
                    },
                    **{k: routed[k] for k in ("content", "brain", "ledger_id") if k in routed},
                }

            actor = get_verified_actor()
            if actor is not None and actor["tenant_id"] != str(tenant_id):
                raise MemoryScopeError("Rig actor scope mismatch")
            task = {"query": (messages[-1].get("content") if messages else "") or task_type, "text": task_type, "messages": messages}
            if memory is not None and actor is not None:
                try:
                    receipt = await run_with_memory(
                        memory,
                        tenant_id=actor["tenant_id"] if actor["tenant_id"] else tenant_id,
                        user_id=actor["user_id"],
                        task_key=str(task_type),
                        task=task,
                        paid_call=paid,
                    )
                except MemoryScopeError:
                    raise
                result = {
                    "content": (receipt.get("result") or {}).get("content") or "",
                    "cost_usd": receipt["cost_usd"],
                    "tokens_in": receipt["tokens_in"],
                    "tokens_out": receipt["tokens_out"],
                    "answered_from_memory": receipt.get("answered_from_memory"),
                    "memory_status": receipt.get("memory_status"),
                    "receipt": receipt,
                    "ledger_ids": receipt.get("ledger_ids", []),
                    **({"ledger_id": receipt["ledger_id"]} if receipt.get("ledger_id") else {}),
                }
            else:
                paid_out = await paid(task)
                result = {
                    "content": paid_out.get("content") or (paid_out.get("result") or {}).get("content") or "",
                    "cost_usd": paid_out.get("cost_usd"),
                    "tokens_in": paid_out.get("tokens_in"),
                    "tokens_out": paid_out.get("tokens_out"),
                    "brain": paid_out.get("brain") or (paid_out.get("result") or {}).get("brain"),
                    "memory_status": "skipped_unverified",
                    "ledger_ids": paid_out.get("ledger_ids", []),
                    **({"ledger_id": paid_out["ledger_id"]} if paid_out.get("ledger_id") else {}),
                }
        if result.get("answered_from_memory") or (result.get("receipt") or {}).get("paid_calls") == 0:
            from rigbox.savings import memory_result
            memory_result()
        else:
            model_result(result)
        return str(result.get('content') or '')


def _public_report(report: dict) -> dict:
    """Import counts only. Keys are never written to the log."""
    return {
        "slug": report.get("slug"),
        "products": report.get("products"),
        "fits": report.get("fits"),
        "keys": report.get("keys", 0),
        "keys_rejected": report.get("keys_rejected", []),
    }


@app.post("/internal/zinzan/{tenant_id}/orders/{checkout}/jurisdiction")
async def jurisdiction_result(tenant_id: str, checkout: str, request: Request):
    from rigbox.cart_api import body, cart
    from rigbox.commerce import CommerceError
    from rigbox.jurisdiction import apply_result
    if not _room_key_ok(request):
        return JSONResponse({'error': {'code': 'unauthorized'}}, status_code=401)
    tenant, error = _room_tenant([str(tenant_id), *_query_tenants(request)])
    if error is not None:
        return error
    activate_tenant(tenant)
    try:
        data = await body(request)
        if set(data) != {'order_id', 'result'} or not checkout.startswith('co_') or not isinstance(data['result'], dict):
            raise CommerceError('invalid')
        row = await apply_result(cart(request), tenant, checkout, data['order_id'], data['result'])
        return JSONResponse({'state': row['state']}, headers={'Cache-Control': 'no-store'})
    except CommerceError:
        log.exception('Jurisdiction result rejected')
        return JSONResponse({'error': {'code': 'invalid'}}, status_code=409)


@app.post("/internal/trigger/bot-quote")
async def trigger_bot_quote(request: Request):
    """Tank's confirmed bot draft uses the existing quote engine unchanged."""
    if not _room_key_ok(request):
        return _room_error(401, "unauthorized", "room key required")
    body, error = await _json_object(request)
    if error is not None or body is None:
        return error
    tenant, error = _room_tenant(_query_tenants(request) + [str(body.get("tenant_id", ""))])
    if error is not None:
        return error
    if body.get("home_region") != os.environ.get("TANK_REGION", "us-east"):
        return _room_error(403, "region", "region mismatch")
    try:
        from rigbox.api import QuoteIn
        from pydantic import ValidationError
        data = QuoteIn.model_validate(body.get("data"))
    except (ValidationError, ValueError, TypeError):
        return _room_error(422, "invalid", "The request is not valid.")
    activate_tenant(tenant)
    try:
        result = await _rig_service(request).quote(tenant, data.model_dump(exclude_none=True))
        return JSONResponse(_public_body(result))
    except RigError as exc:
        return _room_error(exc.status, exc.code, exc.message)
