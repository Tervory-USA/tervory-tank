"""Private real-photo bridge. No route registration, grant issuer or local fallback.

Caller must use the existing authenticated tenant/owner corridor and immutable
handoff reader. Measurements use the existing Anchor contract. A proposed plan
is not execution permission: Brain independently rechecks Tank's paid approval,
image/budget reservation and current approval before claim/launch.
"""
import copy
import hashlib
import re
from decimal import Decimal
from uuid import UUID, uuid5

from forge.capture_binding import digest, validate_request
from .assets import ForgeFiles
from .capture_consumer import Handoff
from .contracts import CaptureProvenance, Job
from .engine import Engine
from .forge import BrainForge, wire_job
from rigbox.rooms import require_owner
from rigbox.service import RigError


class BrainCaptureConsumer:
    def __init__(self, engine, forge, *, enabled=False):
        self.enabled = enabled is True
        if not isinstance(forge, BrainForge) or not isinstance(forge.files, ForgeFiles):
            raise ValueError('The genuine BrainForge and ForgeFiles adapters are required')
        self.forge = forge
        self.engine = Engine(engine.store, engine.catalogue, forge, engine.assets, sample=engine.sample)
        self.engine.capture_evidence_kind = 'brain-photogrammetry'

    async def plan(self, tenant, capture, version, sha256, manifest, *, anchors, image,
                   cost_cap_usd, approval_id=None, timeout_seconds=900):
        """Compile a proposed exact request. Does not stage, approve or submit."""
        require_owner(tenant)
        await self.engine.require(tenant)
        tenant, capture = UUID(str(tenant)), UUID(str(capture))
        manifest = copy.deepcopy(manifest)
        handoff = Handoff.model_validate(manifest)
        if type(version) is not int or version < 1 or handoff.capture_id != capture or digest(manifest) != sha256:
            raise ValueError('Immutable capture handoff mismatch')
        await self.engine.catalogue.product(tenant, handoff.product_id)
        if (not isinstance(image, str) or not re.fullmatch(r'[a-z0-9][a-z0-9./_-]+@sha256:[a-f0-9]{64}', image)
                or Decimal(str(cost_cap_usd)).as_tuple().exponent < -6):
            raise ValueError('Exact engine image and at most six budget decimals are required')
        # Legacy handoffs do not carry an extension. SHA-bound bytes determine it
        # before staging; these provisional names are used only for the stable ID.
        job = Job(id=capture, tenant_id=tenant, product_id=handoff.product_id, source='scan',
                  inputs=[f'{tenant}/uploads/{p.upload_id}.jpg' for p in handoff.photos],
                  dimensions_mm=handoff.dimensions_mm, anchors=anchors,
                  cost_cap_usd=cost_cap_usd, timeout_seconds=timeout_seconds)
        if handoff.measurements is not None and job.anchors != handoff.measurements.anchors:
            raise ValueError('Execution anchors differ from the reviewed immutable handoff')
        if not job.anchors or job.cost_cap_usd <= 0:
            raise ValueError('Measured anchors and a positive explicit budget are required')
        # Approval ID is deliberately excluded: the existing paid-step authority
        # needs this stable job ID before it can approve it. All execution inputs bind it.
        identity = {'capture': str(capture), 'version': version, 'sha256': sha256, 'image': image,
                    'job': job.model_dump(mode='json', exclude={'id', 'capture_binding', 'capture_provenance'})}
        job.id = uuid5(tenant, 'rig-capture-brain/1:' + digest(identity))
        return job, handoff, {'format': 'rig-capture-forge/1', 'capture_id': str(capture),
            'handoff_version': version, 'manifest_sha256': sha256, 'source_revision': handoff.source_revision,
            'image': image, 'approval_id': str(UUID(str(approval_id))) if approval_id is not None else None}

    async def prepare(self, tenant, capture, version, sha256, manifest, read_photo, **execution):
        if not self.enabled or not self.forge.capture_enabled:
            raise RigError('capture_disabled', 'Capture reconstruction is not enabled.', 503)
        job, handoff, binding = await self.plan(tenant, capture, version, sha256, manifest, **execution)
        if binding['approval_id'] is None:
            raise ValueError('Existing tenant/job execution approval is required')
        # Resolve encoding without keeping the complete capture in memory. Immutable
        # readers may be called twice; staging revalidates every byte against the manifest.
        names = []
        for photo in handoff.photos:
            data = await read_photo(job.tenant_id, handoff.capture_id, photo)
            if not isinstance(data, bytes):
                raise ValueError('Capture reader must return verified bytes')
            if len(data) != photo.size_bytes or hashlib.sha256(data).hexdigest() != photo.sha256:
                raise ValueError('Photo integrity mismatch')
            png = data.startswith(b'\x89PNG\r\n\x1a\n')
            if not png and not data.startswith(b'\xff\xd8\xff'):
                raise ValueError('Capture requires JPEG or PNG bytes')
            names.append(str(photo.upload_id) + ('.png' if png else '.jpg'))
        job.inputs = [f'{job.tenant_id}/uploads/{name}' for name in names]
        body = wire_job(job)
        body['cost_cap_usd'] = format(Decimal(body['cost_cap_usd']).normalize(), 'f')
        body['unit_mm'] = float(body['unit_mm'])
        body['dimensions_mm'] = [float(n) for n in body['dimensions_mm']]
        binding.update(photos=[{'name': name, 'sha256': p.sha256, 'size_bytes': p.size_bytes}
                               for name, p in zip(names, handoff.photos)], request_sha256=digest(body))
        job.capture_binding = binding
        job.capture_provenance = CaptureProvenance(capture_id=handoff.capture_id, handoff_version=version,
            source_revision=handoff.source_revision, manifest_sha256=sha256, evidence_kind='brain-photogrammetry')
        job = Job.model_validate(job.model_dump())
        validate_request(wire_job(job))
        previous = await self.engine.store.job(job.tenant_id, job.id)
        if previous:
            if Job.model_validate(previous['request']) != job:
                raise ValueError('Preparation identity mismatch')
            if previous['status'] not in {'queued', 'running'}:
                return self.engine.job_view(previous)
        async def read(index):
            return await read_photo(job.tenant_id, handoff.capture_id, handoff.photos[index])
        await self.forge.files.stage(job, read_capture=read)
        await self.engine.submit(job.tenant_id, job)
        return await self.engine.poll(job.tenant_id, job.id)
