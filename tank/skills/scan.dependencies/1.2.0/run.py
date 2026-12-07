"""scan.dependencies 1.1.0 — offline package advisories. No network."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _owned(relative: str) -> Path:
    """A file its owning product keeps, read from Tank's mirror of that product.

    Tank's engine image ships it at /app/<relative> (tank/Dockerfile); in a checkout it is
    <repository>/<relative>. This package keeps no copy of it, so it cannot drift.
    """
    for parent in Path(__file__).resolve().parents:
        candidate = parent / relative
        if candidate.is_file():
            return candidate
    raise RuntimeError(relative + " is not shipped with this engine")


def _engine():
    path = _owned("agents/radix/scanlib/dependencies.py")
    spec = importlib.util.spec_from_file_location("scan_dependencies_engine", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("scan.dependencies engine is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def run(payload: dict, ctx: object) -> dict:
    del ctx
    if not isinstance(payload, dict):
        payload = {}
    return _engine().run_skill(payload)
