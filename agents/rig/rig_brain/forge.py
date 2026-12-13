"""RIG-5F connection and receipt relay only; the forge never receives our Tank key."""
import asyncio
import json
import os
import socket
import sqlite3
import uuid
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .room import authorize

router = APIRouter(prefix="/forge")
_capture_enabled = False


def bind_capture_bridge(*, enabled=False):
    """Private startup injection only; no route or environment switch enables it."""
    global _capture_enabled
    _capture_enabled = enabled is True



class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    tenant_id: uuid.UUID
    job_id: uuid.UUID
    home_region: Literal["us-east"]


class PaidApprovalStatus(Scope):
    approval_id: uuid.UUID


class Approval(Scope):
    method: Literal["scan", "photogrammetry", "trellis2"]
    inputs: list[str] = Field(min_length=1, max_length=150)
    unit_mm: float = Field(gt=0, le=1000)
    dimensions_mm: tuple[float, float, float]
    max_triangles: int = Field(default=100_000, ge=12, le=100_000)
    max_bytes: int = Field(default=8_000_000, ge=1024, le=8_000_000)
    timeout_seconds: int = Field(default=600, ge=60, le=3600, strict=True)
    cost_cap_usd: Decimal = Field(default=Decimal(0), ge=0, le=100, max_digits=12, decimal_places=6)
    capture_binding: dict | None = None

    @model_validator(mode='after')
    def capture_matches(self):
        if self.capture_binding is not None:
            from forge.capture_binding import validate_request
            validate_request(self.model_dump(mode='json'))
        return self



class Reserve(Scope):
    method: Literal["photogrammetry", "trellis2"]
    timeout_seconds: int = Field(ge=60, le=3600, strict=True)
    cost_cap_usd: Decimal = Field(gt=0, le=100, max_digits=12, decimal_places=6)


class Complete(Scope):
    outcome: Literal["delivered", "failed", "unverified"]
    provider_job_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")


class Launch(Scope):
    namespace: str = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}$')
    transfers: dict


class Step(Scope):
    stage: Literal["intake", "preflight", "blender", "dedup", "simplify", "meshopt", "resize",
                   "gltfpack", "ktx2", "meshopt_final", "model_check", "validate", "studio", "upload",
                   "gpu_submit", "gpu_poll", "gpu_cancel", "gpu_download"]
    outcome: Literal["delivered", "failed"]


def parsed(model, body):
    try:
        return model.model_validate(body)
    except ValidationError:
        raise HTTPException(422, "Invalid forge request.") from None


def trellis_enabled():
    if os.environ.get("RIG_FORGE_TRELLIS_ENABLED", "").lower() != "true":
        raise HTTPException(503, "TRELLIS is disabled pending the founder's licence decision.")


def approval(scope: Scope, *, create: Approval | None = None) -> Approval:
    """Brain-owned durable authority; Forge has no mount or route to write it.

    Commit before forwarding: a lost response can be retried with the identical
    request, but can never replace the scope/cap of an already launched job.
    """
    root = Path(os.environ.get("DATA_DIR", "/data"))
    root.mkdir(parents=True, exist_ok=True)
    path = root / "forge-approvals.sqlite3"
    with closing(sqlite3.connect(path)) as database, database:
        path.chmod(0o600)
        database.execute("CREATE TABLE IF NOT EXISTS jobs (tenant TEXT, job TEXT, request TEXT NOT NULL, PRIMARY KEY(tenant,job))")
        identity = (str(scope.tenant_id), str(scope.job_id))
        if create is not None:
            value = json.dumps(create.model_dump(mode="json", exclude_none=True), sort_keys=True)
            database.execute("INSERT OR IGNORE INTO jobs VALUES (?,?,?)", (*identity, value))
        row = database.execute("SELECT request FROM jobs WHERE tenant=? AND job=?", identity).fetchone()
        if row is None:
            raise HTTPException(403, "No brain-approved job matches this receipt.")
        if create is not None and row[0] != value:
            raise HTTPException(409, "Job id has different approved inputs.")
        return Approval.model_validate_json(row[0])


async def forge_addresses():
    addresses = await asyncio.get_running_loop().getaddrinfo("rig-forge", 8010, type=socket.SOCK_STREAM)
    return {row[4][0] for row in addresses}


async def forward(method, base, path, *, key=None, **kwargs):
    try:
        async with asyncio.timeout(40), httpx.AsyncClient(trust_env=False, timeout=40) as client:
            response = await client.request(method, base + path,
                headers={"X-Tank-Key": key} if key else {}, **kwargs)
        if response.status_code not in {200, 202, 400, 401, 403, 404, 409, 422, 429, 503}:
            raise ValueError("upstream unavailable")
        return JSONResponse(response.json(), status_code=response.status_code)
    except (httpx.HTTPError, ValueError, TimeoutError):
        raise HTTPException(503, "Forge or Tank is unavailable; no success is claimed.") from None


