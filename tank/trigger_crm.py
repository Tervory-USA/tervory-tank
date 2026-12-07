"""Tenant-bound CRM corridor: fixed endpoints, explicit tenant binding, no raw proxy."""
from __future__ import annotations

import json
import os
import re
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from command import Actor, TriggerCRMWriteArgs as CRMWriteArgs, authorized_actor, identity, require_tool
from fastapi import APIRouter, Depends, HTTPException, Request
from jsonschema import Draft4Validator, FormatChecker
from trigger_crm_schema import ROOTS, SCHEMAS, Resource

router = APIRouter(prefix="/v1/trigger/crm", tags=["trigger-crm"])
PATHS = {
    "leads": "/api/leads/", "contacts": "/api/contacts/",
    "estimates": "/api/invoices/estimates/", "invoices": "/api/invoices/",
    "companies": "/api/accounts/", "opportunities": "/api/opportunities/",
}
DETAIL_KEYS = {
    "leads": "lead_obj", "contacts": "contact_obj", "estimates": "estimate",
    "invoices": "invoice", "companies": "account_obj", "opportunities": "opportunity_obj",
}
FIELDS = frozenset({"id", "title", "first_name", "last_name", "email", "phone", "status", "source",
                    "organization", "company_name", "city", "state", "country", "description", "created_at",
                    "estimate_number", "client_name", "account_name", "contact_name", "issue_date", "expiry_date",
                    "total_amount", "currency", "is_expired", "introduction", "notes", "terms",
                    "invoice_number", "invoice_title", "due_date", "amount_due", "amount_paid", "is_overdue",
                    "reminder_enabled", "reminder_days_before", "reminder_days_after", "reminder_frequency",
                    "last_reminder_sent", "reminder_count", "account", "contact"})
# Approved CRM field register (PR #642); credentials and public invoice links are excluded.
FIELDS = FIELDS | {"payments"} | frozenset(['accepted_at', 'accepted_by_email', 'accepted_by_name', 'accepted_user_agent', 'account', 'address_line', 'amount_due', 'amount_paid', 'assigned_to', 'billing_address_line', 'billing_city', 'billing_country', 'billing_period', 'billing_postcode', 'billing_state', 'city', 'client_address_line', 'client_city', 'client_country', 'client_email', 'client_name', 'client_phone', 'client_postcode', 'client_state', 'close_date', 'company_name', 'contact', 'contacts', 'converted_to_invoice', 'country', 'created_at', 'created_by', 'currency', 'custom_fields', 'declined_at', 'department', 'deposit_invoice', 'deposit_percent', 'description', 'details', 'discount_amount', 'discount_type', 'discount_value', 'do_not_call', 'due_date', 'email', 'estimate_number', 'expiry_date', 'external_id', 'external_source', 'first_name', 'first_response_at', 'first_response_by', 'first_response_by_details', 'industry', 'introduction', 'invoice_number', 'invoice_title', 'is_active', 'is_expired', 'is_overdue', 'is_unanswered', 'issue_date', 'job_title', 'last_contacted', 'last_enquiry_at', 'last_name', 'last_outbound_at', 'last_reminder_sent', 'line_items', 'linked_accounts', 'linkedin_url', 'next_follow_up', 'notes', 'opportunity', 'opportunity_amount', 'organization', 'paid_at', 'payment_terms', 'phone', 'phone_e164', 'po_number', 'postcode', 'probability', 'project', 'project_billing_type', 'rating', 'reminder_count', 'reminder_days_after', 'reminder_days_before', 'reminder_enabled', 'reminder_frequency', 'salutation', 'sent_at', 'shipping_amount', 'source', 'source_detail', 'source_ref', 'stage', 'start_project', 'state', 'status', 'subtotal', 'tags', 'tax_amount', 'tax_rate', 'teams', 'template', 'terms', 'title', 'total_amount', 'updated_at', 'updated_by', 'viewed_at', 'waiting_since', 'website'])
ACTION_SUFFIXES = frozenset({"send/", "payments/", "convert/", "cancel/"})
STATUSES = {"assigned", "closed", "converted", "in process", "recycled"}


