from functools import partial

from exchange_registry import Kind
from trigger_crm import CRMWriteArgs, apply_write, authority, project, validate_data
from trigger_crm_schema import ROOTS, SCHEMAS


def field_type(schema):
    for item in schema.get("anyOf", schema.get("oneOf", [schema])):
        if item.get("type") in {"integer", "boolean", "object", "array"}:
            return item["type"]
    return "string"


async def authorized(actor, mode):
    return await authority(
        actor, "trigger.crm.list" if mode == "export" else "trigger.crm.write"
    )


async def records(resource, actor):
    from trigger_crm import list_page

    offset = 0
    while True:
        rows, _ = await list_page(actor, resource, {"offset": offset, "limit": 100})
        if not rows:
            return
        for row in rows:
            record = project(row, resource)
            for field in ("account", "pipeline", "stage"):
                if isinstance(record.get(field), dict):
                    record[field] = record[field]["id"]
            for field in ("teams", "assigned_to", "contacts", "tags"):
                if isinstance(record.get(field), list):
                    record[field] = [
                        v["id"] if isinstance(v, dict) else v for v in record[field]
                    ]
            yield record
        offset += 100


async def write(resource, actor, import_id, row_number, entry, undo):
    operation = entry["operation"]
    args = CRMWriteArgs(
        resource=resource,
        import_id=import_id,
        row_number=row_number,
        record_id=entry["record_id"],
        data=None if undo else entry["values"],
        undo=("delete" if operation == "new" else "restore") if undo else None,
    )
    # The worker's locked row is the immutable operation accepted at Confirm.
    return (await apply_write(actor, args))["item"]["id"]


def registrations():
    for resource, match, aliases in (
        (
            "contacts",
            ("email",),
            {
                "given name": "first_name",
                "surname": "last_name",
                "email address": "email",
            },
        ),
        ("leads", ("email",), {"email address": "email", "company": "company_name"}),
        ("companies", ("name",), {"company": "name", "company name": "name"}),
        ("opportunities", ("pipeline", "name"), {"opportunity name": "name"}),
    ):
        schema = SCHEMAS[ROOTS[resource]]
        fields = {key: field_type(value) for key, value in schema["properties"].items()}
        yield Kind(
            resource,
            fields,
            frozenset(schema["required"]),
            match,
            True,
            frozenset(
                ("csv", "json", "xlsx", "vcf")
                if resource == "contacts"
                else ("csv", "json", "xlsx")
            ),
            authorized,
            partial(records, resource),
            partial(validate_data, resource),
            partial(write, resource),
            aliases,
        )
