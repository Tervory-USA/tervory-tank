#!/usr/bin/env python3
"""Write the server user-data: bootstrap.sh with the updater and the metrics writer embedded.

  render_user_data.py --out user-data-a.sh [--role a|b|gpu] [--admin-ips "1.2.3.4/32"]
      [--admin-ssh-keys "ssh-ed25519 ..."] [--release-public-key "ssh-ed25519 ..."] [--ghcr-user NAME]
      [--hold-updater]  Explicit fresh-server-a staging; later activation is separate.

Every value is a public setting (no secret goes into user-data). Values left out stay empty in
the file, to be filled in before pasting; the script refuses to run with any of them empty.
"""
from __future__ import annotations

import argparse
import base64
import re
import shlex
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARKER = 'TERVORY_UPDATER_B64="${TERVORY_UPDATER_B64:-__UPDATER_PY_BASE64__}"'
METRICS_MARKER = 'TERVORY_METRICS_B64="${TERVORY_METRICS_B64:-__HOST_METRICS_PY_BASE64__}"'
FIELDS = {"role": "SERVER_ROLE", "admin_ssh_keys": "ADMIN_SSH_KEYS", "admin_ips": "ADMIN_IPS",
          "release_public_key": "RELEASE_SIGNING_PUBLIC_KEY", "ghcr_user": "GHCR_PULL_USER"}


def render(values: dict[str, str], *, hold_updater: bool = False) -> str:
    text = (HERE / "bootstrap.sh").read_text()
    if hold_updater:
        if values.get("SERVER_ROLE") != "a":
            raise SystemExit("--hold-updater requires --role a")
        marker = 'UPDATER_START_MODE="${UPDATER_START_MODE:-automatic}"'
        if marker not in text:
            raise SystemExit("bootstrap.sh has no updater start mode marker")
        text = text.replace(marker, "UPDATER_START_MODE=held")
    if MARKER not in text:
        raise SystemExit("bootstrap.sh has no updater marker")
    encoded = base64.b64encode((HERE / "updater.py").read_bytes()).decode()
    text = text.replace(MARKER, f"TERVORY_UPDATER_B64='{encoded}'")
    if METRICS_MARKER not in text:
        raise SystemExit("bootstrap.sh has no metrics writer marker")
    encoded = base64.b64encode((HERE / "monitoring" / "host_metrics.py").read_bytes()).decode()
    text = text.replace(METRICS_MARKER, f"TERVORY_METRICS_B64='{encoded}'")
    for name, value in values.items():
        if not value:
            continue
        if "\n" in value or "'" in value:
            raise SystemExit(f"{name} cannot contain a line break or a quote")
        pattern = re.compile(rf'^{name}="\$\{{{name}:-\}}"$', re.M)
        if not pattern.search(text):
            raise SystemExit(f"bootstrap.sh has no setting line for {name}")
        text = pattern.sub(f"{name}={shlex.quote(value)}", text)
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--hold-updater", action="store_true", help="prepare fresh server a without starting the release updater")
    for field in FIELDS:
        parser.add_argument("--" + field.replace("_", "-"), default="")
    args = parser.parse_args()
    out = Path(args.out)
    out.write_text(render({FIELDS[f]: getattr(args, f) for f in FIELDS}, hold_updater=args.hold_updater))
    out.chmod(0o755)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