def validate_data(resource: str, data: dict, update: bool = False) -> dict:
    schema = dict(SCHEMAS[ROOTS[resource]])
    schema["components"] = {"schemas": SCHEMAS}
    if not data or list(Draft4Validator(schema, format_checker=FormatChecker()).iter_errors(data)):
        raise ValueError("Invalid CRM data")
    return data


async def authority(actor: Actor, tool: str = "trigger.crm.write") -> Actor:
    actor = await authorized_actor(actor)
    # Preserve the actor-bound, durably confirmed Base list capability.
    from trigger_commands import CONFIRMED, confirmation
    bound = CONFIRMED.get()
    if bound and bound[3] == "base.list.to_crm":
        require_tool(actor, "base.list.to_crm")
        confirmation(actor, "base.list.to_crm", bound[4])
        return actor
    if not (actor.founder or actor.tenant_admin):
        raise HTTPException(403, "This tool is not available to this user")
    require_tool(actor, tool)
    return actor


def binding(actor: Actor) -> tuple[str, str, str]:
    """Configuration is founder-supplied. No Trigger sign-in/BottleCRM org identity is inferred."""
    missing = [name for name in ("TRIGGER_CRM_URL", "TRIGGER_CRM_TENANT_BINDINGS") if not os.environ.get(name)]
    if missing:
        raise HTTPException(503, {"missing_settings": missing})
    try:
        bindings = json.loads(os.environ.get("TRIGGER_CRM_TENANT_BINDINGS", "{}"))
        if not isinstance(bindings, dict):
            raise TypeError
        names, orgs, tokens = set(), set(), set()
        for tenant, item in bindings.items():
            UUID(tenant)
            if not isinstance(item, dict) or set(item) != {"token_env", "organization_id"}:
                raise ValueError
            name, org = item["token_env"], str(UUID(item["organization_id"]))
            if not isinstance(name, str) or not re.fullmatch(r"TRIGGER_CRM_PAT_[A-Z0-9_]{1,60}", name):
                raise ValueError
            token = os.environ.get(name, "")
            if not token:
                raise HTTPException(503, {"missing_settings": [name]})
            # Duplicate credentials/orgs could accidentally bind two tenants to one CRM org.
            if not token or len(token) > 4096 or not token.isascii() or any(c.isspace() for c in token) or name in names or org in orgs or token in tokens:
                raise ValueError
            names.add(name)
            orgs.add(org)
            tokens.add(token)
        selected = bindings[str(actor.tenant_id)]
        token = os.environ[selected["token_env"]]
        url = os.environ.get("TRIGGER_CRM_URL", "").rstrip("/")
        parsed = urlsplit(url)
        if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
            raise ValueError
        if not ((parsed.scheme == "https" and parsed.netloc == "crm.tervory.com") or
                (parsed.scheme == "http" and parsed.netloc == "trigger-crm-backend:8000")):
            raise ValueError
        return url, token, str(UUID(selected["organization_id"]))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(503, "CRM is not configured for this tenant") from None


