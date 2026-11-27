"""Product-owned interchange declarations and deterministic mapping."""

import json
import re
from dataclasses import dataclass
from typing import Callable

from fastapi import HTTPException


@dataclass(frozen=True)
class Kind:
    name: str
    fields: dict[str, str]
    required: frozenset[str]
    match: tuple[str, ...]
    personal: bool
    formats: frozenset[str]
    authorize: Callable
    records: Callable
    validate: Callable
    write: Callable
    aliases: dict[str, str]
    exact_fields: frozenset[str] = frozenset()
    validate_remote: Callable | None = None

    def values(self, source, mapping):
        row = {}
        for column, field in mapping.items():
            value = source.get(column)
            if value is None or value == "":
                continue
            field_type = self.fields[field]
            if field_type in {"array", "object"} and isinstance(value, str):
                value = json.loads(value)
            elif field_type == "integer" and isinstance(value, str):
                value = int(value)
            elif field_type == "boolean" and isinstance(value, str):
                normalized = value.strip().lower()
                if normalized not in {"true", "false", "1", "0"}:
                    raise ValueError(f"{field} must be a boolean")
                value = normalized in {"true", "1"}
            elif field_type == "string" and not isinstance(value, (list, dict)):
                value = str(value)
            row[field] = value
        missing = sorted(self.required - row.keys())
        if missing:
            raise ValueError("Missing fields: " + ", ".join(missing))
        self.validate(row)
        return row

    def key(self, row):
        values = [
            str(row[f]).strip() if row.get(f) is not None else "" for f in self.match
        ]
        values = [
            v if f in self.exact_fields else v.casefold()
            for f, v in zip(self.match, values, strict=True)
        ]
        if not all(values):
            raise ValueError("Missing match key: " + ", ".join(self.match))
        return json.dumps(values, ensure_ascii=False)


def normalized(name):
    return re.sub(r"[\W_]+", "", name.casefold())


def suggest(kind, sample):
    if not sample:
        return {}
    names = {normalized(f): f for f in kind.fields}
    names.update({normalized(k): v for k, v in kind.aliases.items()})
    columns = list(dict.fromkeys(k for row in sample for k in row))
    result = {}
    for column in columns:
        field = names.get(normalized(column))
        if field and field not in result.values():
            result[column] = field
    for column in columns:
        values = [str(row[column]) for row in sample if row.get(column)]
        if column in result or not values:
            continue
        for field, pattern in (
            ("email", r"[^@\s]+@[^@\s]+\.[^@\s]+"),
            ("website", r"https?://\S+"),
        ):
            if (
                field in kind.fields
                and field not in result.values()
                and all(re.fullmatch(pattern, v) for v in values)
            ):
                result[column] = field
    return result


def kinds():
    from exchange_base import registrations as base
    from exchange_crm import registrations as crm
    from exchange_rig import registrations as rig
    from exchange_tiger import registrations as tiger

    return {kind.name: kind for group in (crm, tiger, base, rig) for kind in group()}


def get_kind(name):
    try:
        return kinds()[name]
    except KeyError:
        raise HTTPException(404, "Unknown data kind") from None


async def access(actor, kind, mode):
    actor = await kind.authorize(actor, mode)
    if mode == "export" and kind.personal and not actor.tenant_admin:
        raise HTTPException(403, "Tenant admin required for personal data")
    return actor
