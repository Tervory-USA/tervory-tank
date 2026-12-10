"""Best price per part in a setup, and the full build chain (founder, 9 Dec 2026: Rig finds
the best price available and builds the whole product, accessories included).

logic.setups keeps the shared, versioned Tank skill shape (Tank's rig.setups pure.py is
byte-identical to logic.py), so the best-value choice runs here, after it: for each role
the setup shows the lowest-priced active part of the same category that is approved to fit
the centre product. Ties go to the SKU so the same catalogue always gives the same setup.
Shop prices already come from the cheapest supplier (retailer.best_offer)."""
from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any

from rigbox.logic import _tiers, fitting_parts, money, public_product

# How far a chain may go below the centre product: centre -> rail -> rings -> sight.
CHAIN_DEPTH = 3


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
    fits = list(bundle.get("fits") or [])
    pool = [part for part, _fit in fitting_parts(centre, products, fits)]
    tiers = {str(t.get("tier") or "complete"): t.get("roles") for t in _tiers(centre, bundle.get("templates"))}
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
        add_chain(setup, centre, products, fits, tiers.get(str(setup.get("tier") or "complete")))
        amounts = [Decimal(str(p["product"]["price"]["amount"])) for p in setup["parts"]]
        setup["total"] = {**setup["total"], "amount": money(sum(amounts, Decimal("0")))}
    result["part_ids"] = [p["product"]["id"] for s in result["setups"] for p in s["parts"]]
    result["totals"] = [s["total"]["amount"] for s in result["setups"]]
    return result


def _role_categories(roles: Any) -> set[str] | None:
    if not roles:
        return None
    return {str(role.get("category") or role.get("role") or "") for role in roles if isinstance(role, dict)}


def add_chain(setup: dict[str, Any], centre: dict[str, Any], products: list[dict[str, Any]],
              fits: list[dict[str, Any]], roles: Any = None, depth: int = CHAIN_DEPTH) -> dict[str, Any]:
    """Add the parts that fit onto the parts already in the setup, not only onto the centre
    product: a sight on rings on a rail, a muzzle device on a barrel. A fit row whose target
    is another part (fits_sku or fits_family) is what links them, and its rule is checked
    against that part's attributes (thread, tube size). One part per category, best price
    first. A tier with template roles only gains the categories those roles name. Each
    added part records the part it mounts on (mounts_on), for the quote and the 3D view."""
    allowed = _role_categories(roles)
    by_id = {_sku(row): row for row in products}
    present = {str(part["product"].get("category") or "") for part in setup["parts"]}
    taken = {str(part["product"].get("id") or "") for part in setup["parts"]}
    frontier = [by_id[str(part["product"].get("id") or "")] for part in setup["parts"][1:]
                if str(part["product"].get("id") or "") in by_id]
    for _level in range(depth):
        following = []
        for parent in frontier:
            choices: dict[str, dict[str, Any]] = {}
            for part, _fit in fitting_parts(parent, products, fits):
                category = str(part.get("category") or "")
                if (_sku(part) in taken or _sku(part) == _sku(centre) or category in present
                        or (allowed is not None and category not in allowed)):
                    continue
                best = choices.get(category)
                if best is None or (_amount(part), _sku(part)) < (_amount(best), _sku(best)):
                    choices[category] = part
            for category in sorted(choices):
                part = choices[category]
                setup["parts"].append({"role": category, "product": public_product(part),
                                       "mounts_on": public_product(parent)["id"]})
                present.add(category)
                taken.add(_sku(part))
                following.append(part)
        if not following:
            break
        frontier = following
    return setup


def chain_options(setup: dict[str, Any], role: str, products: list[dict[str, Any]],
                  fits: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Swap choices for a part that mounts on another part: every active part of the same
    category approved to fit that parent. None when the role is not a chained part."""
    part = next((p for p in setup.get("parts") or [] if str(p.get("role") or "") == role and p.get("mounts_on")), None)
    if part is None:
        return None
    parent = next((row for row in products if _sku(row) == str(part["mounts_on"])), None)
    if parent is None:
        return []
    category = str(part["product"].get("category") or "")
    current = str(part["product"].get("id") or "")
    return [public_product(row) for row, _fit in fitting_parts(parent, products, fits)
            if str(row.get("category") or "") == category and _sku(row) != current]


def keep_chain(priced: dict[str, Any], original: dict[str, Any]) -> dict[str, Any]:
    """logic.reprice keeps only role and product; put back which part each chained part
    mounts on (matched by product id), so quotes and the 3D view keep the build tree."""
    mounts = {str(p["product"].get("id") or ""): str(p["mounts_on"])
              for p in original.get("parts") or [] if isinstance(p, dict) and p.get("mounts_on")
              and isinstance(p.get("product"), dict)}
    ids = {str(p["product"].get("id") or "") for p in priced.get("parts") or []}
    for part in priced.get("parts") or []:
        parent = mounts.get(str(part["product"].get("id") or ""))
        if parent and parent in ids:
            part["mounts_on"] = parent
    return priced


def quote_sections(setup: dict[str, Any]) -> dict[str, Any]:
    """The quote's two sections: the base product, then its accessories (founder, 9 Dec 2026:
    "the number plus accessories"). Each accessory says which part it mounts on. The two
    subtotals add up to the setup's total; nothing is priced again here."""
    parts = list(setup.get("parts") or [])
    if not parts:
        return {}
    currency = str((setup.get("total") or {}).get("currency") or parts[0]["product"]["price"]["currency"])
    base, rest = parts[0], parts[1:]
    accessories = []
    for part in rest:
        line = {"role": part.get("role", ""), "product": part["product"]}
        line["mounts_on"] = str(part.get("mounts_on") or base["product"]["id"])
        accessories.append(line)

    def subtotal(lines: list[dict[str, Any]]) -> dict[str, Any]:
        amount = sum((_amount(line["product"]) for line in lines), Decimal(0))
        return {"amount": money(amount), "currency": currency, "indicative": True}

    return {"base": {"role": base.get("role", ""), "product": base["product"], "subtotal": subtotal([base])},
            "accessories": {"lines": accessories, "subtotal": subtotal(accessories)},
            "total": subtotal(parts)}