async def check_capture_admission(job, key):
    """Read the existing tenant/job paid approval; reserve via the existing control.

    Only Tank can create an approval/reservation; this never claims or launches a job.
    A mismatch may leave a conservative Tank reservation, never an auto-refund.
    """
    if not _capture_enabled:
        raise HTTPException(503, 'Private capture reconstruction is disabled.')
    binding = job.capture_binding
    base = os.environ.get('TANK_URL', 'http://tank:8000').rstrip('/')
    status = await forward('GET', base, '/v1/paid-steps/approvals/' + binding['approval_id'],
                           key=key, params={'tenant_id': str(job.tenant_id)})
    if status.status_code != 200 or json.loads(status.body) != {'state': 'approved', 'run_id': str(job.job_id)}:
        raise HTTPException(403, 'Current capture execution approval is required.')
    result = await forward('POST', base, '/v1/agents/rig/forge/reserve', key=key,
        json={k: job.model_dump(mode='json')[k] for k in
              ('tenant_id', 'job_id', 'home_region', 'method', 'timeout_seconds', 'cost_cap_usd')})
    from forge.capture_binding import verify_grant
    try:
        if result.status_code != 200:
            raise ValueError('Admission unavailable')
        verify_grant(binding, json.loads(result.body),
                     {'tenant_id': str(job.tenant_id), 'job_id': str(job.job_id)}, job.timeout_seconds)
    except (ValueError, TypeError, KeyError):
        raise HTTPException(409, 'Tank admission does not match this capture. No launch is allowed.') from None


@router.post("/jobs")
async def create(body: dict, x_tank_key: str = Header(default="")):
    authorize(x_tank_key, body.get("home_region", ""))
    job = parsed(Approval, body)
    if job.method == "trellis2":
        trellis_enabled()
    if job.capture_binding is not None:
        await check_capture_admission(job, x_tank_key)
    approval(job, create=job)
    return await forward("POST", "http://rig-forge:8010", "/jobs", json=job.model_dump(mode="json", exclude_none=True))


@router.get("/jobs/{job_id}")
async def poll(job_id: uuid.UUID, tenant_id: uuid.UUID, home_region: str,
               x_tank_key: str = Header(default="")):
    authorize(x_tank_key, home_region)
    return await forward("GET", "http://rig-forge:8010", "/jobs/" + str(job_id),
                         params={"tenant_id": str(tenant_id)})


@router.post("/relay/{action}")
async def relay(action: Literal["reserve", "claim", "complete", "steps", "approval", "launch", "inspect", "cancel"], body: dict, request: Request):
    try:
        allowed = await forge_addresses()
    except OSError:
        allowed = set()
    if not request.client or request.client.host not in allowed:
        raise HTTPException(401, "Only Rig's forge may relay receipts.")
    key = os.environ.get("TANK_KEY", "")
    authorize(key, body.get("home_region", ""))
    payload = parsed({"reserve": Reserve, "claim": Scope, "complete": Complete, "steps": Step,
                      "approval": PaidApprovalStatus, "launch": Launch, "inspect": Scope, "cancel": Scope}[action], body)
    job = approval(payload)
    if job.home_region != payload.home_region:
        raise HTTPException(403, "Job region does not match its approval.")
    if action != "steps" or payload.stage.startswith("gpu_"):
        if job.method not in {"trellis2", "photogrammetry"}:
            raise HTTPException(403, "GPU work was not approved for this job.")
    if action in {"reserve", "claim", "launch"} and job.method == "trellis2":
        trellis_enabled()
    if action == 'launch':
        if len(json.dumps(payload.transfers).encode()) > 120_000:
            raise HTTPException(413, 'Too many photo links for one GPU job.')
        manifest = parsed(Approval, payload.transfers.get('manifest'))
        if manifest != job:
            raise HTTPException(403, 'GPU inputs do not match the approved job.')
    if action == "reserve" and (payload.method != job.method or payload.timeout_seconds != job.timeout_seconds
                                 or payload.cost_cap_usd != job.cost_cap_usd):
        raise HTTPException(403, "GPU request does not match the brain's approved method, timeout and cap.")
    if job.capture_binding is not None and action in {'reserve', 'claim', 'launch'}:
        await check_capture_admission(job, key)
    if action == "approval":
        return await forward("GET", os.environ.get("TANK_URL", "http://tank:8000").rstrip("/"),
            "/v1/paid-steps/approvals/" + str(payload.approval_id), key=key,
            params={"tenant_id": str(payload.tenant_id)})
    result = await forward("POST", os.environ.get("TANK_URL", "http://tank:8000").rstrip("/"),
                           "/v1/agents/rig/forge/" + action, key=key, json=payload.model_dump(mode="json"))
    if action == 'reserve' and job.capture_binding is not None and result.status_code == 200:
        from forge.capture_binding import verify_grant
        try:
            verify_grant(job.capture_binding, json.loads(result.body),
                         {'tenant_id': str(job.tenant_id), 'job_id': str(job.job_id)}, job.timeout_seconds)
        except (ValueError, TypeError, KeyError):
            raise HTTPException(409, 'Tank admission does not match this capture. No launch is allowed.') from None
    return result
