"""Versioned boundary shared by the forge adapter and its explicit stand-in."""
from __future__ import annotations

import math
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_BYTES = 5_000_000
# Studio media the forge renders for each checked model (see forge/pipeline.py).
STUDIO_FILES = tuple(name + suffix for name in ("front", "three-quarter", "side", "top")
                     for suffix in (".png", ".jpg")) + ("turntable.mp4",)
STUDIO_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".mp4": "video/mp4"}
STUDIO_MAX_BYTES = 30_000_000
MAX_TRIANGLES = 100_000
NAME = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class InfoPoint(Strict):
    # Optional only for points written by the original editor. New editors assign UUIDs.
    id: str | None = Field(default=None, pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    position_mm: tuple[float, float, float]
    title: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=500)

    @field_validator("position_mm")
    @classmethod
    def bounded(cls, value):
        if any(abs(n) > 100_000 for n in value):
            raise ValueError("Point is outside the supported dimensions")
        return value

    @field_validator("title", "text")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("Enter a title and description")
        return value.strip()


class ModelPoints(Strict):
    id: UUID
    model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    previous_info_points: list[InfoPoint] = Field(max_length=32)
    info_points: list[InfoPoint] = Field(max_length=32)

    @field_validator("previous_info_points", "info_points")
    @classmethod
    def unique_ids(cls, points):
        ids = [point.id for point in points if point.id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("Point identifiers must be unique")
        return points


class Anchor(Strict):
    position_mm: tuple[float, float, float]
    quaternion: tuple[float, float, float, float]

    @field_validator("position_mm")
    @classmethod
    def bounded(cls, value):
        if any(abs(n) > 100_000 for n in value):
            raise ValueError("Anchor is outside the supported dimensions")
        return value

    @field_validator("quaternion")
    @classmethod
    def normalised(cls, value):
        if not math.isclose(sum(n * n for n in value), 1, abs_tol=0.001):
            raise ValueError("Anchor orientation must be a unit quaternion")
        return value


class CaptureProvenance(Strict):
    format: Literal["rig-capture-result/1"] = "rig-capture-result/1"
    capture_id: UUID
    handoff_version: int = Field(ge=1)
    source_revision: int = Field(ge=64)
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    # Selected by a server-only adapter, never by an upload or browser request.
    evidence_kind: Literal["deterministic-fixture", "local-cpu", "brain-photogrammetry"]


class Job(Strict):
    contract: Literal["rig-forge/1"] = "rig-forge/1"
    id: UUID
    tenant_id: UUID
    product_id: str = Field(pattern=NAME)
    source: Literal["ai", "scan"]
    # Bucket-relative names, never URLs, credentials or caller-selected buckets.
    inputs: list[str] = Field(min_length=1, max_length=70)
    dimensions_mm: tuple[float, float, float]
    anchors: dict[str, Anchor] = Field(default_factory=dict, max_length=32)
    max_bytes: int = Field(default=MAX_BYTES, ge=1024, le=MAX_BYTES)
    max_triangles: int = Field(default=MAX_TRIANGLES, ge=12, le=MAX_TRIANGLES)
    cost_cap_usd: float = Field(ge=0, le=100)
    timeout_seconds: int = Field(default=900, ge=60, le=3600)
    capture_provenance: CaptureProvenance | None = None
    capture_binding: dict | None = None

    @model_validator(mode="after")
    def valid_source(self):
        if self.capture_binding is not None:
            from forge.capture_binding import validate_capture
            validate_capture(self.capture_binding, [n.rsplit('/', 1)[-1] for n in self.inputs])
            provenance = self.capture_provenance
            if (not provenance or provenance.evidence_kind != 'brain-photogrammetry'
                    or str(provenance.capture_id) != self.capture_binding['capture_id']
                    or provenance.handoff_version != self.capture_binding['handoff_version']
                    or provenance.source_revision != self.capture_binding['source_revision']
                    or provenance.manifest_sha256 != self.capture_binding['manifest_sha256']
                    or not self.anchors or self.cost_cap_usd <= 0):
                raise ValueError('Capture measurements and execution binding are required')
        elif self.capture_provenance and self.capture_provenance.evidence_kind == 'brain-photogrammetry':
            raise ValueError('Capture execution binding is required')
        prefix = f"{self.tenant_id}/uploads/"
        suffixes = {"jpg", "jpeg", "png"}
        if self.source == "scan" and not 50 <= len(self.inputs) <= 70:
            raise ValueError("A scan needs 50 to 70 overlapping photos")
        if self.source == "ai" and len(self.inputs) > 4:
            raise ValueError("Choose up to four photos")
        if len(set(self.inputs)) != len(self.inputs):
            raise ValueError("Choose different input files")
        for name in self.inputs:
            if (not name.startswith(prefix) or len(name) > 300
                    or "/" in name[len(prefix):]
                    or any(not re.fullmatch(NAME, p) for p in name.split("/"))
                    or name.rsplit(".", 1)[-1].lower() not in suffixes):
                raise ValueError("Inputs must be this tenant's uploaded files")
        if any(not re.fullmatch(NAME, name) for name in self.anchors):
            raise ValueError("Use simple names for attachment points")
        if any(n <= 0 or n > 100_000 for n in self.dimensions_mm):
            raise ValueError("Supply the real dimensions in millimetres")
        return self


class Report(Strict):
    outward_faces: bool
    watertight: bool
    real_size: bool
    gltf_valid: bool
    triangles: int = Field(gt=0)
    size_bytes: int = Field(gt=0)
    dimensions_mm: tuple[float, float, float]
    compression: Literal["meshopt"]
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    anchors: dict[str, Anchor]
    receipt_ids: list[UUID] = Field(min_length=1)
    # Packshots and turntable video. Optional: reports saved before studio
    # renders existed, or a render that failed, simply list none.
    studio: list[str] = Field(default_factory=list, max_length=len(STUDIO_FILES))

    @field_validator("studio")
    @classmethod
    def known_media(cls, value):
        if len(set(value)) != len(value) or not set(value) <= set(STUDIO_FILES):
            raise ValueError("Unknown studio file")
        return value

    @field_validator("anchors")
    @classmethod
    def named(cls, value):
        if not value or len(value) > 32 or any(not re.fullmatch(NAME, n) for n in value):
            raise ValueError("Name between one and 32 anchors")
        return value

    def rejection(self, job: Job) -> str | None:
        for check, reason in [(self.outward_faces, "Faces point inward"),
                              (self.watertight, "The model has open holes"),
                              (self.real_size, "Real dimensions were not verified"),
                              (self.gltf_valid, "The GLB did not pass validation")]:
            if not check:
                return reason
        if self.triangles > job.max_triangles or self.size_bytes > job.max_bytes:
            return "The model exceeds its size budget"
        if any(not math.isclose(a, b, rel_tol=0.01, abs_tol=0.1)
               for a, b in zip(self.dimensions_mm, job.dimensions_mm)):
            return "The dimensions do not match the requested millimetres"
        return None


class ProgressCost(Strict):
    amount_usd: str | None = Field(default=None, pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    basis: Literal['unknown', 'recorded', 'upper_bound']
    receipt_ids: list[UUID] = Field(default_factory=list)


class Progress(Strict):
    id: str = Field(max_length=100)
    stage: Literal['understand', 'design', 'check', 'price', 'ready']
    at: str = Field(max_length=64)
    elapsed_ms: int = Field(ge=0)
    outcome: Literal['running', 'delivered', 'failed']
    cost: ProgressCost


class Result(Strict):
    contract: Literal["rig-forge/1"] = "rig-forge/1"
    id: UUID
    tenant_id: UUID
    status: Literal["queued", "running", "failed", "draft"]
    report: Report | None = None
    progress: list[Progress] = Field(default_factory=list)
    # An opaque code from a fixed vocabulary, never an upstream error message.
    failure: Literal["conversion", "budget", "timeout", "validation", "unavailable"] | None = None


HEX = r"^#[0-9a-fA-F]{6}$"


class Finish(Strict):
    """A store-defined surface finish shown as a choice in the 3D view."""
    id: str = Field(pattern=NAME)
    name: str = Field(min_length=1, max_length=60)
    color: str = Field(pattern=HEX)
    metalness: float = Field(ge=0, le=1)
    roughness: float = Field(ge=0, le=1)
    # Material names in the approved model this finish recolours; empty = all.
    materials: list[str] = Field(default_factory=list, max_length=16)

    @field_validator("name")
    @classmethod
    def plain(cls, value):
        value = value.strip()
        if not value or any(ord(c) < 32 for c in value):
            raise ValueError("Use a plain finish name")
        return value

    @field_validator("materials")
    @classmethod
    def material_names(cls, value):
        if any(not 0 < len(n) <= 64 or any(ord(c) < 32 for c in n) for n in value):
            raise ValueError("Use the material names from the model")
        return value


class Finishes(Strict):
    product_id: str = Field(pattern=NAME)
    finishes: list[Finish] = Field(default_factory=list, max_length=24)

    @model_validator(mode="after")
    def unique(self):
        if len({f.id for f in self.finishes}) != len(self.finishes):
            raise ValueError("Give each finish its own id")
        return self


class Review(Strict):
    scale: Literal[True]
    appearance: Literal[True]
    attachment_points: Literal[True]


class Assembly(Strict):
    product_id: str = Field(pattern=NAME)
    tier: str = Field(default="complete", pattern=NAME)
    choices: dict[str, str] = Field(default_factory=dict, max_length=12)
