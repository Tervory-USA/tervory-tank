"""Server events and errors for PostHog, for reviewing the test phase.

One pure ASGI middleware sees every Tank request after routing. It sends:

* ``tank.api_call`` for every write (POST, PUT, PATCH, DELETE) and every
  request that ends in a server error;
* ``$exception`` for every unhandled exception, so it lands in PostHog
  Error Tracking with its type and Tank's own stack frames.

Nothing personal leaves Tank: properties are the route *template* (never the
raw path or query), method, status, duration, product and region. The
distinct id is an opaque hash of the tenant and user Workspace asserted, or a
per-region server id when there is none (no person profile is made then).
Exception messages are never sent; only the type and file:line frames inside
Tank's own code.

Off when POSTHOG_PROJECT_API_KEY is unset. Events go out in batches from a
background task; a slow or failing PostHog never delays or fails a request.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import time
import traceback
from pathlib import Path
from typing import Any

import httpx

from posthog_door import API_KEY_NAME, credentials_present, host_from_env, opaque_distinct_id

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SKIP_PREFIXES = ("/health", "/metrics", "/openapi.json", "/docs")
BATCH_SIZE = 50
FLUSH_SECONDS = 5.0
QUEUE_LIMIT = 5000
TANK_ROOT = Path(__file__).resolve().parent.parent


def product_for(route: str) -> str:
    """The product a route belongs to, from its first meaningful segment."""
    parts = [p for p in route.split("/") if p and not p.startswith("{")]
    if parts and parts[0] == "v1":
        parts = parts[1:]
    for marker in ("agents", "access", "vaults"):
        if parts and parts[0] == marker and len(parts) > 1:
            parts = parts[1:]
            break
    head = (parts[0] if parts else "tank").split(".")[0].replace("-", "_")
    return head[:40] or "tank"


def route_template(scope: dict[str, Any]) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None) or getattr(route, "path_format", None)
    if isinstance(path, str) and path:
        mount = scope.get("root_path", "") or ""
        return (mount + path)[:200]
    # No matched route (404 or a mounted sub-app): never send the raw path.
    return "unmatched"


def _header(scope: dict[str, Any], name: bytes) -> str:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return value.decode("latin-1").strip()
    return ""


def distinct_for(scope: dict[str, Any], region: str) -> tuple[str, bool]:
    tenant = _header(scope, b"x-tervory-tenant")
    user = _header(scope, b"x-tervory-user")
    if tenant and user:
        return opaque_distinct_id(tenant, user), True
    return f"tank-server-{region}", False


def exception_frames(exc: BaseException) -> list[dict[str, Any]]:
    frames = []
    for frame in traceback.extract_tb(exc.__traceback__)[-30:]:
        try:
            relative = Path(frame.filename).resolve().relative_to(TANK_ROOT)
        except ValueError:
            continue  # library frames carry nothing Tank can fix
        if relative.name == "posthog_events.py":
            continue
        frames.append({"filename": str(relative), "function": frame.name, "lineno": frame.lineno,
                       "in_app": True, "platform": "python"})
    return frames


class PosthogSender:
    """Batches events and posts them to PostHog's batch endpoint."""

    def __init__(self, api_key: str, host: str, client: httpx.AsyncClient | None = None):
        self.api_key = api_key
        self.host = host.rstrip("/")
        self.client = client
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_LIMIT)
        self.task: asyncio.Task | None = None
        self.dropped = 0

    def put(self, event: dict[str, Any]) -> None:
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.dropped += 1
            return
        if self.task is None or self.task.done():
            with contextlib.suppress(RuntimeError):
                self.task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self) -> None:
        while True:
            batch = [await self.queue.get()]
            deadline = time.monotonic() + FLUSH_SECONDS
            while len(batch) < BATCH_SIZE:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(self.queue.get(), remaining))
                except asyncio.TimeoutError:
                    break
            await self.send(batch)

    async def send(self, batch: list[dict[str, Any]]) -> None:
        client = self.client or httpx.AsyncClient(timeout=5.0)
        try:
            await client.post(f"{self.host}/batch/", json={"api_key": self.api_key, "batch": batch})
        except Exception:
            return  # analytics never affects Tank
        finally:
            if self.client is None:
                await client.aclose()


def sender_from_env(environ: dict[str, str] | None = None) -> PosthogSender | None:
    env = os.environ if environ is None else environ
    if not credentials_present(env):
        return None
    try:
        host = host_from_env(env)
    except Exception:
        return None
    return PosthogSender(str(env.get(API_KEY_NAME, "")).strip(), host)


class PosthogEventsMiddleware:
    def __init__(self, app, sender: PosthogSender | None = None, region: str | None = None,
                 environ: dict[str, str] | None = None):
        self.app = app
        self.sender = sender if sender is not None else sender_from_env(environ)
        env = os.environ if environ is None else environ
        self.region = region or str(env.get("TANK_REGION", "") or "us-east")
        self.release = str(env.get("SOURCE_COMMIT", "") or env.get("GIT_SHA", "") or "")[:12]

    async def __call__(self, scope, receive, send):
        if self.sender is None or scope.get("type") != "http" or scope.get("path", "").startswith(SKIP_PREFIXES):
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        status = {"code": 500}

        async def tracked_send(message):
            if message.get("type") == "http.response.start":
                status["code"] = int(message.get("status", 500))
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except BaseException as exc:
            if isinstance(exc, Exception):
                self.record(scope, started, 500, exc)
            raise
        else:
            self.record(scope, started, status["code"], None)

    def record(self, scope: dict[str, Any], started: float, status: int, exc: Exception | None) -> None:
        try:
            method = str(scope.get("method", "")).upper()
            if exc is None and method not in WRITE_METHODS and status < 500:
                return
            route = route_template(scope)
            distinct, person = distinct_for(scope, self.region)
            props: dict[str, Any] = {
                "route": route, "method": method, "status": status,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "product": product_for(route), "region": self.region, "release": self.release,
                "$lib": "tank-posthog-events",
            }
            if not person:
                props["$process_person_profile"] = False
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self.sender.put({"event": "tank.api_call", "distinct_id": distinct, "properties": props,
                             "timestamp": now})
            if exc is not None:
                self.sender.put({"event": "$exception", "distinct_id": distinct, "timestamp": now, "properties": {
                    **props,
                    "$exception_list": [{
                        "type": type(exc).__name__,
                        "value": f"{type(exc).__name__} in {route}",
                        "mechanism": {"handled": False, "synthetic": False},
                        "stacktrace": {"type": "raw", "frames": exception_frames(exc)},
                    }],
                }})
        except Exception:
            return
