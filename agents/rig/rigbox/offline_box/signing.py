"""Signed sync envelopes. The cloud accepts an item only from the box registered for that store."""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

VERSION = "rig-offline-box/1"
FIELDS = ("v", "box_id", "tenant_id", "seq", "prev", "stream", "kind", "key", "created_at", "body")


def canonical(envelope: dict[str, Any]) -> bytes:
    return json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def envelope(box_id: str, tenant_id: str, item: dict[str, Any]) -> dict[str, Any]:
    return {"v": VERSION, "box_id": box_id, "tenant_id": tenant_id, "seq": item["seq"], "prev": item["prev"],
            "stream": item["stream"], "kind": item["kind"], "key": item["key"],
            "created_at": item["created_at"], "body": item["body"]}


def sign(key: bytes, value: dict[str, Any]) -> str:
    # Domain-separated: a signature for this format cannot be reused elsewhere.
    return hmac.new(key, VERSION.encode() + b"\n" + canonical(value), hashlib.sha256).hexdigest()


def verify(key: bytes, value: dict[str, Any], signature: str) -> bool:
    if not isinstance(signature, str) or len(signature) != 64:
        return False
    try:
        return hmac.compare_digest(sign(key, value).encode(), signature.encode())
    except (TypeError, UnicodeError):
        return False
