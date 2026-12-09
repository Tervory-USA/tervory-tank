"""Best price per part in a setup (founder, 9 Dec 2026: Rig finds the best price available).

logic.setups keeps the shared, versioned Tank skill shape (Tank's rig.setups pure.py is
byte-identical to logic.py), so the best-value choice runs here, after it: for each role
the setup shows the lowest-priced active part of the same category that is approved to fit
the centre product. Ties go to the SKU so the same catalogue always gives the same setup.
Shop prices already come from the cheapest supplier (retailer.best_offer)."""
from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any

from rigbox.logic import fitting_parts, money, public_product


def _amount(product: dict[str, Any]) -> Decimal:
    price = product.get("price")
    raw = price.get("amount") if isinstance(price, dict) else price
    try:
        value = Decimal(str(raw))
    except (ArithmeticError, TypeError, ValueError):
        return Decimal("Infinity")
    return value if value.is_finite() and value >= 0 else Decimal("Infinity")


def _sku(row: dict[str, Any]) -> str:
    return str(row.get("sku") or row.get("id") or "")


def best_value(built: dict[str, Any], bundle: dict[str, Any], product_id: str) -> dict[str, Any]:
    products = [row for row in bundle.get("products") or [] if row.get("active", True) is not False]
    centre = next((row for row in products if _sku(row) == str(product_id)), None)
    if centre is None or not built.get("setups"):
        return built
    pool = [part for part, _fit in fitting_parts(centre, products, list(bundle.get("fits") or []))]
    result = copy.deepcopy(built)
    for setup in result["setups"]:
        for part in setup["parts"][1:]:
            current = part["product"]
            same = [row for row in pool if str(row.get("category") or "") == str(current.get("category") or "")]
            if not same:
                continue
            cheapest = min(same, key=lambda row: (_amount(row), _sku(row)))
            chosen = public_product(cheapest)
            if chosen["id"] != str(current.get("id") or "") and _amount(chosen) < _amount(current):
                part["product"] = chosen
        amounts = [Decimal(str(p["product"]["price"]["amount"])) for p in setup["parts"]]
        setup["total"] = {**setup["total"], "amount": money(sum(amounts, Decimal("0")))}
    result["part_ids"] = [p["product"]["id"] for s in result["setups"] for p in s["parts"]]
    result["totals"] = [s["total"]["amount"] for s in result["setups"]]
    return result