async def upstream(actor: Actor, resource: Resource, *, record_id: UUID | None = None,
                   method: str = "GET", data: dict | None = None, params: dict | None = None,
                   _authorize=None, import_headers=None, require_import_protocol=False, suffix: str = "") -> dict:
    url, token, organization = binding(actor)
    if method != "GET":
        # An old/unmodified CRM must fail before any write, not after a side effect.
        await upstream(actor, resource, params={"offset": 0, "limit": 1},
                       require_import_protocol=bool(import_headers))
        actor = await (_authorize or authority)(actor)
    if suffix and (not record_id or suffix not in ACTION_SUFFIXES):
        raise HTTPException(422, "Invalid CRM request")
    path = PATHS[resource] + (f"{record_id}/" if record_id else "") + suffix
    try:
        async with (
            httpx.AsyncClient(timeout=httpx.Timeout(20), follow_redirects=False, trust_env=False) as client,
            client.stream(method, url + path, headers={"Authorization": "Bearer " + token,
                                                             "X-Tervory-CRM-Organization": organization, **(import_headers or {})},
                          params=params, json=data) as response,
        ):
            if import_headers and response.status_code == 409:
                raise HTTPException(409, "Import record conflict")
            if response.status_code == 404:
                raise HTTPException(404, "CRM record unavailable")
            if response.status_code in {401, 403}:
                raise HTTPException(503, "CRM access is not configured")
            if not 200 <= response.status_code < 300:
                raise HTTPException(502, "CRM could not complete the request")
            try:
                attested = str(UUID(response.headers.get("X-Tervory-CRM-Organization", "")))
            except (ValueError, TypeError):
                raise HTTPException(502, "CRM organization binding is unavailable") from None
            if attested != organization:
                raise HTTPException(502, "CRM organization binding refused")
            if (require_import_protocol or import_headers) and response.headers.get("X-Tervory-Import-Protocol") != "1":
                raise HTTPException(503, "CRM import protocol is unavailable")
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > 2_000_000:
                    raise HTTPException(502, "CRM response exceeds the limit")
        result = json.loads(content)
        if not isinstance(result, dict) or result.get("error") is True:
            raise ValueError
        return result
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "CRM is unavailable") from None


def project(item: dict, resource: Resource | None = None) -> dict:
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        raise HTTPException(502, "Invalid CRM response")
    try:
        UUID(item["id"])
    except ValueError:
        raise HTTPException(502, "Invalid CRM response") from None
    fields = FIELDS
    if resource in {"companies", "opportunities"}:
        fields = fields | SCHEMAS[ROOTS[resource]]["properties"].keys()
    return {key: projected({k: v for k, v in value.items() if k in {'id', 'name', 'first_name', 'last_name'}}
                           if key in {'created_by', 'updated_by', 'first_response_by', 'first_response_by_details'} and isinstance(value, dict)
                           else value) for key, value in item.items() if key in fields}


def projected(value, depth=0):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value[:20000] if isinstance(value, str) else value
    if depth >= 4:
        return None
    if isinstance(value, list):
        return [projected(item, depth+1) for item in value[:200]]
    if isinstance(value, dict):
        safe = {'id', 'name', 'title', 'first_name', 'last_name', 'email', 'phone', 'company_name',
                'description', 'quantity', 'unit_price', 'price', 'amount', 'total', 'subtotal',
                'product_name', 'payment_date', 'payment_method', 'reference_number',
                'tax_rate', 'tax_amount', 'discount', 'currency', 'product', 'sku', 'value', 'label'}
        return {key: projected(item, depth+1) for key, item in value.items() if key in safe}
    return None


@router.get("/{resource}")
async def listing(resource: Resource, request: Request, actor: Annotated[Actor, Depends(identity)]):
    from trigger_routes import code_receipt
    actor = await authority(actor, "trigger.crm.list")
    query = dict(request.query_params)
    allowed = {"page"} | ({"name"} if resource == "contacts" else {"title", "status"} if resource == "leads" else set())
    if set(query) - allowed or len(request.query_params.multi_items()) != len(query):
        raise HTTPException(422, "Invalid CRM query")
    try:
        page = int(query.get("page", "1"))
        if not 1 <= page <= 10000 or any(len(v) > 255 for v in query.values()):
            raise ValueError
        if "status" in query and query["status"] not in STATUSES:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Invalid CRM query") from None
    # Pinned BottleCRM views use DRF LimitOffsetPagination, not a page parameter.
    params = {key: value for key, value in query.items() if key != "page"}
    rows, count = await list_page(actor, resource, {**params, "offset": (page - 1) * 10, "limit": 10})
    return {"resource": resource, "items": [project(item, resource) for item in rows], "page": page,
            "count": count if type(count) is int and count >= 0 else None,
            "model_calls": 0, "cost_usd": 0,
            "ledger_id": str(await code_receipt(actor.tenant_id, "trigger.crm.list", messages=[{"role":"user","content":json.dumps({"resource":resource,"query":params},default=str)}], content=json.dumps([project(item) for item in rows],default=str)))}


