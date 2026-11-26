"""Approved wording for the dealer transfer email and the console licence-check states.

Source: Figma file ZnphBOJU6657tohGLD3IzS, page "Zin.Zan show and FFL" (node 766:9), approved by the
founder 25 Nov 2026 19:12 PT. Email: frame F, 770:1210 (1440) and 770:1239 (375). Every string is copied
from the frame; {placeholders} are the frame's bracketed data fields. Do not edit without a new approval.
The frame has no subject line; the subject is the frame's title.
"""
from __future__ import annotations

WORDING: dict[str, str | None] = {
    "title": "Transfer request",                                                         # 770:1218
    "intro": "{client_name} wants to ship a firearm to your licence for transfer to a buyer.",  # 770:1219
    "order_heading": "Order",                                                             # 770:1221
    "order_line": "Order {order_reference}",                                              # 770:1222
    "item_line": "{product_name} · Qty {quantity}",                                       # 770:1223
    "buyer_heading": "Buyer",                                                             # 770:1225
    "buyer_name_line": "{buyer_name}",                                                    # 770:1226
    "buyer_contact_line": "{buyer_contact}",                                              # 770:1227 "[Email] · [Phone]"
    "shipping_heading": "Shipping from",                                                  # 770:1229
    "shipping_name_line": "{client_name}",                                                # 770:1230
    "shipping_licence_line": "FFL {licence_number}",                                      # 770:1231
    "shipping_premises_line": "{premises}",                                               # 770:1232
    "accept": "Accept",                                                                   # 770:1233
    "decline": "Decline",                                                                 # 770:1233
    "contact_line": "Questions? Contact {client_name} at {client_email} or {client_phone}.",  # 770:1238
}
CONTACT_SEPARATOR = " · "  # 770:1227 and 770:1223 join their fields with a middle dot

# Console licence-check states (same approval). Tank returns the code; the console shows the label.
LICENCE_CHECK: dict[str, str] = {
    "matched": "Matched our records",
    "ezcheck_confirmed": "Confirmed in FFL eZ Check",
    "not_on_record": "Not on our records",
}
EZCHECK_ACTION = "I checked it in FFL eZ Check"


def missing(wording: dict[str, str | None] | None = None) -> list[str]:
    source = WORDING if wording is None else wording
    return sorted(key for key in WORDING if not (isinstance(source.get(key), str) and source[key].strip()))
