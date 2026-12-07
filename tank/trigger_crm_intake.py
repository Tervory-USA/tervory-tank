"""Server-to-server web-form intake: a site's own backend files a lead or quote in Trigger's CRM.

Each form is configured by the founder in TRIGGER_CRM_INTAKE_FORMS, for example
{"customnation-quote": {"tenant_id": "<uuid>", "key_env": "TRIGGER_CRM_INTAKE_KEY_CUSTOMNATION",
"source": "customnation.co.za", "kind": "quote"}}. The key lives only in the site's server settings and
in Tank's; it is never sent to a browser. The route can only create a lead in the CRM organisation the
tenant is already bound to (TRIGGER_CRM_TENANT_BINDINGS); it cannot read, edit or delete anything.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict, deque
from uuid import UUID

from command import Actor, key_matches
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

router = APIRouter(prefix="/v1/trigger/crm/intake", tags=["trigger-crm"])
FORM_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
KEY_ENV = re.compile(r"TRIGGER_CRM_INTAKE_KEY_[A-Z0-9_]{1,60}")
PER_MINUTE = 30
_recent: dict[str, deque] = defaultdict(deque)


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=200)
    qty: int = Field(ge=1, le=99)
    price_cents: int | None = Field(default=None, ge=0, le=10**11)
    currency: str = Field(default="", pattern=r"^([A-Z]{3})?$")


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    first_name: str = Field(min_length=1, max_length=255)
    last_name: str = Field(default="", max_length=255)
    email: str = Field(default="", max_length=254)
    phone: str = Field(default="", max_length=25)
    company_name: str = Field(default="", max_length=255)
    message: str = Field(default="", max_length=4000)
    ref: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9._:-]*$")
    submission_id: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9._:-]*$")
    lines: list[Line] = Field(default_factory=list, max_length=50)


def form(form_id: str) -> dict:
    """Returns the configured form, or refuses without saying which part is missing."""
    if not FORM_ID.fullmatch(form_id):
        raise HTTPException(404, "Form not found")
    try:
        forms = json.loads(os.environ.get("TRIGGER_CRM_INTAKE_FORMS", "") or "{}")
        item = forms.get(form_id) if isinstance(forms, dict) else None
        if item is None:
            raise HTTPException(404, "Form not found")
        if not isinstance(item, dict) or not set(item) <= {"tenant_id", "key_env", "source", "kind"}:
            raise ValueError
        if not KEY_ENV.fullmatch(str(item["key_env"])) or item.get("kind", "lead") not in {"lead", "quote"}:
            raise ValueError
        source = str(item.get("source") or form_id)
        if not 0 < len(source) <= 255:
            raise ValueError
        return {"tenant_id": UUID(str(item["tenant_id"])), "key_env": item["key_env"], "source": source,
                "kind": item.get("kind", "lead")}
    except (ValueError, TypeError, KeyError):
        raise HTTPException(503, "Form intake is not configured") from None


def admitted(form_id: str, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    window = _recent[form_id]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= PER_MINUTE:
        raise HTTPException(429, "Too many submissions; try again in a minute")
    window.append(now)


def money(cents: int, currency: str) -> str:
    return f"{currency + ' ' if currency else ''}{cents // 100:,}.{cents % 100:02d}"


def lead_data(config: dict, entry: Submission) -> dict:
    kind = config["kind"]
    who = " ".join(part for part in (entry.first_name, entry.last_name) if part)
    title = ("Quote request" if kind == "quote" else "Web enquiry") + f" from {who}"
    text = []
    if entry.message:
        text.append(entry.message)
    if entry.lines:
        text.append("Items:")
        total, currencies = 0, set()
        for line in entry.lines:
            label = f"{line.qty} x {line.name or line.sku} ({line.sku})"
            if line.price_cents is not None:
                label += f" at {money(line.price_cents, line.currency)} each"
                total += line.price_cents * line.qty
                currencies.add(line.currency)
            text.append("- " + label)
        if all(line.price_cents is not None for line in entry.lines) and len(currencies) == 1:
            text.append(f"Total as listed: {money(total, currencies.pop())}")
    if entry.ref:
        text.append(f"Reference: {entry.ref}")
    if entry.submission_id:
        text.append(f"Site submission: {entry.submission_id}")
    data = {"title": title[:255], "first_name": entry.first_name, "source": config["source"],
            "source_detail": kind, "description": "\n".join(text), "assigned_to": [], "contacts": [], "teams": []}
    for key in ("last_name", "email", "phone", "company_name"):
        if getattr(entry, key):
            data[key] = getattr(entry, key)
    if entry.ref:
        data["source_ref"] = entry.ref
    return data


@router.post("/{form_id}")
async def intake(form_id: str, request: Request):
    from trigger_crm import project, upstream, validate_data
    from trigger_routes import code_receipt
    config = form(form_id)
    presented = request.headers.get("authorization", "")
    expected = os.environ.get(config["key_env"], "")
    if not expected:
        raise HTTPException(503, "Form intake is not configured")
    if not presented.startswith("Bearer ") or not key_matches(presented[7:], expected):
        raise HTTPException(401, "Form key refused")
    admitted(form_id)
    raw = await request.body()
    if len(raw) > 32000:
        raise HTTPException(413, "Request too large")
    try:
        entry = Submission.model_validate(json.loads(raw))
        data = validate_data("leads", lead_data(config, entry))
    except (ValueError, TypeError, ValidationError):
        raise HTTPException(422, "Invalid form submission") from None
    actor = Actor(config["tenant_id"], f"intake:{form_id}", False)

    async def create_only(current: Actor) -> Actor:
        # The form key was checked above; this actor can only reach this single lead create.
        return current

    result = await upstream(actor, "leads", method="POST", data=data, _authorize=create_only)
    item = result.get("lead_obj", result.get("lead")) or {"id": result.get("id")}
    lead = project(item, "leads")
    ledger = await code_receipt(actor.tenant_id, "trigger.crm.intake", messages=[
        {"role": "user", "content": json.dumps({"form": form_id, "kind": config["kind"], "ref": entry.ref,
                                                "lines": len(entry.lines)})}], content=json.dumps({"id": lead["id"]}))
    return {"lead_id": lead["id"], "kind": config["kind"], "model_calls": 0, "cost_usd": 0, "ledger_id": str(ledger)}