async def list_page(actor, resource, params):
    raw = await upstream(actor, resource, params=params)
    if resource in {"leads", "companies"}:
        if resource == "leads":
            parts = (("open_leads", "open_leads", "leads_count"),
                     ("close_leads", "close_leads", "leads_count"))
        else:
            parts = (("active_accounts", "open_accounts", "open_accounts_count"),
                     ("closed_accounts", "close_accounts", "close_accounts_count"))
        rows, counts = [], []
        for group_key, items_key, count_key in parts:
            group = raw.get(group_key)
            if not isinstance(group, dict) or not isinstance(group.get(items_key), list):
                raise HTTPException(502, "Invalid CRM response")
            rows.extend(group[items_key])
            counts.append(group.get(count_key))
        count = sum(counts) if all(type(n) is int and n >= 0 for n in counts) else None
    elif resource == "opportunities":
        rows, count = raw.get("opportunities"), raw.get("opportunities_count")
    else:
        rows = raw.get("results", raw.get("contact_obj_list"))
        count = raw.get("count")
    if not isinstance(rows, list) or len(rows) > 1000:
        raise HTTPException(502, "Invalid CRM response")
    return rows, count


@router.get("/{resource}/{record_id}")
async def detail(resource: Resource, record_id: UUID, actor: Annotated[Actor, Depends(identity)]):
    from trigger_routes import code_receipt
    actor = await authority(actor, "trigger.crm.get")
    raw = await upstream(actor, resource, record_id=record_id)
    key = DETAIL_KEYS[resource]
    item = project(raw.get(key), resource)
    return {"resource": resource, "record_id": str(record_id), "item": item,
            "model_calls": 0, "cost_usd": 0,
            "ledger_id": str(await code_receipt(actor.tenant_id, "trigger.crm.get", messages=[{"role":"user","content":json.dumps({"resource":resource,"record_id":str(record_id)})}], content=json.dumps(item,default=str)))}


@router.post("/write")
async def write(request: Request, actor: Annotated[Actor, Depends(identity)]):
    from trigger_commands import confirmation
    actor = await authority(actor)
    raw = await request.body()
    if len(raw) > 32000:
        raise HTTPException(413, "Request too large")
    try:
        body = json.loads(raw)
        if body.pop("tenant_id", str(actor.tenant_id)) != str(actor.tenant_id):
            raise HTTPException(403, "Tenant mismatch")
        args = CRMWriteArgs.model_validate(body)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "Invalid CRM request") from None
    canonical = args.model_dump(mode="json", exclude_none=True)
    confirmation(actor, "trigger.crm.write", canonical)
    return await apply_write(actor, args)


async def apply_write(actor: Actor, args: CRMWriteArgs) -> dict:
    """Execute a validated mutation after its route or durable job obtained Confirm."""
    from trigger_routes import code_receipt
    method = "PUT" if args.record_id else "POST"
    options = {}
    if args.import_id is not None:
        options["import_headers"] = {
            "X-Tervory-Import": str(args.import_id), "X-Tervory-Import-Row": str(args.row_number),
            "X-Tervory-Import-Tenant": str(actor.tenant_id),
            "X-Tervory-Import-Action": "undo" if args.undo else "apply",
        }
        if args.record_id:
            method = "DELETE" if args.undo == "delete" else "PATCH"
    result = await upstream(actor, args.resource, record_id=args.record_id, method=method, data=args.data, **options)
    key = DETAIL_KEYS[args.resource]
    item = result.get(key, result.get(key.removesuffix("_obj")))
    if item is None:
        item = {"id": result.get("id", str(args.record_id) if args.record_id else None)}
    return {"resource": args.resource, "item": project(item, args.resource), "model_calls": 0, "cost_usd": 0,
            "ledger_id": str(await code_receipt(actor.tenant_id, "trigger.crm.write", messages=[{"role":"user","content":json.dumps(args.model_dump(mode="json", exclude_none=True),default=str)}], content=json.dumps(project(item),default=str)))}


