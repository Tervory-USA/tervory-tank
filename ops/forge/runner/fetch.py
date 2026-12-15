"""Download forgejo-runner and check it against its published sha256 (image build time only)."""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as resp:
        return resp.read()


def main(version: str, out: str) -> None:
    base = f"https://code.forgejo.org/forgejo/runner/releases/download/v{version}"
    name = f"forgejo-runner-{version}-linux-amd64"
    data = get(f"{base}/{name}")
    want = get(f"{base}/{name}.sha256").decode().split()[0]
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise SystemExit(f"{name}: sha256 {got} does not match the published {want}")
    dest = Path(out)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "forgejo-runner").write_bytes(data)
    (dest / "forgejo-runner").chmod(0o755)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
