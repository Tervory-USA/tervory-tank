"""Which ATF licences can take a firearm transfer for a non-licensee. One rule, here only.

Sources (federal; read 25 Nov 2026):
- 27 CFR 478.41(b), https://www.ecfr.gov/current/title-27/chapter-II/subchapter-B/part-478/subpart-D/section-478.41
  A licensed importer or manufacturer may deal on its licensed premises in the type of
  firearms its licence covers without a separate dealer's licence. A destructive-device
  licence fee includes the privilege of the matching firearms business.
- ATF, "Does an importer or manufacturer of firearms also need a dealer's license?",
  https://atf.gov/node/35461 (No, at the licensed premises, same type of firearms; 27 CFR 478.41(b)).
- 27 CFR 478.41(c) and 478.93: a collector's licence (type 03) covers curios and relics only
  and is not a licence to engage in the business of dealing.
- ATF licence types published in the FFL listing (LIC_TYPE): 01 dealer/gunsmith, 02 pawnbroker,
  03 collector of curios and relics, 06 manufacturer of ammunition, 07 manufacturer of firearms,
  08 importer of firearms, 09 dealer in destructive devices, 10 manufacturer of destructive devices,
  11 importer of destructive devices.

Type 06 is ammunition only; type 03 is a collector. Both are excluded. A licence whose
encoded expiry (LIC_XPRDTE, year digit and month letter) has passed is excluded.
"""
from __future__ import annotations

import hmac
import os
import re
from datetime import date
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .atf_gold import expires

TRANSFER_TYPES = frozenset({"01", "02", "07", "08", "09", "10", "11"})
EXCLUDED_TYPES = frozenset({"03", "06"})
NUMBER = re.compile(r"(\d)-?(\d{2})-?(\d{3})-?(\d{2})-?([0-9][A-HJ-M])-?(\d{5})")


def parts(value: str) -> dict[str, str] | None:
    """ATF number: region-district-county-type-expiry-sequence, with or without hyphens."""
    text = re.sub(r"\s+", "", str(value or "")).upper()
    match = NUMBER.fullmatch(text)
    if not match:
        return None
    regn, dist, cnty, kind, expiry, seqn = match.groups()
    return {"licence_number": f"{regn}-{dist}-{cnty}-{kind}-{expiry}-{seqn}",
            # Same identity as reference.project: first three and last five digits.
            "licence_key": f"{regn}-{dist}-{seqn}", "licence_type": kind, "expiry_code": expiry}


def status(number: str, snapshot: date, today: date) -> dict[str, Any]:
    """Transfer facts for one licence number, judged on `today` against its own encoded expiry."""
    found = parts(number)
    if found is None:
        return {"licence_number": None, "licence_key": None, "licence_type": None, "expires_on": None,
                "type_transfers": False, "transfers": False, "reason": "invalid"}
    expiry = expires(found["expiry_code"], snapshot)
    type_ok = found["licence_type"] in TRANSFER_TYPES
    reason = None if type_ok else "type"
    if reason is None and expiry is None:
        reason = "expiry_unknown"
    elif reason is None and expiry < today:
        reason = "expired"
    return {"licence_number": found["licence_number"], "licence_key": found["licence_key"],
            "licence_type": found["licence_type"], "expires_on": expiry.isoformat() if expiry else None,
            "type_transfers": type_ok, "transfers": reason is None, "reason": reason}


class TransferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    licences: list[str] = Field(min_length=1, max_length=2000)
    snapshot: date
    today: date


def register(app: Any) -> None:
    router = APIRouter()

    @router.post("/reference/ffl/transfer")
    async def transfer(body: TransferRequest, x_tank_key: str = Header(default="")) -> dict[str, Any]:
        expected = os.environ.get("TANK_KEY", "")
        if not expected or not hmac.compare_digest(expected, x_tank_key):
            raise HTTPException(401, "Base corridor required.")
        return {"licences": [status(number[:40], body.snapshot, body.today) for number in body.licences]}

    app.include_router(router)
