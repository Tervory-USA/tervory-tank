"""Private capture caller binding, using existing identity and paid-step authority.

Selections narrow the existing admin route; they never grant a role or approve
execution. Only already-approved, exact Tank reservations may reach BrainForge.
There is no default binding, HTTP issuer, database mutation or provider client.
"""
import hashlib
import json
import time
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat
from verified_oidc_context import VerifiedOIDCPrincipal, current


class CaptureAdmissionError(HTTPException):
    def __init__(self, status_code, detail, state='denied'):
        super().__init__(status_code,detail)
        self.state=state


class CaptureExecution(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, allow_inf_nan=False, hide_input_in_errors=True)
    tenant_id: UUID
    principal_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    capture_id: UUID
    handoff_version: int = Field(strict=True, ge=1)
    manifest_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    image: str = Field(pattern=r'^[a-z0-9][a-z0-9./_-]+@sha256:[a-f0-9]{64}$')
    anchors: dict = Field(min_length=1, max_length=32)
    cost_cap_usd: Decimal = Field(gt=0, le=100, max_digits=12, decimal_places=6)
    timeout_seconds: int = Field(strict=True, ge=60, le=3600)
    approval_id: UUID
    expires_at: FiniteFloat

    def execution(self):
        return dict(anchors=self.anchors, image=self.image, cost_cap_usd=float(self.cost_cap_usd),
                    timeout_seconds=self.timeout_seconds, approval_id=self.approval_id)


def principal_digest(principal):
    if not isinstance(principal, VerifiedOIDCPrincipal):
        raise HTTPException(403, 'Verified capture identity is required.')
    return hashlib.sha256(json.dumps(principal.identity, default=str, separators=(',', ':')).encode()).hexdigest()


class PrivateBrainCapture:
    def __init__(self, consumer, selections=(), *, enabled=False):
        from rigbox.three_d.capture_brain import BrainCaptureConsumer
        if not isinstance(consumer, BrainCaptureConsumer):
            raise ValueError('The genuine Rig BrainCaptureConsumer is required')
        self.consumer = consumer
        self.enabled = enabled is True
        # Snapshot mutable anchors/configuration; caller mutation cannot change an
        # admitted execution behind the same binding. No lookup is browser-selected.
        rows = [CaptureExecution.model_validate(row) for row in selections]
        keys = [(r.tenant_id, r.principal_sha256, r.capture_id, r.handoff_version) for r in rows]
        if len(set(keys)) != len(keys):
            raise ValueError('Ambiguous private capture execution selection')
        self._selections = tuple(row.model_dump_json() for row in rows)

    async def admit(self, principal, capture, version, sha256, manifest, conn):
        if not self.enabled or not self.consumer.enabled or not self.consumer.forge.capture_enabled:
            raise CaptureAdmissionError(503, 'Private Forge preparation is unavailable. The handoff is preserved.', 'not_enabled')
        if (not isinstance(principal, VerifiedOIDCPrincipal) or current.get() is not principal
                or not principal.member or principal.credential_expires_at <= time.time()):
            raise HTTPException(403, 'Capture execution access expired or was denied.')
        owner = principal_digest(principal)
        rows = [CaptureExecution.model_validate_json(raw) for raw in self._selections]
        selection = next((r for r in rows if (r.tenant_id, r.principal_sha256, r.capture_id, r.handoff_version)
                          == (principal.tenant_id, owner, capture, version)), None)
        if selection is None:
            raise CaptureAdmissionError(403, 'Execution admission is pending for this exact handoff and editor.', 'pending')
        if selection.expires_at <= time.time() or selection.manifest_sha256 != sha256:
            raise CaptureAdmissionError(403, 'No current approval is bound to this exact capture and editor.')
        job, _, _ = await self.consumer.plan(principal.tenant_id, capture, version, sha256, manifest,
                                             **selection.execution())
        from rigbox.three_d.forge import wire_job
        from rig_forge_routes import Reserve
        from paid_steps import fingerprint
        wire = wire_job(job)
        request = Reserve.model_validate({k: wire[k] for k in
            ('tenant_id', 'job_id', 'home_region', 'method', 'timeout_seconds', 'cost_cap_usd')})
        row = await conn.fetchrow('''SELECT f.request,f.grant_payload,f.reserved_usd,
            l.image,l.max_seconds,l.max_job_usd,a.state AS approval_state,a.request_hash
            FROM tank.rig_forge_jobs f
            JOIN tank.rig_forge_limits l ON l.tenant_id=f.tenant_id AND l.method=f.method AND l.enabled
            JOIN tank.paid_step_approvals a ON a.tenant_id=f.tenant_id AND a.run_id=f.id
                AND a.id=$3 AND a.step_id='rig.forge.photogrammetry'
            WHERE f.tenant_id=$1 AND f.id=$2 AND f.method='photogrammetry' ''',
            principal.tenant_id, job.id, selection.approval_id)
        if row is None:
            raise CaptureAdmissionError(403, 'Execution admission is pending or disabled. The handoff is preserved.', 'pending')
        if row['approval_state']=='pending':
            raise CaptureAdmissionError(403, 'Execution approval is pending. No job has been submitted.', 'pending')
        def decoded(value):return json.loads(value) if isinstance(value, str) else value
        from forge.capture_binding import verify_grant
        try:
            if (row['approval_state'] != 'approved' or row['request_hash'] != fingerprint(request.model_dump())
                    or decoded(row['request']) != request.model_dump(mode='json')
                    or row['image'] != selection.image or row['max_seconds'] < selection.timeout_seconds
                    or row['max_job_usd'] < selection.cost_cap_usd
                    or not 0 < row['reserved_usd'] <= selection.cost_cap_usd):
                raise ValueError('Admission mismatch')
            verify_grant({'image': selection.image, 'approval_id': str(selection.approval_id)},
                decoded(row['grant_payload']), {'tenant_id': str(principal.tenant_id), 'job_id': str(job.id)},
                selection.timeout_seconds)
        except (ValueError, TypeError, KeyError):
            raise HTTPException(403, 'Forge execution approval changed or was denied. The handoff is preserved.') from None
        if current.get() is not principal or principal.credential_expires_at <= time.time() or selection.expires_at <= time.time():
            raise HTTPException(403, 'Capture execution access expired or was denied.')
        return selection

    async def status(self, principal, capture, version, sha256, manifest, conn):
        """Read-only owner-visible state; exposes no image, budget, grant or principal."""
        try:
            await self.admit(principal,capture,version,sha256,manifest,conn)
            return {'state':'ready','message':'Existing execution approval matches this saved handoff. Checking status does not submit a job.'}
        except HTTPException as exc:
            return {'state':getattr(exc,'state','denied'), 'message':str(exc.detail)}
        except Exception:
            return {'state':'denied','message':'Measurements or execution admission could not be verified. The saved handoff is preserved.'}
