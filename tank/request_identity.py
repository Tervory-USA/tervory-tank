"""Tank's inbound Workspace identity and per-task room assertions."""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime
import base64
import hashlib
import hmac
import json
import os
import uuid

import httpx

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from command_tools._user_assertion import HEADER, SignedUser, sign_assertion, verify_assertion
from product_identity import PRODUCTS, current, product_for_request
from tenant_db import tenant_scope

router = APIRouter()
TASK_HEADER = "X-Tank-Task-Id"
ROOM_NOTE = "X-Tank-Task-Assertion"
ISSUER = "/v1/room-task-assertions"
WORKSPACE = "@workspace"
WORKSPACE_SERVICE_CALLS = frozenset({
    ("GET", b"/v1/trigger-signin/config"),
    ("POST", b"/v1/mobile/session/exchange"),
    ("POST", b"/v1/mobile/session/resolve"),
    ("POST", b"/v1/workspace/registration"),
})
TENANT_FIELDS = frozenset({"tenant", "tenant_id", "tenantId"})
SERVICE_IDENTITY_HEADERS = (
    "x-tervory-user", "x-tervory-admin", "x-tervory-role", "x-tervory-tenant", "x-tenant-id",
    HEADER, "x-trigger-signin-token", "x-mobile-session",
)
accepted: ContextVar[SignedUser | None] = ContextVar("tank_request_identity", default=None)


def enabled():
    return os.environ.get("TANK_REQUIRE_ASSERTION", "").strip().lower() in {"1", "true", "yes", "on"}


def build_router():
    return router if enabled() else APIRouter()


def equal(a, b):
    return bool(a and b and hmac.compare_digest(a.encode(), b.encode()))


def signing_key(room):
    from main import TANK_API_KEY
    workspace_key = os.environ.get("TANK_WORKSPACE_ASSERTION_KEY", "")
    room_key = os.environ.get("TANK_ROOM_ASSERTION_KEY", "")
    key = room_key if room else workspace_key
    if not key or equal(workspace_key, room_key) or equal(key, TANK_API_KEY) or any(
        equal(key, value) for name, value in os.environ.items() if name.startswith("TANK_KEY_")
    ):
        raise HTTPException(503)
    return key


def principal(request):
    from main import TANK_API_KEY
    if any(len(request.headers.getlist(name)) > 1 for name in
           ("x-tank-key", "authorization", HEADER, ROOM_NOTE, TASK_HEADER)):
        raise HTTPException(401)
    presented = request.headers.get("x-tank-key", "")
    bearer = request.headers.get("authorization", "").partition(" ")
    credentials = [presented]
    if bearer[0].lower() == "bearer":
        credentials.append(bearer[2])
    matches = {room for room in PRODUCTS if any(
        equal(key, os.environ.get("TANK_KEY_" + room.upper(), "").strip()) for key in credentials
    )}
    if any(equal(key, TANK_API_KEY) for key in credentials):
        matches.add(WORKSPACE)
    if len(matches) > 1:
        raise HTTPException(401)
    return next(iter(matches), None)


def check_tenant(value, tenant):
    try:
        if uuid.UUID(str(value)) == uuid.UUID(str(tenant)):
            return
    except (TypeError, ValueError):
        pass
    raise HTTPException(403)


def check_payload(value, actor):
    if isinstance(value, list):
        for item in value:
            check_payload(item, actor)
    elif isinstance(value, dict):
        for name, item in value.items():
            if name in TENANT_FIELDS:
                check_tenant(item, actor.tenant_id)
            elif isinstance(item, (dict, list)):
                check_payload(item, actor)


async def require_service_only(request: Request) -> None:
    if any(header in request.headers for header in SERVICE_IDENTITY_HEADERS):
        raise HTTPException(403)
    if TENANT_FIELDS.intersection(request.query_params):
        raise HTTPException(403)

    def reject_tenant(pairs):
        # Inspect each object before duplicate keys can overwrite nested claims.
        if any(name in TENANT_FIELDS for name, _ in pairs):
            raise HTTPException(403)

    body = await request.body()
    if body:
        try:
            json.loads(body, object_pairs_hook=reject_tenant)
        except ValueError:
            # The route owns validation of non-JSON and malformed bodies.
            pass
        except RecursionError:
            raise HTTPException(422) from None


