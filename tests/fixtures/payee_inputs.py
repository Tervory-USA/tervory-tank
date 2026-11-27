"""Generated offline inputs for the bank-detail controls and receivables tests."""

import secrets
from uuid import uuid4


def details():
    return {"account_holder": uuid4().hex, "bank_name": uuid4().hex,
            "account_number": str(secrets.randbelow(10**12)).zfill(12), "bank_code": uuid4().hex[:8]}


def address():
    return uuid4().hex + "@example.invalid"
