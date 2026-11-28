"""Authenticated encryption for ACCESS-1. Plaintext exists only during use.

Scopes are authenticated additional data: moving ciphertext to another tenant,
room, site or purpose cannot make it decrypt. Never log exceptions or payloads.
"""
from __future__ import annotations

import base64
import json
import os
import time
import uuid

from fastapi import HTTPException


def key(name: str = "TANK_VAULT_KEY") -> bytes:
    if not os.environ.get(name):
        raise HTTPException(503, {"missing_settings": [name]})
    return _decode_key(os.environ[name])


def _decode_key(encoded: str) -> bytes:
    try:
        value = base64.b64decode(encoded, altchars=b"-_", validate=True)
        if len(value) != 32:
            raise ValueError()
        return value
    except (ValueError, TypeError):
        raise HTTPException(503, "Secure connections are not configured.") from None


def _rotation_keys() -> dict[int, bytes]:
    try:
        entries = json.loads(os.environ.get("TANK_VAULT_KEY_VERSIONS") or "{}")
        if not isinstance(entries, dict):
            raise ValueError()
        keys = {}
        for label, encoded in entries.items():
            version = int(label)
            if version < 2 or label != str(version) or not isinstance(encoded, str):
                raise ValueError()
            keys[version] = _decode_key(encoded)
        return keys
    except (TypeError, ValueError):
        raise HTTPException(503, "Secure connections are not configured.") from None


def seal(value: dict, context: str, *, key_name: str = "TANK_VAULT_KEY") -> str:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise HTTPException(503, "Secure connections are not installed on this server.") from None
    nonce = os.urandom(12)
    data = json.dumps(value, separators=(",", ":")).encode()
    keys = _rotation_keys() if key_name == "TANK_VAULT_KEY" else {}
    version = max(keys, default=1)
    prefix = f"v{version}:" if key_name == "TANK_VAULT_KEY" else ""
    encryption_key = keys[version] if version in keys else key(key_name)
    encrypted = AESGCM(encryption_key).encrypt(nonce, data, (prefix + context).encode())
    return prefix + base64.urlsafe_b64encode(nonce + encrypted).decode()


def open_seal(value: str, context: str, *, key_name: str = "TANK_VAULT_KEY") -> dict:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise HTTPException(503, "Secure connections are not installed on this server.") from None
    try:
        label, separator, payload = value.partition(":")
        if separator and key_name == "TANK_VAULT_KEY":
            version = int(label.removeprefix("v"))
            if label != f"v{version}":
                raise ValueError()
            decryption_key = key(key_name) if version == 1 else _rotation_keys()[version]
            context = label + separator + context
        else:
            payload = value
            decryption_key = key(key_name)
        raw = base64.b64decode(payload, altchars=b"-_", validate=True)
        data = AESGCM(decryption_key).decrypt(raw[:12], raw[12:], context.encode())
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(403, "Secure connection refused.") from None


def context(tenant: uuid.UUID, room: str, site: str, purpose: str) -> str:
    return f"access:v1:{tenant}:{room}:{site}:{purpose}"


def browser_key(room: str) -> str:
    if room not in {"base", "tiger"}:
        raise HTTPException(404, "Room not found.")
    return f"ACCESS_BROWSER_KEY_{room.upper()}"


def envelope_key(room: str, direction: str) -> str:
    if room == "rig" and direction in {"tax-order-report", "bank-transfer"}:
        return "ACCESS_BROWSER_KEY_RIG"
    return browser_key(room)


def envelope(room: str, direction: str, data: dict) -> dict:
    return {"sealed": seal({**data, "at": int(time.time()), "nonce": str(uuid.uuid4())},
                            f"access:browser:{room}:{direction}", key_name=envelope_key(room, direction))}


def open_envelope(room: str, direction: str, body: dict) -> dict:
    data = open_seal(body.get("sealed", ""), f"access:browser:{room}:{direction}", key_name=envelope_key(room, direction))
    try:
        uuid.UUID(data["nonce"])
        if abs(time.time() - data["at"]) > 60:
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise HTTPException(403, "Secure request expired.") from None
    return data
