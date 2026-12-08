"""The pgBackRest repository's encryption passphrase, derived from BACKUP_AGE_KEY.

One secret for every backup (founder: no extra steps): the age identity that already decrypts
the nightly dumps also yields, through HMAC-SHA256 with a fixed label, the passphrase that
encrypts the database's own backups and WAL in R2. server-release computes it for the servers;
the restore workflow computes it for the day-one move. Never printed.
"""
from __future__ import annotations

import hashlib
import hmac

LABEL = b"tervory servers-db pgbackrest repo1 v1"


def db_backup_passphrase(age_identity: str) -> str:
    key = age_identity.strip()
    if not key.startswith("AGE-SECRET-KEY-1"):
        raise ValueError("BACKUP_AGE_KEY is not an age identity")
    return hmac.new(key.encode(), LABEL, hashlib.sha256).hexdigest()


if __name__ == "__main__":
    import os
    import sys
    # For a workflow step: prints the value for a masked environment file, never to a log.
    sys.stdout.write(db_backup_passphrase(os.environ.get("BACKUP_AGE_KEY", "")))
