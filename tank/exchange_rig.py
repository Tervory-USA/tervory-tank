"""Rig catalogue and product views share its authenticated retailer importer."""

from decimal import Decimal, InvalidOperation

from access import permit_feed, rig_request
from command import authorized_actor
from exchange_registry import Kind

FIELDS = dict.fromkeys(
    (
        "sku",
        "name",
        "brand",
        "category",
        "price",
        "currency",
        "image_url",
        "url",
        "family",
        "gtin",
    ),
    "string",
)
FIELDS["active"] = "boolean"
REQUIRED = frozenset(
    ("sku", "name", "brand", "category", "price", "currency", "image_url", "active")
)


async def authorize(actor, mode):
    actor = await authorized_actor(actor)
    permit_feed(actor, "rig", "shopify")
    return actor


def validate(row):
    try:
        price = Decimal(row["price"])
        if not price.is_finite() or price < 0:
            raise ValueError("Invalid catalogue price")
    except InvalidOperation:
        raise ValueError("Invalid catalogue price") from None
    if not all(str(row[f]).strip() for f in REQUIRED) or len(row["currency"]) != 3:
        raise ValueError("Invalid product fields")


async def validate_remote(actor, row):
    await rig_request(actor, "exchange-validate", row)


async def records(actor):
    after = None
    while rows := (await rig_request(actor, "exchange-page", {"after": after}))[
        "records"
    ]:
        for row in rows:
            yield row
        after = rows[-1]["sku"]


async def write(actor, job, number, entry, undo):
    data = {
        "import_id": str(job),
        "row_number": number,
        "record_id": entry["record_id"],
        "undo": undo,
        "values": None if undo else entry["values"],
    }
    return (await rig_request(actor, "exchange-row", data))["id"]


def registrations():
    for name in ("products", "catalogue"):
        yield Kind(
            name,
            FIELDS,
            REQUIRED,
            ("sku",),
            False,
            frozenset({"csv", "json", "xlsx"}),
            authorize,
            records,
            validate,
            write,
            {"product name": "name", "upc": "gtin"},
            frozenset({"sku"}),
            validate_remote,
        )
