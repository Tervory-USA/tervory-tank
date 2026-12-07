"""rig.ask — catalogue answers only. Unknown cites are dropped."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any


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


def _ground() -> Any:
    path = _owned("agents/rig/rigbox/ground.py")
    spec = importlib.util.spec_from_file_location("rig_ask_ground", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("rig.ask logic is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def run(payload: dict, ctx: Any) -> dict:
    data = dict(payload or {})
    text = data.get("model_text")
    if not isinstance(text, str):
        text = await ctx.model(
            [{"role": "user", "content": _ground().ask_prompt(data)}],
            task_type="rig.ask",
        )
    return _ground().ask(data, text)
