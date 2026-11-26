"""Public customer applications are bound to one tenant, organisation and exact origins."""
import hashlib
import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID


ISSUER = "https://customer-auth.tervory.com"
POOL = "customer"
WORDING_KEYS = (
    "sign_in", "sign_out", "consent_heading", "consent_body", "consent_yes",
    "consent_no", "marketing_opt_in", "withdraw_consent", "consent_version",
)


def not_configured():
    from fastapi import HTTPException
    return HTTPException(503, "Trigger sign-in widget not configured")


def exact_origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.port == 0 or parsed.path or parsed.query
            or parsed.fragment or "*" in value or any(c.isspace() for c in value)
            or not re.fullmatch(r"https://[a-z0-9.-]+(?::[0-9]+)?", value)):
        raise ValueError
    return value


@dataclass(frozen=True)
class Client:
    tenant: UUID
    org: str
    audience: str
    origins: tuple[str, ...]


def key_digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def clients():
    try:
        records = json.loads(os.environ.get("TRIGGER_CUSTOMER_WIDGET_CLIENTS") or "{}")
        if not isinstance(records, dict) or not records:
            raise ValueError
        result = {}
        for key, item in records.items():
            if not re.fullmatch(r"[0-9a-f]{64}", key):
                raise ValueError
            if (not isinstance(item["origins"], list) or not item["origins"]
                    or not re.fullmatch(r"[0-9]+", item["organization_id"])
                    or not re.fullmatch(r"[A-Za-z0-9@._-]+", item["client_id"])):
                raise ValueError
            client = Client(UUID(item["tenant_id"]), item["organization_id"], item["client_id"],
                            tuple(exact_origin(origin) for origin in item["origins"]))
            if any(c.tenant == client.tenant or c.audience == client.audience or c.org == client.org
                   or set(c.origins).intersection(client.origins) for c in result.values()):
                raise ValueError
            result[key] = client
        return result
    except (KeyError, ValueError, TypeError, AttributeError):
        raise not_configured() from None


def wording(tenant):
    try:
        raw = json.loads(os.environ.get("TRIGGER_CUSTOMER_WIDGET_WORDING") or "{}")
        raw = raw[str(tenant)]
        if not all(isinstance(raw[k], str) and raw[k].strip() for k in WORDING_KEYS):
            return {}
        return {k: raw[k] for k in WORDING_KEYS}
    except (ValueError, TypeError, KeyError):
        return {}