async def confirmed_bot_lead(actor: Actor, draft_id: UUID, data: dict, arguments: dict) -> dict:
    """Narrow bot create-only capability; generic CRM access requires a founder or tenant admin."""
    from trigger_commands import confirmation

    async def authorize(current):
        current = await authorized_actor(current)
        if not (current.founder or current.tenant_admin):
            raise HTTPException(403, "This tool is not available to this user")
        require_tool(current, "trigger.bot.lead.confirm")
        confirmation(current, "trigger.bot.lead.confirm", arguments)
        import hashlib
        expected = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if arguments.get("draft_id") != str(draft_id) or arguments.get("expected_digest") != expected:
            raise HTTPException(409, "Confirmed action required")
        return current

    actor = await authorize(actor)
    validate_data("leads", data)
    # binding() and authenticated organization preflight happen before any POST.
    return await upstream(actor, "leads", method="POST", data=data, _authorize=authorize)


def customer_binding(tenant: UUID, user_id: str) -> tuple[str, str, str]:
    if os.environ.get("TRIGGER_CUSTOMER_CRM_ENABLED") != "1":
        raise HTTPException(503, "Customer CRM not configured")
    return binding(Actor(tenant, user_id, False))


async def sync_customer_contact(tenant: UUID, user_id: str, claims: dict):
    """Only the consent handler calls this tenant-bound, fixed-field upsert."""
    url, token, org = customer_binding(tenant, user_id)
    profile = {key: claims.get(source, "") for key, source in
               (("first_name", "given_name"), ("last_name", "family_name"))}
    if claims.get("email_verified") is True and claims.get("email"):
        profile["email"] = claims["email"]
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
            response = await client.put(url + "/api/contacts/customer-signin/", json={
                "user_id": user_id, **profile}, headers={
                    "Authorization": "Bearer " + token, "X-Tervory-CRM-Organization": org})
        if response.status_code != 200 or response.headers.get("X-Tervory-CRM-Organization") != org:
            raise HTTPException(502, "Customer contact unavailable")
    except httpx.HTTPError:
        raise HTTPException(503, "CRM is unavailable") from None


@router.post("/action")
async def action(request: Request, actor: Annotated[Actor, Depends(identity)]):
    """Send, record a payment, convert or delete one record, after its confirmed card."""
    from trigger_commands import confirmation
    from trigger_crm_action_contract import CRMAction
    actor = await authority(actor, "trigger.crm.action")
    raw = await request.body()
    if len(raw) > 32000:
        raise HTTPException(413, "Request too large")
    try:
        body = json.loads(raw)
        if body.pop("tenant_id", str(actor.tenant_id)) != str(actor.tenant_id):
            raise HTTPException(403, "Tenant mismatch")
        args = CRMAction.model_validate(body)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "Invalid CRM request") from None
    confirmation(actor, "trigger.crm.action", args.model_dump(mode="json", exclude_none=True))
    return await apply_action(actor, args)


async def apply_action(actor: Actor, args) -> dict:
    from trigger_crm_action_contract import upstream_call
    from trigger_routes import code_receipt
    method, suffix = upstream_call(args)
    data = args.payment.model_dump(mode="json") if args.payment else None

    async def again(current):
        return await authority(current, "trigger.crm.action")
    result = await upstream(actor, args.resource, record_id=args.record_id, method=method, data=data,
                            suffix=suffix, _authorize=again)
    outcome = {"": "deleted", "cancel/": "cancelled", "send/": "sent", "payments/": "payment_recorded",
               "convert/": "converted"}[suffix]
    reply = {"resource": args.resource, "record_id": str(args.record_id), "action": args.action, "outcome": outcome,
             "model_calls": 0, "cost_usd": 0}
    # The upstream change already happened: an odd reply body never turns it into an error.
    if suffix in {"convert/", "payments/", "cancel/"} and isinstance(result.get("invoice", result), dict):
        try:
            reply["invoice"] = project(result.get("invoice", result), "invoices")
        except HTTPException:
            pass
    reply["ledger_id"] = str(await code_receipt(actor.tenant_id, "trigger.crm.action",
        messages=[{"role": "user", "content": json.dumps(args.model_dump(mode="json", exclude_none=True), default=str)}],
        content=json.dumps({k: v for k, v in reply.items() if k != "ledger_id"}, default=str)))
    return reply
