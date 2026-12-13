"""Private, zero-cost capture bridge into the existing forge/review pipeline.

No default backend, provider configuration, network client, or public issuer.
The caller authenticates the tenant and reads the immutable saved handoff. The
injected backend must stage inputs and submit idempotently under Job.id, including
after a process restart. This module does not reconstruct photos by itself.
"""
from abc import ABC, abstractmethod
import hashlib
import json
import re
from typing import Literal
from uuid import UUID, uuid5

from pydantic import Field, model_validator

from .assets import LocalAssets
from .contracts import Strict, NAME, Job, CaptureProvenance, Anchor
from .engine import Engine


class Photo(Strict):
    slot: int = Field(ge=0, le=63, strict=True)
    upload_id: UUID
    revision: int = Field(ge=1, strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(gt=0, le=20_000_000, strict=True)
    width: int = Field(ge=1, le=3000, strict=True)
    height: int = Field(ge=1, le=3000, strict=True)
    warning: str = Field(max_length=200)
    ring: int = Field(ge=1, le=3, strict=True)
    position: int = Field(ge=1, le=24, strict=True)


class CaptureMeasurements(Strict):
    units: Literal['mm']
    coordinate_frame: str = Field(min_length=1, max_length=160)
    anchors: dict[str, Anchor] = Field(min_length=1, max_length=4)
    reviewed: Literal[True]

    @model_validator(mode='before')
    @classmethod
    def explicit_review(cls, value):
        if not isinstance(value,dict) or value.get('reviewed') is not True:
            raise ValueError('Measurements must be explicitly reviewed')
        return value

    @model_validator(mode='after')
    def names_and_frame(self):
        if not self.coordinate_frame.strip() or any(not re.fullmatch(NAME, name) for name in self.anchors):
            raise ValueError('Name the measured origin/axes and attachment points')
        return self


class Handoff(Strict):
    format: Literal['rig-capture-handoff/1', 'rig-capture-handoff/2']
    capture_id: UUID
    product_id: str = Field(pattern=NAME)
    source_revision: int = Field(ge=64, strict=True)
    dimensions_mm: tuple[float, float, float]
    photos: list[Photo] = Field(min_length=64, max_length=64)
    coverage_reviewed: Literal[True]
    quality_reviewed: Literal[True]
    model_reconstructed: Literal[False]
    model_approved: Literal[False]
    measurements: CaptureMeasurements | None = None

    @model_validator(mode='after')
    def coverage(self):
        if (self.format == 'rig-capture-handoff/2') != (self.measurements is not None):
            raise ValueError('Measurement handoffs require version 2 and reviewed measurements')
        if any(n < .01 or n > 100_000 for n in self.dimensions_mm):
            raise ValueError('Invalid measurements')
        if sum(p.size_bytes for p in self.photos) > 1_000_000_000:
            raise ValueError('Photo limit exceeded')
        for key in ('upload_id', 'sha256', 'revision'):
            if len({getattr(p, key) for p in self.photos}) != 64:
                raise ValueError('Distinct photo versions required')
        for slot, p in enumerate(self.photos):
            ring, position = (1, slot+1) if slot < 24 else (2, slot-23) if slot < 48 else (3, slot-47)
            if (p.slot, p.ring, p.position) != (slot, ring, position) or p.revision > self.source_revision:
                raise ValueError('Invalid coverage order')
        return self


class PrivateCaptureBackend(ABC):
    """Trusted local adapter. No paid/provider implementation is registered.

    stage receives only verified (input name, photo descriptor, bytes) tuples.
    It must persist exact immutable inputs by tenant/job before submit, accepting
    an identical retry and refusing a changed input. submit/poll/artifact follow
    the existing Forge interface. Evidence kind must describe the actual adapter.
    """
    @property
    @abstractmethod
    def evidence_kind(self): ...

    @abstractmethod
    async def stage(self, job, photos): ...

    @abstractmethod
    async def submit(self, job): ...

    @abstractmethod
    async def poll(self, job): ...

    @abstractmethod
    async def artifact(self, job): ...


class CaptureConsumer:
    def __init__(self, engine, backend):
        if (not isinstance(engine.assets, LocalAssets) or engine.model_base
                or not isinstance(backend, PrivateCaptureBackend)
                or backend.evidence_kind not in {'deterministic-fixture', 'local-cpu'}):
            raise ValueError('Explicit private local capture adapter required')
        self.backend = backend
        self.engine = Engine(engine.store, engine.catalogue, backend, engine.assets, sample=engine.sample)
        if self.engine.model_base:
            raise ValueError('Private model storage required')
        self.engine.capture_evidence_kind = backend.evidence_kind

    def job_id(self, tenant, capture, version, sha256):
        return uuid5(UUID(str(tenant)), f'rig-capture/1:{capture}:{version}:{sha256}:{self.backend.evidence_kind}')

    async def prepare(self, tenant, capture, version, sha256, manifest, read_photo):
        tenant, capture = UUID(str(tenant)), UUID(str(capture))
        await self.engine.require(tenant)
        if type(version) is not int or version < 1:
            raise ValueError('Invalid handoff version')
        raw = json.dumps(manifest, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        if len(raw) > 100_000 or hashlib.sha256(raw).hexdigest() != sha256:
            raise ValueError('Handoff checksum mismatch')
        handoff = Handoff.model_validate(manifest)
        if handoff.capture_id != capture:
            raise ValueError('Handoff identity mismatch')
        await self.engine.catalogue.product(tenant, handoff.product_id)
        job = Job(id=self.job_id(tenant, capture, version, sha256), tenant_id=tenant,
                  product_id=handoff.product_id, source='scan',
                  inputs=[f'{tenant}/uploads/{p.upload_id}.jpg' for p in handoff.photos],
                  dimensions_mm=handoff.dimensions_mm, cost_cap_usd=0,
                  anchors=handoff.measurements.anchors if handoff.measurements else {},
                  capture_provenance=CaptureProvenance(capture_id=capture, handoff_version=version,
                      source_revision=handoff.source_revision, manifest_sha256=sha256,
                      evidence_kind=self.backend.evidence_kind))
        verified = []
        for name, photo in zip(job.inputs, handoff.photos):
            # read_photo must enforce tenant + capture + immutable upload UUID.
            data = await read_photo(tenant, capture, photo)
            if not isinstance(data, bytes) or len(data) != photo.size_bytes or hashlib.sha256(data).hexdigest() != photo.sha256:
                raise ValueError('Photo integrity mismatch')
            verified.append((name, photo, data))
        # Preserve the actual encoding in the existing forge input name.
        job.inputs = [name[:-3]+("png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "jpg") for name, _, data in verified]
        verified = [(name, photo, data) for name, (_, photo, data) in zip(job.inputs, verified)]
        previous = await self.engine.store.job(tenant, job.id)
        if previous:
            if Job.model_validate(previous['request']) != job:
                raise ValueError('Preparation identity mismatch')
            if previous['status'] not in {'queued', 'running'}:
                return self.engine.job_view(previous)
        await self.backend.stage(job, verified)
        await self.engine.submit(tenant, job)
        return await self.engine.poll(tenant, job.id)
