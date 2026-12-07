"""Zenas's engine for the zenas.* skills: one file, owned by Zenas.

The code lives in Zenas's agents/zenas/core/engine.py (Tervory-AI/tervory-zenas). Tank keeps
that file as its mirror of Zenas (MOVED-PATHS.txt), changed only by Zenas's lock pull request,
and Tank's engine image ships it at /app/agents/zenas/core/engine.py. This module loads that
file and stands in for it, so every zenas.* skill version runs the one copy and none can drift.
"""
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


ZENAS_ENGINE_FILE = _owned("agents/zenas/core/engine.py")
_spec = importlib.util.spec_from_file_location(__name__ + "_mirror", ZENAS_ENGINE_FILE)
if _spec is None or _spec.loader is None:
    raise RuntimeError("Zenas's engine is missing")
_engine = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_engine)
globals().update({name: value for name, value in vars(_engine).items()
                  if not (name.startswith("__") and name.endswith("__"))})