def target(request):
    path = request.scope["raw_path"].decode("ascii")
    query = request.scope["query_string"].decode("ascii")
    return path + ("?" + query if query else "")


async def claim_nonce(tenant_id: str, nonce: str, expires: int) -> bool:
    from main import pool
    tenant = uuid.UUID(tenant_id)
    digest = hashlib.sha256(nonce.encode()).digest()
    with tenant_scope(tenant):
        async with pool().acquire() as conn, conn.transaction():
            await conn.execute("DELETE FROM tank.request_identity_nonces WHERE tenant_id=$1 AND expires_at<=now()", tenant)
            return bool(await conn.fetchval(
                """INSERT INTO tank.request_identity_nonces(tenant_id, digest, expires_at)
                   VALUES ($1,$2,to_timestamp($3)) ON CONFLICT DO NOTHING RETURNING true""",
                tenant, digest, float(expires),
            ))


async def authenticate(request, caller):
    room = caller != WORKSPACE
    task = request.headers.get(TASK_HEADER, "") if room else ""
    audience = f"tank-task/{caller}/{task}" if room else "tank-workspace"
    note = request.headers.get(ROOM_NOTE if room else HEADER, "")
    if not note:
        raise HTTPException(401)
    body = await request.body()
    key = signing_key(room)
    try:
        actor = await verify_assertion(
            note, key=key, product=audience,
            tenant_id=request.headers.get("x-tervory-tenant"), method=request.method,
            target=target(request), body=body, consume_nonce=claim_nonce,
        )
    except PermissionError:
        raise HTTPException(401) from None
    if not room and actor.role not in {"member", "org:admin", "founder"} and request.headers.get("x-tervory-role") != actor.role:
        raise HTTPException(403)
    if not room and request.headers.get("x-tervory-user") != actor.user_id:
        raise HTTPException(403)
    if room and actor.role != "member":
        raise HTTPException(403)
    for name in ("x-tervory-user", "x-tervory-admin"):
        for value in request.headers.getlist(name):
            if value and (value != actor.user_id or (name == "x-tervory-admin" and actor.role != "founder")):
                raise HTTPException(403)
    for role in request.headers.getlist("x-tervory-role"):
        if role and role != actor.role and not (actor.role == "founder" and role == "org:admin"):
            raise HTTPException(403)
    for name in ("x-tervory-tenant", "x-tenant-id"):
        for value in request.headers.getlist(name):
            check_tenant(value, actor.tenant_id)
    for name, value in request.query_params.multi_items():
        if name in TENANT_FIELDS:
            check_tenant(value, actor.tenant_id)
    if room and request.headers.get("x-task-id", task) != task:
        raise HTTPException(403)
    if body and ("json" in request.headers.get("content-type", "application/json") or
                 body.lstrip().startswith((b"{", b"["))):
        try:
            payload = json.loads(body)
            check_payload(payload, actor)
        except (ValueError, RecursionError):
            raise HTTPException(422) from None
        if room and isinstance(payload, dict) and payload.get("user_id", actor.user_id) != actor.user_id:
            raise HTTPException(403)
    return actor


class AssertionMiddleware(BaseHTTPMiddleware):
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not enabled():
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)

    async def dispatch(self, request, call_next):
        try:
            caller = principal(request)
            if caller is None or (request.method == "POST" and request.url.path == ISSUER):
                return await call_next(request)
            if caller == WORKSPACE and (request.method, request.scope.get("raw_path")) in WORKSPACE_SERVICE_CALLS:
                await require_service_only(request)
                return await call_next(request)
            actor = await authenticate(request, caller)
        except HTTPException as exc:
            return JSONResponse({}, status_code=exc.status_code)
        if caller != WORKSPACE:
            if await assignment(caller, request.headers.get(TASK_HEADER), actor.tenant_id) != actor.user_id:
                return JSONResponse({}, status_code=403)
            request.state.verified_product_user = actor
            request.state.verified_product = caller
        request.state.tank_signed_actor = actor
        token = accepted.set(actor)
        try:
            return await call_next(request)
        finally:
            accepted.reset(token)


