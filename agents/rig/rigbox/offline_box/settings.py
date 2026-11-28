"""Settings by name only. Unset RIG_OFFLINE_BOX_ENABLED keeps main's exact behaviour."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from uuid import UUID

ENABLED = "RIG_OFFLINE_BOX_ENABLED"
BOX_ID = "RIG_OFFLINE_BOX_ID"
MANIFEST = "RIG_OFFLINE_BOX_MANIFEST"
DATA_DIR = "RIG_OFFLINE_BOX_DATA_DIR"
KEY_DIR = "RIG_OFFLINE_BOX_KEY_DIR"
SYNC_URL = "RIG_OFFLINE_BOX_SYNC_URL"
# Cloud side: which box may sync which store, with that box's verification key.
REGISTRY = "RIG_OFFLINE_BOX_REGISTRY"

_BOX = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class SettingError(RuntimeError):
    """Names the setting only. Values are never echoed."""


def enabled(env=None) -> bool:
    # Literal true only: "1", "yes" and "True" leave the box off.
    return (os.environ if env is None else env).get("RIG_OFFLINE_BOX_ENABLED") == "true"


def box_id(env=None) -> str:
    value = (os.environ if env is None else env).get("RIG_OFFLINE_BOX_ID", "")
    if not _BOX.fullmatch(value):
        raise SettingError(BOX_ID)
    return value


def tenant(value) -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError):
        raise SettingError("tenant_id") from None


def signing_key(tenant_id: str, env=None) -> bytes:
    """Each store on a box signs with its own key, mounted as a file named by tenant."""
    folder = (os.environ if env is None else env).get("RIG_OFFLINE_BOX_KEY_DIR", "")
    if not folder:
        raise SettingError(KEY_DIR)
    try:
        raw = (Path(folder) / tenant(tenant_id)).read_bytes().strip()
    except OSError:
        raise SettingError(KEY_DIR) from None
    if len(raw) < 32:
        raise SettingError(KEY_DIR)
    return raw


def registry(env=None) -> dict[tuple[str, str], bytes]:
    """(box_id, tenant_id) -> key. A box can sync only the stores registered for it."""
    raw = (os.environ if env is None else env).get("RIG_OFFLINE_BOX_REGISTRY", "")
    if not raw:
        return {}
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError
        result = {}
        for row in rows:
            key = str(row["key"]).encode()
            if not _BOX.fullmatch(str(row["box_id"])) or len(key) < 32:
                raise ValueError
            result[(str(row["box_id"]), tenant(row["tenant_id"]))] = key
        return result
    except (ValueError, KeyError, TypeError, SettingError):
        raise SettingError(REGISTRY) from None
