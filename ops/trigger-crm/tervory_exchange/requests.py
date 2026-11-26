"""Commit the upstream view and its import receipt in the same CRM transaction."""

import hashlib
import json
from io import BytesIO
from uuid import UUID

from django.apps import apps
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.models.deletion import Collector, ProtectedError, RestrictedError
from django.http import JsonResponse

from .models import ImportWrite

IMPORT = "X-Tervory-Import"
PROTOCOL = "X-Tervory-Import-Protocol"
MODELS = {
    "accounts": "accounts.Account",
    "contacts": "contacts.Contact",
    "leads": "leads.Lead",
    "opportunities": "opportunity.Opportunity",
}
RELATIONS = {"account", "pipeline", "assigned_to", "teams", "contacts", "tags"}
SCALARS = set(
    """name first_name last_name organization email phone website industry number_of_employees
annual_revenue currency address_line city state postcode country description is_active source source_detail
source_ref title department do_not_call linkedin_url stage opportunity_type amount probability closed_on
lead_source salutation job_title first_name last_name company_name close_date last_contacted next_follow_up opportunity_amount rating status""".split()
)


class Conflict(ValueError):
    pass


def _snapshot(record, fields):
    result = {}
    for key in fields:
        if key not in SCALARS | RELATIONS:
            raise Conflict()
        field = record._meta.get_field(key)
        if field.many_to_many:
            result[key] = list(
                getattr(record, key).order_by("pk").values_list("pk", flat=True)
            )
        else:
            result[key] = getattr(record, field.attname)
    return json.loads(json.dumps(result, cls=DjangoJSONEncoder))


def _state(record):
    fields = [f.attname for f in record._meta.concrete_fields]
    values = {name: getattr(record, name) for name in fields}
    for field in record._meta.many_to_many:
        values[field.name] = list(
            getattr(record, field.name).order_by("pk").values_list("pk", flat=True)
        )
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, cls=DjangoJSONEncoder).encode()
    ).hexdigest()


def _only_record(record):
    collector = Collector(using=record._state.db)
    try:
        collector.collect([record])
    except (ProtectedError, RestrictedError) as error:
        raise Conflict() from error
    for model, objects in collector.data.items():
        if not model._meta.auto_created and any(item != record for item in objects):
            raise Conflict()
    if any(
        not qs.model._meta.auto_created and qs.exists() for qs in collector.fast_deletes
    ):
        raise Conflict()
    if any(
        any(group for group in groups) for groups in collector.field_updates.values()
    ):
        raise Conflict()


def _record(model, org, pk):
    record = model.objects.select_for_update().filter(org_id=org, pk=pk).first()
    if record is None:
        raise Conflict()
    return record


def _replace_body(request, data):
    raw = json.dumps(data).encode()
    request._body = raw
    request._stream = BytesIO(raw)
    request.META["CONTENT_LENGTH"] = str(len(raw))


def _ack(pk):
    return JsonResponse({"id": str(pk), "error": False})


def _apply(request, view, resource, pk, receipt, created):
    model = apps.get_model(MODELS[resource])
    data = json.loads(request.body)
    if not isinstance(data, dict) or not data or data.keys() - (RELATIONS | SCALARS):
        raise Conflict()
    if (request.method, bool(pk)) not in {("POST", False), ("PATCH", True)}:
        raise Conflict()
    if not created:
        if receipt.undone:
            raise Conflict()
        return _ack(receipt.record_id)
    match = {
        "accounts": ("name",),
        "contacts": ("email",),
        "leads": ("email",),
        "opportunities": ("pipeline", "name"),
    }[resource]
    if not pk and all(data.get(field) for field in match):
        lookup = {
            field + ("_id" if field == "pipeline" else "__iexact"): str(
                data[field]
            ).strip()
            for field in match
        }
        lock_key = json.dumps(
            [
                str(receipt.org_id),
                resource,
                [str(data[f]).strip().casefold() for f in match],
            ]
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [lock_key]
            )
        if model.objects.filter(org_id=receipt.org_id, **lookup).exists():
            raise Conflict()
    if pk:
        receipt.before = _snapshot(_record(model, receipt.org_id, pk), data)
    response = view(request)
    if not 200 <= response.status_code < 300:
        transaction.set_rollback(True)
        return response
    ack = json.loads(response.content)
    if ack.get("error") is not False:
        raise Conflict()
    receipt.record_id = pk or UUID(ack["id"])
    record = _record(model, receipt.org_id, receipt.record_id)
    receipt.after = _snapshot(record, data) if pk else _state(record)
    receipt.save()
    return _ack(receipt.record_id)


def _undo(request, view, resource, pk, receipt):
    if not pk or receipt.record_id != pk or receipt.resource != resource:
        raise Conflict()
    restore = receipt.before is not None
    if request.method != ("PATCH" if restore else "DELETE"):
        raise Conflict()
    if receipt.undone:
        return _ack(pk)
    model = apps.get_model(MODELS[resource])
    record = _record(model, receipt.org_id, pk)
    if (
        _snapshot(record, receipt.after) if restore else _state(record)
    ) != receipt.after:
        raise Conflict()
    if restore:
        _replace_body(request, receipt.before)
    else:
        _only_record(record)
    response = view(request)
    if not 200 <= response.status_code < 300:
        transaction.set_rollback(True)
        return response
    if json.loads(response.content).get("error") is not False:
        raise Conflict()
    if (
        restore
        and _snapshot(_record(model, receipt.org_id, pk), receipt.before)
        != receipt.before
    ):
        raise Conflict()
    receipt.undone = True
    receipt.save(update_fields=["undone"])
    return _ack(pk)


def import_request(request, org, view):
    """The outer binding middleware already verified the authenticated PAT organization."""
    try:
        parts = request.path.strip("/").split("/")
        if len(parts) not in (2, 3) or parts[0] != "api" or parts[1] not in MODELS:
            raise Conflict()
        resource = parts[1]
        pk = UUID(parts[2]) if len(parts) == 3 else None
        key = {
            "org_id": UUID(org),
            "tenant_id": UUID(request.headers["X-Tervory-Import-Tenant"]),
            "import_id": UUID(request.headers[IMPORT]),
            "row_number": int(request.headers["X-Tervory-Import-Row"]),
        }
        if key["row_number"] < 1:
            raise Conflict()
        action = request.headers["X-Tervory-Import-Action"]
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('tervory.import_tenant', %s, true)",
                    [str(key["tenant_id"])],
                )
            journal = ImportWrite.objects.select_for_update()
            if action == "undo":
                return _undo(request, view, resource, pk, journal.get(**key))
            if action != "apply":
                raise Conflict()
            digest = hashlib.sha256(
                json.dumps(
                    [request.method, resource, str(pk), json.loads(request.body)],
                    sort_keys=True,
                    allow_nan=False,
                ).encode()
            ).hexdigest()
            receipt, created = journal.get_or_create(
                **key, defaults={"resource": resource, "digest": digest}
            )
            if receipt.digest != digest:
                raise Conflict()
            return _apply(request, view, resource, pk, receipt, created)
    except (KeyError, ValueError, ImportWrite.DoesNotExist, OverflowError):
        return JsonResponse({"error": True}, status=409)
