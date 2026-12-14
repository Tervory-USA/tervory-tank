#!/usr/bin/env python3
"""Open a Cloudflare token sealed to the sign-in's ops key and write it to a private file (14 Dec 2026).

  workspace_edge_unseal.py OUT_FILE   reads WORKER_TOKEN_SEALED and SERVER_SETTINGS from the environment

The token is masked in the run log (workspace_edge_settings.unseal_token) and never printed.
"""
import importlib.util
import os
import sys
from pathlib import Path


def unseal_token(sealed: str) -> str:
    spec = importlib.util.spec_from_file_location(
        "workspace_edge_settings", Path(__file__).resolve().parent / "workspace_edge_settings.py")
    settings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings)
    return settings.unseal_token(sealed)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not os.environ.get("WORKER_TOKEN_SEALED", "").strip():
        raise SystemExit(__doc__)
    token = unseal_token(os.environ["WORKER_TOKEN_SEALED"].strip())
    out = Path(argv[1])
    out.touch(mode=0o600)
    out.write_text(token, encoding="utf-8")
    print("Token opened (value masked).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
