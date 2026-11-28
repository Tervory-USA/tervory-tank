"""Regulated product class and minimum age (founder, 26 Nov 2026).

Two optional catalogue fields for every store, whatever it sells:
``regulated_class`` (a class code from regulated_classes.json, or empty) and
``min_age`` (whole years, or empty). The class list is data only; this module
names no class. Values come from the store's own column or field name, never
from a product's name, category, description or attributes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

CLASSES_PATH = Path(__file__).with_name("regulated_classes.json")
MIN_AGE, MAX_AGE = 1, 120
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_AGE = re.compile(r"[0-9]{1,3}")
FIELDS = ("regulated_class", "min_age")


class RegulatedError(ValueError):
    """A regulated_class or min_age value was refused; the message names the field."""


def load_classes(path: Path = CLASSES_PATH) -> dict[str, dict[str, Any]]:
    """Read and check the class list: unique codes, known parents, no loops."""
    loaded = json.loads(path.read_text(encoding="utf-8"))
    entries = loaded.get("classes") if isinstance(loaded, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("The regulated class list is empty.")
    classes: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"code", "name", "parent"}:
            raise ValueError("Each regulated class needs code, name and parent.")
        code, name, parent = entry["code"], entry["name"], entry["parent"]
        if not isinstance(code, str) or not _CODE.fullmatch(code) or code in classes:
            raise ValueError("Regulated class codes must be unique lower-case codes.")
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ValueError("Each regulated class needs a name.")
        if parent is not None and not isinstance(parent, str):
            raise ValueError("A regulated class parent must be a code or null.")
        classes[code] = {"code": code, "name": name.strip(), "parent": parent}
    for code in classes:
        seen, current = set(), code
        while current is not None:
            if current in seen or current not in classes:
                raise ValueError("Regulated class parents must be listed codes without loops.")
            seen.add(current)
            current = classes[current]["parent"]
    return classes


CLASSES = load_classes()


def class_code(value: Any) -> str | None:
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return None
    if text not in CLASSES:
        raise RegulatedError("regulated_class must be empty or one of the listed class codes")
    return text


def age_years(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or (not isinstance(value, (int, str))):
        raise RegulatedError(f"min_age must be empty or whole years from {MIN_AGE} to {MAX_AGE}")
    text = str(value).strip()
    if not text:
        return None
    if not _AGE.fullmatch(text) or not MIN_AGE <= int(text) <= MAX_AGE:
        raise RegulatedError(f"min_age must be empty or whole years from {MIN_AGE} to {MAX_AGE}")
    return int(text)


def regulated_fields(values: dict[str, Any]) -> dict[str, Any]:
    """Read the two fields only when the source has the column.

    An absent column returns nothing, so a feed without it keeps the value the
    store set earlier. A present but empty column means an ordinary product.
    """
    result: dict[str, Any] = {}
    if "regulated_class" in values:
        result["regulated_class"] = class_code(values["regulated_class"])
    if "min_age" in values:
        result["min_age"] = age_years(values["min_age"])
    return result


def merged_regulated(existing: dict[str, Any] | None, row: dict[str, Any]) -> tuple[str | None, int | None]:
    """The values a product ends with after this write; absent fields keep the stored value."""
    before = existing or {}
    code = class_code(row["regulated_class"] if "regulated_class" in row else before.get("regulated_class"))
    age = age_years(row["min_age"] if "min_age" in row else before.get("min_age"))
    return code, age


def public_fields(row: dict[str, Any] | None) -> dict[str, Any]:
    """The pair as every read and cart line returns it: a code or None, whole years or None."""
    row = row or {}
    code = row.get("regulated_class")
    age = row.get("min_age")
    return {"regulated_class": code if isinstance(code, str) and code else None,
            "min_age": age if isinstance(age, int) and not isinstance(age, bool) else None}


def strictest_age(lines: list[dict[str, Any]]) -> int | None:
    """A cart or order's minimum age is the highest minimum age among its lines."""
    ages = [line["min_age"] for line in lines if public_fields(line)["min_age"] is not None]
    return max(ages) if ages else None