async def assign(request):
    """Only Tank dispatch creates assignments. Never accept a forwarded task ID."""
    if not enabled():
        return
    request.headers.pop(TASK_HEADER, None)
    room = product_for_request(request)
    if not room or request.method != "POST" or request.url.path != "/jobs":
        return
    from main import pool
    actor = current.get()
    if actor is None:
        raise HTTPException(403)
    body = json.loads(request.content)
    check_tenant(body.get("tenant_id"), actor.tenant_id)
    task = uuid.uuid4()
    url = request.url
    origin = httpx.URL(scheme=url.scheme, host=url.host, port=url.port, path="/")
    with tenant_scope(actor.tenant_id):
        await pool().execute(
            "INSERT INTO tank.room_identity_tasks(id, room, tenant_id, user_id, origin) VALUES ($1,$2,$3,$4,$5)",
            task, room, uuid.UUID(actor.tenant_id), actor.user_id, str(origin),
        )
    request.headers[TASK_HEADER] = str(task)


async def assignment(room, task_id, tenant_id, *, activate=False):
    from main import pool
    try:
        task = uuid.UUID(str(task_id))
        tenant = uuid.UUID(str(tenant_id))
    except (ValueError, TypeError):
        return None
    with tenant_scope(tenant):
        origin = await pool().fetchval(
            "SELECT origin FROM tank.room_identity_tasks WHERE id=$1 AND room=$2 AND tenant_id=$3",
            task, room, tenant,
        )
        if not origin:
            return None
        # Query the same room origin that Tank dispatched to. Treat its reply as
        # data. The room never chooses the grant's user, tenant or destination.
        try:
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
                response = await client.get(
                    origin + "jobs/" + str(task), params={"tenant_id": str(tenant)},
                    headers={"X-Tank-Key": os.environ["TANK_KEY_" + room.upper()], "X-Tervory-Tenant": str(tenant)},
                )
            response.raise_for_status()
            job = response.json()
            if (job["id"] != str(task) or job["tenant_id"] != str(tenant) or job["status"] != "running"
                    or type(job["timeout_s"]) is not int or not 1 <= job["timeout_s"] <= 86400):
                return None
            started = datetime.fromisoformat(job["started_at"])
            if started.tzinfo is None:
                return None
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return None
        if activate:
            await pool().execute(
                """UPDATE tank.room_identity_tasks
                   SET expires_at=LEAST($4::timestamptz, now()) + make_interval(secs=>$5)
                   WHERE id=$1 AND room=$2 AND tenant_id=$3 AND expires_at IS NULL""",
                task, room, tenant, started, job["timeout_s"],
            )
        return await pool().fetchval(
            "SELECT user_id FROM tank.room_identity_tasks WHERE id=$1 AND room=$2 AND tenant_id=$3 AND expires_at>now()",
            task, room, tenant,
        )


class NoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: uuid.UUID
    tenant_id: uuid.UUID
    method: str
    target: str
    body: str


@router.post(ISSUER, include_in_schema=False)
async def issue(body: NoteRequest, request: Request):
    if not enabled():
        raise HTTPException(404)
    room = principal(request)
    if not room or room == WORKSPACE:
        raise HTTPException(401)
    user = await assignment(room, body.task_id, body.tenant_id, activate=True)
    if not user:
        raise HTTPException(403)
    try:
        content = base64.b64decode(body.body, validate=True)
    except ValueError:
        raise HTTPException(422) from None
    actor = SignedUser(str(body.tenant_id), user, "member")
    note = sign_assertion(f"tank-task/{room}/{body.task_id}", actor, body.method, body.target,
                          content, key=signing_key(True))
    return JSONResponse({"assertion": note}, headers={"Cache-Control": "no-store"})
