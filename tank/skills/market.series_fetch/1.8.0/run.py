"""market.series_fetch — one series from fred, csv, xlsx, or a monthly listing."""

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


def _load() -> Any:
    # Market Lab's own pure.py and feeds, from Tank's mirror of Market Lab (agents/market_lab),
    # which Tank's image ships at /app/agents/market_lab. From 1.8.0 nothing is bundled.
    path = _owned("agents/market_lab/core/pure.py")
    spec = importlib.util.spec_from_file_location("market_lab_pure", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("market lab logic is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _read_fred(payload: dict[str, Any], ctx: Any) -> dict[str, Any]:
    env = getattr(ctx, "env", None) or {}
    key = str(env.get("FRED_API_KEY") or "") if isinstance(env, dict) else ""
    if not key.strip():
        import os

        key = os.environ.get("FRED_API_KEY", "")
    key = key.strip()
    if not key:
        raise RuntimeError("FRED_API_KEY is not set")
    series_id = str(payload.get("series_id") or payload.get("ref") or "")
    try:
        response = await ctx.http.get(
            "https://api.stlouisfed.org/fred/series/observations",
            params={"series_id": series_id, "api_key": key, "file_type": "json"},
        )
    except Exception:  # The key must not appear in the error.
        raise RuntimeError("fred read failed") from None
    status = getattr(response, "status_code", 500)
    if status >= 400:
        raise RuntimeError("fred read failed")
    body = response.json()
    if not isinstance(body, dict):
        raise RuntimeError("fred read failed")
    return body


async def run(payload: dict, ctx) -> dict:
    data = dict(payload or {})
    if data.get("adapter") == "fred" and "observations" not in data and "body" not in data:
        data["body"] = await _read_fred(data, ctx)
    # A relative fixtures folder names this package's own (tests/fixtures/feeds), as it did while
    # pure.py sat beside it and found the package first. pure.py now lives in Market Lab's mirror,
    # so the package resolves it here; a folder the package does not hold is left to pure.py.
    fixtures = str(data.get("fixtures") or "")
    if fixtures and not Path(fixtures).is_absolute():
        bundled = Path(__file__).resolve().parent / fixtures
        if bundled.is_dir():
            data["fixtures"] = str(bundled)
    return _load().series_fetch(data)
