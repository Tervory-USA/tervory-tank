"""Private landed-cost calculations. Only the final shop amount is public."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
import re

EU_COUNTRIES = frozenset("AT BE BG HR CY CZ DE DK EE ES FI FR GR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())


def currency(value: Any) -> str:
    code = str(value).upper()
    if not re.fullmatch("[A-Z]{3}", code):
        raise ValueError("Use a three-letter currency code.")
    return code


def region(country: str) -> str:
    return "EU" if country in EU_COUNTRIES else country


def supplier_key(row: dict) -> str:
    return ":".join((row["provider"], row["site"], row.get("feed_id", "")))


def resolved_rule(settings: dict | None, row: dict) -> dict:
    if settings is None:
        raise ValueError("Set a private price rule first.")
    scopes = settings.get("scopes", {})
    country = row.get("country", "US")
    rule = (scopes.get("supplier:" + supplier_key(row)) or scopes.get("region:" + country)
            or scopes.get("region:" + region(country)))
    return rule or settings


def selling_price(amount: Any, rate: Any) -> Decimal:
    fx = number(rate, maximum="1000000")
    if not fx:
        raise ValueError("A founder-set exchange rate is required.")
    value = number(amount)
    return value if fx == 1 else number(value * fx, maximum="1000000000000").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def number(value: Any, *, maximum: str = "1000000000") -> Decimal:
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > Decimal(maximum):
            raise ValueError()
        return result
    except (ValueError, InvalidOperation, TypeError):
        raise ValueError("Enter a finite, non-negative amount within the allowed range.") from None


# Landed-cost formula (Custom Nation, founder 7 Dec 2026). The import duty and the luxury duty are
# each a percentage of the supplier cost price (not stacked); cost plus both is the ex-VAT total.
# Customs VAT is then charged on that ex-VAT total. Freight and clearance is a percentage of the
# landed cost. The selling price is landed total x (1 + markup) x (1 + selling VAT), converted at
# the founder-set rate. The selling price includes VAT, as customs VAT is a cost of landing.
LANDED_FIELDS = ("duty_percent", "luxury_percent", "vat_percent", "freight_percent", "markup_percent",
                 "selling_vat_percent")
CUSTOM_NATION = {
    # US and Canada: 15% import duty, 9% luxury duty, 15% VAT, 3.5% freight and clearance.
    "US": {"formula": "landed", "duty_percent": "15", "luxury_percent": "9", "vat_percent": "15",
           "freight_percent": "3.5", "markup_percent": "40", "selling_vat_percent": "15"},
    # EU: no import duty, 9% luxury duty, 15% VAT, 3.5% freight and clearance.
    "EU": {"formula": "landed", "duty_percent": "0", "luxury_percent": "9", "vat_percent": "15",
           "freight_percent": "3.5", "markup_percent": "40", "selling_vat_percent": "15"},
}
CUSTOM_NATION["CA"] = CUSTOM_NATION["US"]


def landed_rule(values: dict[str, Any]) -> dict[str, str]:
    rule = {"formula": "landed"}
    for field in LANDED_FIELDS:
        rule[field] = str(number(values.get(field, 0), maximum="1000"))
    return rule


def landed_price(cost: Any, rule: dict[str, Any], rate: Any) -> Decimal:
    validated = landed_rule(rule)
    fx = number(rate, maximum="1000000")
    if not fx:
        raise ValueError("A founder-set exchange rate is required.")
    base = number(cost)
    duties = (Decimal(validated["duty_percent"]) + Decimal(validated["luxury_percent"])) / 100
    ex_vat = base * (1 + duties)
    landed = ex_vat * (1 + Decimal(validated["vat_percent"]) / 100)
    landed *= 1 + Decimal(validated["freight_percent"]) / 100
    amount = (landed * (1 + Decimal(validated["markup_percent"]) / 100)
              * (1 + Decimal(validated["selling_vat_percent"]) / 100) * fx)
    return number(amount, maximum="1000000000000").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def price_rule(values: dict[str, Any]) -> dict[str, str]:
    """Freight is per item in supplier currency. Margin is a gross margin %."""
    if values.get("formula") == "landed":
        return landed_rule(values)
    freight = number(values.get("freight", 0))
    duty = number(values.get("duty_percent", 0), maximum="1000")
    margin = number(values.get("margin_percent", 0), maximum="99.99")
    return {"freight": str(freight), "duty_percent": str(duty), "margin_percent": str(margin)}


def indicative_price(cost: Any, rule: dict[str, Any], rate: Any) -> Decimal:
    if rule.get("formula") == "landed":
        return landed_price(cost, rule, rate)
    validated = price_rule(rule)
    fx = number(rate, maximum="1000000")
    if not fx:
        raise ValueError("A founder-set exchange rate is required.")
    landed = (number(cost) + Decimal(validated["freight"])) * (1 + Decimal(validated["duty_percent"]) / 100)
    amount = landed * fx / (1 - Decimal(validated["margin_percent"]) / 100)
    return number(amount, maximum="1000000000000").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
