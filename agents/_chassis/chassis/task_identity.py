"""Use Tank's assignment for callbacks made in a running room job."""
import base64
from contextvars import ContextVar
import os

import httpx

current_job = ContextVar("room_identity_job", default=None)


def enabled():
    return os.environ.get("TANK_REQUIRE_ASSERTION", "").strip().lower() in {"1", "true", "yes", "on"}


async def attach(request):
    job = current_job.get()
    if not job or not enabled():
        return
    base = httpx.URL(os.environ.get("TANK_URL", "http://tank:8000"))
    if (request.url.scheme, request.url.netloc) != (base.scheme, base.netloc):
        if "X-Tank-Task-Assertion" in request.headers:
            for header in ("X-Tank-Task-Assertion", "X-Tank-Task-Id", "X-Tank-Key",
                           "X-Tervory-User-Assertion", "X-Tervory-Tenant"):
                request.headers.pop(header, None)
        return
    task_id, tenant = job
    target = request.url.raw_path.decode("ascii")
    key = os.environ.get("TANK_KEY", "")
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as issuer:
        response = await issuer.post(str(base).rstrip("/") + "/v1/room-task-assertions",
            headers={"X-Tank-Key": key}, json={
                "task_id": task_id, "tenant_id": tenant, "method": request.method,
                "target": target, "body": base64.b64encode(request.content).decode("ascii"),
            })
    response.raise_for_status()
    request.headers["X-Tank-Task-Assertion"] = response.json()["assertion"]
    request.headers["X-Tank-Task-Id"] = task_id
    request.headers["X-Tervory-Tenant"] = tenant
