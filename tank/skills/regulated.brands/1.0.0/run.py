"""regulated.brands: the Zin.Zan switch for a brand's own dealer, age and state checkout steps."""

from __future__ import annotations

from typing import Any

ROUTE = "PUT /v1/zinzan/admin/skills/regulated-brands"


async def run(payload: dict, ctx: Any) -> dict:
    payload = dict(payload or {})
    enabled = payload.get("enabled")
    if type(enabled) is not bool:
        return {"zinzan": None, "steps": [], "issues": ["enabled_required"]}
    if not enabled:
        return {"zinzan": {"route": ROUTE, "body": {"enabled": False}}, "steps": [], "issues": []}
    age = payload.get("minimum_age", 18)
    if type(age) is not int or age not in (18, 21):
        return {"zinzan": None, "steps": [], "issues": ["minimum_age_18_or_21"]}
    return {
        "zinzan": {"route": ROUTE, "body": {"enabled": True, "minimum_age": age}},
        "steps": ["dealer", "age", "state"],
        "issues": [],
    }
