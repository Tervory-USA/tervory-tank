"""Approved wording for the dealer transfer email. Every value waits for Figma page 19, frame F.

Each key stays None until the founder approves its exact text. While any key is None the
send refuses with status "wording_not_approved" and lists the missing keys. No text here is
invented; fill a value only by copying it from the approved frame.
"""
from __future__ import annotations

WORDING: dict[str, str | None] = {
    "subject": None,          # subject line; the order reference follows it
    "intro": None,            # first paragraph to the dealer
    "order_label": None,      # label before the order reference
    "buyer_label": None,      # label before the buyer's name
    "contact_label": None,    # label before the buyer's email and phone
    "licence_label": None,    # label before the dealer's own licence number on file
    "accept_label": None,     # label before the Accept link
    "decline_label": None,    # label before the Decline link
    "link_expiry_note": None,  # line telling the dealer the links expire
    "closing": None,          # last paragraph
}


def missing(wording: dict[str, str | None] | None = None) -> list[str]:
    source = WORDING if wording is None else wording
    return sorted(key for key in WORDING if not (isinstance(source.get(key), str) and source[key].strip()))
