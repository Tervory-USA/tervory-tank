#!/usr/bin/env python3
"""Which backups does BACKUP_AGE_KEY open? Public keys and yes/no only (never a secret).

Runs in clone-to-servers (mode keys). Prints the public recipient of BACKUP_AGE_KEY, the
R2_BACKUP_RECIPIENT the servers encrypt to, and for each named backup part whether age finds a
matching identity in BACKUP_AGE_KEY (a header check: the rest of a part may be cut).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from r2 import from_environment

PREFIX = "us-east/00000000-0000-0000-0000-000000000001/backups/"
PARTS = {
    "old main 2026-11-09": ("UPLOADS", "tervory-uploads",
                            "2026-11-09/020746-9bf96ff259234bf7a88c3f081a2b5867/database.dump.age/part-000000"),
    "old sign-in 2026-11-09": ("ZENAS", "tervory-zenas",
                               "2026-11-09/020017-3f33a03ca793431d990563be9d69d95c/identity/database.dump.age/part-000000"),
    "server a main 2026-12-14": ("UPLOADS", "tervory-uploads",
                                 "2026-12-14/020006-c718bcad76854cd9a456f168c4581259/database.dump.age/part-000000"),
}


def settings() -> dict[str, str]:
    values = {}
    for blob in (os.environ.get("SERVER_SETTINGS_EXTRA", ""), os.environ.get("SERVER_SETTINGS", "")):
        for line in blob.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                if v.strip():
                    values[k.strip()] = v.strip()
    return values


def main() -> int:
    key = Path(sys.argv[1])
    report: dict = {}
    pub = subprocess.run(["age-keygen", "-y", str(key)], capture_output=True, text=True)
    report["backup_age_key_recipients"] = pub.stdout.split() if pub.returncode == 0 else f"unreadable (exit {pub.returncode})"
    report["r2_backup_recipient"] = (settings().get("R2_BACKUP_RECIPIENT") or "").split(",")
    for label, (owner, bucket_name, name) in PARTS.items():
        env = {"R2_ACCOUNT_ID": os.environ.get("R2_ACCOUNT_ID", ""),
               "PGBACKREST_REPO1_S3_ENDPOINT": f"{os.environ.get('R2_ACCOUNT_ID', '')}.r2.cloudflarestorage.com",
               "PGBACKREST_REPO1_S3_BUCKET": bucket_name,
               "PGBACKREST_REPO1_S3_KEY": os.environ.get(f"R2_ACCESS_KEY_ID_{owner}", ""),
               "PGBACKREST_REPO1_S3_KEY_SECRET": os.environ.get(f"R2_SECRET_ACCESS_KEY_{owner}", "")}
        try:
            got = from_environment(env).get(PREFIX + name)
        except Exception as exc:  # names only
            report[label] = "unreadable " + type(exc).__name__
            continue
        if got is None:
            report[label] = "missing"
            continue
        with tempfile.TemporaryDirectory() as tmp:
            part = Path(tmp) / "part.age"
            part.write_bytes(got.body)
            out = subprocess.run(["age", "--decrypt", "--identity", str(key), "--output", os.devnull, str(part)],
                                 capture_output=True, text=True)
            err = out.stderr.lower()
            report[label] = ("opens" if out.returncode == 0 or "no identity matched" not in err
                             else "does NOT open (no identity matched)")
            if out.returncode and "no identity matched" not in err:
                report[label] += " (header matched; " + out.stderr.strip().splitlines()[-1][:120] + ")"
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
