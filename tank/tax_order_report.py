"""Validate the tax order wire format before persisting or logging anything."""
from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

_codes = json.loads((Path(__file__).with_name("tax_data") / "iso_codes.json").read_text())
COUNTRIES = frozenset(_codes["countries"].split())
CURRENCIES = frozenset(_codes["currencies"].split())


def decimal_string(value: object) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("expected decimal string")
    return Decimal(value)


def exact_quantity(value: object) -> Decimal:
    if type(value) not in (int, Decimal):
        raise ValueError("expected JSON number")
    return Decimal(value)


def utc_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:[Zz]|\+00:00)", value
    ):
        raise ValueError("expected RFC3339 UTC timestamp")
    return datetime.fromisoformat(value.upper())


def country_code(value: str) -> str:
    if value not in COUNTRIES:
        raise ValueError("unknown country")
    return value


def currency_code(value: str) -> str:
    if value not in CURRENCIES:
        raise ValueError("unknown currency")
    return value


Amount = Annotated[Decimal, BeforeValidator(decimal_string)]
Quantity = Annotated[Decimal, BeforeValidator(exact_quantity)]
Identifier = Annotated[str, Field(min_length=1)]


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False)


class Destination(Fields):
    country: Annotated[str, AfterValidator(country_code)]
    state: str | None
    county: str | None
    city: str | None
    postal_code: str | None


class Charge(Fields):
    net_amount: Amount
    tax_charged: Amount


class Fee(Charge):
    name: str


class TaxLine(Fields):
    name: str
    rate: Amount | None
    amount: Amount


class OrderLine(Charge):
    line_id: Identifier
    sku: str | None
    catalogue_id: Identifier
    regulated_class: str | None
    quantity: Quantity
    tax_lines: list[TaxLine]


class OrderReport(Fields):
    kind: Literal["sale", "refund", "cancel"]
    order_id: Identifier
    store_platform: Identifier
    paid_at: Annotated[datetime, BeforeValidator(utc_timestamp)]
    currency: Annotated[str, AfterValidator(currency_code)]
    ship_to: Destination
    lines: list[OrderLine]
    shipping: Charge
    fees: list[Fee]
    tax_total: Amount
    order_total: Amount
    idempotency_key: Identifier


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("duplicate field")
        fields[key] = value
    return fields


def reject_constant(_: str) -> None:
    raise ValueError("invalid JSON number")


def parse_report(raw: bytes) -> OrderReport:
    try:
        data = json.loads(raw.decode("utf-8"), parse_float=Decimal, parse_constant=reject_constant,
                          object_pairs_hook=unique_fields)
        return OrderReport.model_validate(data)
    except (ValueError, RecursionError):
        # Neither the field name nor its value is safe to echo to an API client or log.
        pass
    raise ValueError("invalid tax order report")
