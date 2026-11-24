"""Idempotency keys so queued Workspace and room actions replay safely.

Switched on only by ENGINE_IDEMPOTENCY_ENABLED=true (the literal word). Unset,
or any other value, leaves every route exactly as it was: the middleware hands
the untouched ASGI call straight on and the endpoint guard calls the original.

When on, a state-changing request on a covered route that carries an
``Idempotency-Key`` header is claimed once per tenant + user + route + key:

* The claim row commits before the action starts, so a second delivery (queue
  duplicate, client retry, concurrent copy) never runs the action again.
* The same key with a different request body returns 409.
* A repeat while the first copy is still running returns 409 with Retry-After.
* When the first copy finishes, its status, headers and body are stored and
  every later repeat gets exactly that response back, without running anything,
  so no second paid model call, receipt or ledger row can happen.
* If the process died while the action was running, the outcome is unknown and
  the key is never re-run automatically (409 ``idempotency_outcome_unknown``),
  matching the command cards' "do not repeat an uncertain side effect" rule.

Calls Tank makes to a product room while serving a claimed request carry a
derived ``Idempotency-Key`` (see ``forward``) so a room that honours keys can
deduplicate end to end. Keys expire after ENGINE_IDEMPOTENCY_TTL_HOURS
(72 when unset).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from inspect import signature
from typing import Any

logger = logging.getLogger(__name__)

SETTING = "ENGINE_IDEMPOTENCY_ENABLED"
TTL_SETTING = "ENGINE_IDEMPOTENCY_TTL_HOURS"
DEFAULT_TTL_HOURS = 72
MAX_TTL_HOURS = 24 * 30
# A running claim older than this is treated as a lost process: outcome unknown.
LEASE_SECONDS = 900
RETRY_AFTER_SECONDS = 5
# Larger responses are not stored; their key resolves as outcome unknown.
MAX_STORED_BYTES = 8 * 1024 * 1024
HEADER = b"idempotency-key"
REPLAYED_HEADER = "Idempotent-Replayed"
METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Response headers never stored or replayed.
UNSTORED_HEADERS = frozenset({"set-cookie", "content-length", "date", "server", "transfer-encoding", "connection"})

# State-changing routes the Workspace and product rooms call through Tank.
# (method, FastAPI route template). Anything not listed here is untouched.
COVERED: tuple[tuple[str, str], ...] = (
    # Workspace chat loop (/v1/command, proxied by workspace/lib/tank.ts).
    ("POST", "/v1/command/threads"),
    ("PATCH", "/v1/command/threads/{thread_id}"),
    ("POST", "/v1/command/threads/{thread_id}/turn"),
    ("POST", "/v1/command/threads/{thread_id}/actions"),
    ("POST", "/v1/command/threads/{thread_id}/attachments"),
    ("POST", "/v1/command/threads/{thread_id}/code-turn"),
    ("POST", "/v1/command/threads/{thread_id}/code-stream"),
    ("POST", "/v1/command/build"),
    ("POST", "/v1/command/cards/{card_id}"),
    ("POST", "/v1/command/builds/{build_id}/followups"),
    # Paid-step approvals and settings.
    ("PUT", "/v1/command/paid-steps/{step_id}"),
    ("POST", "/v1/command/paid-steps/approvals/{approval_id}"),
    ("POST", "/v1/paid-steps/admit"),
    # Rig and room handoffs.
    ("POST", "/v1/rig/tools/{operation}"),
    ("POST", "/v1/rig/tasks"),
    ("DELETE", "/v1/rig/tasks/{task_id}"),
    ("POST", "/v1/rig/memory/{operation}"),
    ("POST", "/v1/agents/{room}/tasks"),
    ("POST", "/v1/agents/{room}/delegate"),
    # Model calls and the receipts they write.
    ("POST", "/v1/route"),
    ("POST", "/v1/ledger/vendor"),
)


def enabled() -> bool:
    return os.environ.get(SETTING) == "true"


def ttl_hours() -> int:
    raw = os.environ.get(TTL_SETTING, "").strip()
    if not raw:
        return DEFAULT_TTL_HOURS
    try:
        value = int(raw)
    except ValueError:
        logger.warning("%s is not a whole number of hours; using %s", TTL_SETTING, DEFAULT_TTL_HOURS)
        return DEFAULT_TTL_HOURS
    if not 1 <= value <= MAX_TTL_HOURS:
        logger.warning("%s must be 1-%s hours; using %s", TTL_SETTING, MAX_TTL_HOURS, DEFAULT_TTL_HOURS)
        return DEFAULT_TTL_HOURS
    return value


def valid_key(value: str) -> bool:
    return 1 <= len(value) <= 255 and all(33 <= ord(ch) <= 126 for ch in value)


@dataclass
class Claim:
    tenant_id: uuid.UUID
    user_id: str
    route: str
    key_hash: str
    request_hash: str
    calls: dict = field(default_factory=dict)


@dataclass
class Pending:
    """Per-request holder: set by the middleware, filled by the endpoint guard."""
    key: str
    method: str
    path: str
    request_hash: str
    used: bool = False
    claim: Claim | None = None
    replayed: bool = False


_pending: ContextVar[Pending | None] = ContextVar("tank_idempotency_pending", default=None)
_active: ContextVar[Claim | None] = ContextVar("tank_idempotency_active", default=None)


def db():
    from main import pool
    return pool()


def _hash(*parts: bytes) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.hexdigest()


def _json(status: int, detail: dict, headers: list[tuple[bytes, bytes]] = ()) -> tuple[int, list, bytes]:
    body = json.dumps({"detail": detail}).encode()
    return status, [(b"content-type", b"application/json"), (b"cache-control", b"no-store"), *headers], body


class IdempotencyMiddleware:
    """Buffer the body of a keyed request, then store the response the guard claimed."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not enabled():
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "")
        raw_key = next((v for k, v in scope.get("headers", ()) if k == HEADER), None)
        if method not in METHODS or raw_key is None:
            # An in-process call made while serving a keyed request is not that request.
            token = _pending.set(None)
            try:
                await self.app(scope, receive, send)
            finally:
                _pending.reset(token)
            return
        key = raw_key.decode("latin-1").strip()
        if not valid_key(key):
            status, headers, body = _json(422, {"code": "idempotency_key_invalid",
                                                "message": "Idempotency-Key must be 1-255 visible ASCII characters."})
            await send({"type": "http.response.start", "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return
        chunks = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                break
        body = b"".join(chunks)
        content_type = next((v for k, v in scope.get("headers", ()) if k == b"content-type"), b"")
        pending = Pending(key=key, method=method, path=scope.get("path", ""),
                          request_hash=_hash(method.encode(), scope.get("path", "").encode(),
                                             scope.get("query_string", b""), content_type, body))
        delivered = False
        import asyncio
        finished = asyncio.Event()

        async def replay_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            # The caller asked for replay: a dropped connection must not cancel
            # work it will ask for again. The response is still stored.
            await finished.wait()
            return {"type": "http.disconnect"}

        status = 500
        headers: list = []
        captured: list[bytes] = []
        size = 0
        complete = False
        client_gone = False
        held = None

        async def deliver(message):
            nonlocal client_gone
            if client_gone:
                return
            try:
                await send(message)
            except Exception:
                client_gone = True

        async def capture(message):
            nonlocal status, headers, size, complete, held
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = list(message.get("headers", ()))
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                size += len(chunk)
                if size <= MAX_STORED_BYTES:
                    captured.append(chunk)
                if not message.get("more_body"):
                    complete = True
                    if pending.claim is not None and not pending.replayed:
                        # The last chunk goes out only after the result is stored,
                        # so a caller that saw the answer always gets it on replay.
                        held = message
                        return
            await deliver(message)

        token = _pending.set(pending)
        try:
            await self.app(scope, replay_receive, capture)
        except BaseException:
            if pending.claim is not None and not pending.replayed:
                await _settle(pending.claim, None)
            raise
        finally:
            finished.set()
            _pending.reset(token)
        if pending.claim is not None and not pending.replayed:
            stored = None
            if complete and size <= MAX_STORED_BYTES:
                kept = [(k, v) for k, v in headers if k.decode("latin-1").lower() not in UNSTORED_HEADERS]
                stored = (status, kept, b"".join(captured))
            await _settle(pending.claim, stored)
        if held is not None:
            await deliver(held)


async def _claim(pending: Pending, tenant_id: uuid.UUID, user_id: str, route: str):
    """Returns a Claim to run, or (status, headers, body) to send back now."""
    from tenant_db import tenant_scope
    key_hash = hashlib.sha256(pending.key.encode()).hexdigest()
    ttl = ttl_hours()
    with tenant_scope(tenant_id):
        async with db().acquire() as conn:
            async with conn.transaction():
                # Bounded clean-up of this tenant's expired keys.
                await conn.execute("""DELETE FROM tank.idempotency_keys WHERE ctid IN (
                    SELECT ctid FROM tank.idempotency_keys WHERE tenant_id=$1 AND expires_at<now() LIMIT 100)""",
                    tenant_id)
                inserted = await conn.fetchval("""INSERT INTO tank.idempotency_keys
                    (tenant_id,user_id,route,key_hash,request_hash,status,lease_until,expires_at)
                    VALUES($1,$2,$3,$4,$5,'running',now()+make_interval(secs=>$6),now()+make_interval(hours=>$7))
                    ON CONFLICT (tenant_id,user_id,route,key_hash) DO NOTHING RETURNING true""",
                    tenant_id, user_id, route, key_hash, pending.request_hash, LEASE_SECONDS, ttl)
                if not inserted:
                    row = await conn.fetchrow("""SELECT *,expires_at<=now() AS expired,lease_until<=now() AS stale
                        FROM tank.idempotency_keys WHERE tenant_id=$1 AND user_id=$2 AND route=$3 AND key_hash=$4
                        FOR UPDATE""", tenant_id, user_id, route, key_hash)
                    if row is None:
                        return _json(409, {"code": "idempotency_request_in_progress",
                                           "message": "This request is already being handled. Try again shortly.",
                                           "retry_after_seconds": RETRY_AFTER_SECONDS},
                                     [(b"retry-after", str(RETRY_AFTER_SECONDS).encode())])
                    if row["expired"]:
                        await conn.execute("""UPDATE tank.idempotency_keys SET request_hash=$5,status='running',
                            response_status=NULL,response_headers=NULL,response_body=NULL,completed_at=NULL,
                            created_at=now(),lease_until=now()+make_interval(secs=>$6),expires_at=now()+make_interval(hours=>$7)
                            WHERE tenant_id=$1 AND user_id=$2 AND route=$3 AND key_hash=$4""",
                            tenant_id, user_id, route, key_hash, pending.request_hash, LEASE_SECONDS, ttl)
                    elif row["request_hash"] != pending.request_hash:
                        return _json(409, {"code": "idempotency_key_reused",
                                           "message": "This Idempotency-Key was already used for a different request."})
                    elif row["status"] == "done":
                        stored = json.loads(row["response_headers"]) if isinstance(row["response_headers"], str) else row["response_headers"]
                        replay = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in stored]
                        replay.append((REPLAYED_HEADER.lower().encode(), b"true"))
                        return row["response_status"], replay, bytes(row["response_body"])
                    elif row["status"] == "running" and not row["stale"]:
                        return _json(409, {"code": "idempotency_request_in_progress",
                                           "message": "This request is already being handled. Try again shortly.",
                                           "retry_after_seconds": RETRY_AFTER_SECONDS},
                                     [(b"retry-after", str(RETRY_AFTER_SECONDS).encode())])
                    else:
                        return _json(409, {"code": "idempotency_outcome_unknown",
                                           "message": "The first attempt did not finish cleanly. It has not been repeated; "
                                                      "check its result before sending it again with a new key."})
    return Claim(tenant_id, user_id, route, key_hash, pending.request_hash)


async def _settle(claim: Claim, stored: tuple[int, list, bytes] | None) -> None:
    from tenant_db import tenant_scope
    try:
        with tenant_scope(claim.tenant_id):
            async with db().acquire() as conn:
                if stored is None:
                    await conn.execute("""UPDATE tank.idempotency_keys SET status='unknown',completed_at=now()
                        WHERE tenant_id=$1 AND user_id=$2 AND route=$3 AND key_hash=$4 AND request_hash=$5 AND status='running'""",
                        claim.tenant_id, claim.user_id, claim.route, claim.key_hash, claim.request_hash)
                    return
                status, headers, body = stored
                await conn.execute("""UPDATE tank.idempotency_keys SET status='done',response_status=$6,
                    response_headers=$7::jsonb,response_body=$8,completed_at=now()
                    WHERE tenant_id=$1 AND user_id=$2 AND route=$3 AND key_hash=$4 AND request_hash=$5 AND status='running'""",
                    claim.tenant_id, claim.user_id, claim.route, claim.key_hash, claim.request_hash, status,
                    json.dumps([[k.decode("latin-1"), v.decode("latin-1")] for k, v in headers]), body)
    except Exception as exc:
        # The claim stays 'running' and resolves as outcome unknown: never re-run.
        logger.error("Idempotency result was not stored: %s", type(exc).__name__)


def _identity(bound: dict) -> tuple[uuid.UUID | None, str]:
    actor = bound.get("actor")
    if actor is not None and getattr(actor, "tenant_id", None) and getattr(actor, "user_id", None):
        return uuid.UUID(str(actor.tenant_id)), str(actor.user_id)
    tenant = bound.get("tenant_id", bound.get("tenant", bound.get("x_tenant_id")))
    user = None
    for name in ("body", "req", "payload"):
        value = bound.get(name)
        if tenant is None and getattr(value, "tenant_id", None) is not None:
            tenant = value.tenant_id
        if user is None and isinstance(getattr(value, "user_id", None), str):
            user = value.user_id
    caller = bound.get("caller")
    if user is None:
        user = f"room:{caller}" if isinstance(caller, str) and caller else "service"
    try:
        return (uuid.UUID(str(tenant)) if tenant not in (None, "") else None), user
    except ValueError:
        return None, user


def _guard(function, method: str):
    parameters = signature(function, eval_str=True)

    @wraps(function)
    async def guarded(**kwargs):
        pending = _pending.get()
        if not enabled() or pending is None or pending.used:
            return await function(**kwargs)
        pending.used = True
        tenant_id, user_id = _identity(parameters.bind_partial(**kwargs).arguments)
        if tenant_id is None:
            return await function(**kwargs)
        outcome = await _claim(pending, tenant_id, user_id, f"{method} {pending.path}")
        if not isinstance(outcome, Claim):
            from starlette.responses import Response
            status, headers, body = outcome
            pending.replayed = True
            response = Response(body, status_code=status)
            response.raw_headers = [(k, v) for k, v in headers]
            response.headers["content-length"] = str(len(body))
            return response
        pending.claim = outcome
        token = _active.set(outcome)
        try:
            response = await function(**kwargs)
        finally:
            _active.reset(token)
        # A streamed body runs after the endpoint returns; keep room calls keyed.
        if hasattr(response, "body_iterator"):
            iterator = response.body_iterator

            async def stream():
                with active(outcome):
                    async for chunk in iterator:
                        yield chunk

            response.body_iterator = stream()
        return response

    guarded.__signature__ = parameters
    guarded._idempotency_guarded = True
    return guarded


def bind(app) -> list[tuple[str, str]]:
    """Guard every covered route registered on app. Returns what was bound."""
    from fastapi.routing import APIRoute
    wanted = set(COVERED)
    bound = []

    def routes(router):
        for route in router.routes:
            if isinstance(route, APIRoute):
                yield route
            elif hasattr(route, "original_router"):
                yield from routes(route.original_router)

    for route in routes(app):
        for method in sorted(route.methods or ()):
            if (method, route.path) not in wanted:
                continue
            if not getattr(route.dependant.call, "_idempotency_guarded", False):
                guarded = _guard(route.dependant.call, method)
                route.dependant.call = guarded
                route.endpoint = guarded
            bound.append((method, route.path))
    return bound


def forward(request, product: str | None) -> None:
    """Give a room call a stable key derived from the claimed request.

    Only exact product-room origins (product_identity) get one; model
    providers never do. A key already set by the call site is kept.
    """
    claim = _active.get()
    if claim is None:
        return
    if product is None:
        # A redirect to any other origin never carries a key this module set.
        if request.headers.get("idempotency-key") in claim.calls.get("sent", ()):
            del request.headers["idempotency-key"]
        return
    if "idempotency-key" in request.headers:
        return
    target = (product, request.method, request.url.raw_path.decode("ascii"))
    count = claim.calls.get(target, 0)
    claim.calls[target] = count + 1
    seed = "|".join([str(claim.tenant_id), claim.user_id, claim.route, claim.key_hash, *target, str(count)])
    derived = str(uuid.UUID(bytes=hashlib.sha256(seed.encode()).digest()[:16], version=4))
    claim.calls.setdefault("sent", set()).add(derived)
    request.headers["Idempotency-Key"] = derived


@contextmanager
def active(claim: Claim | None):
    """Test and worker helper: run code as if serving a claimed request."""
    token = _active.set(claim)
    try:
        yield
    finally:
        _active.reset(token)
