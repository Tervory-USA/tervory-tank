#!/usr/bin/env python3
"""Copy every pinned product image from ghcr.io to the forge registry, digests unchanged.

Forge move, 15 Dec 2026. `skopeo copy --all --preserve-digests` copies the manifest bytes as they
are, so `image@sha256:<digest>` is the same image on both registries and products-lock.json keeps
its digests: only the registry part of `image` changes at cutover.

  copy_images.py plan              list what would be copied (no network)
  copy_images.py copy              copy each pinned digest (needs skopeo, logged in to both)
  copy_images.py rewrite --to git.tervory.com/tervory
                                   print products-lock.json with images on the forge registry

The rewrite only prints; the lock changes through a normal Tank PR, so production moves when that
PR is merged and the updater pulls the new release, and moves back by reverting it.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

LOCK = Path(__file__).resolve().parents[1] / "servers" / "products-lock.json"
GHCR_PREFIXES = ("ghcr.io/tervory-ai/", "ghcr.io/tervory-usa/")


def pinned(lock: dict) -> list[tuple[str, str, str, str]]:
    out = []
    for name, entry in sorted(lock["products"].items()):
        image, digest, commit = entry.get("image", ""), entry.get("digest", ""), entry.get("commit", "")
        if image.startswith(GHCR_PREFIXES) and digest.startswith("sha256:") and commit:
            out.append((name, image, digest, commit))
    return out


def forge_image(image: str, to: str) -> str:
    for prefix in GHCR_PREFIXES:
        if image.startswith(prefix):
            return to.rstrip("/") + "/" + image[len(prefix):]
    raise ValueError(f"{image} is not a ghcr.io Tervory image")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["plan", "copy", "rewrite"])
    ap.add_argument("--to", default="git.tervory.com/tervory")
    ap.add_argument("--lock", type=Path, default=LOCK)
    args = ap.parse_args(argv)
    lock = json.loads(args.lock.read_text())
    images = pinned(lock)
    if args.command == "rewrite":
        for name, image, _, _ in images:
            lock["products"][name]["image"] = forge_image(image, args.to)
        print(json.dumps(lock, indent=2))
        return 0
    failed = 0
    for name, image, digest, commit in images:
        # a copy can't be pushed by digest alone, so it is tagged with the commit it was built from
        src, dst = f"docker://{image}@{digest}", f"docker://{forge_image(image, args.to)}:{commit}"
        if args.command == "plan":
            print(f"{name}: {image}@{digest[:19]}... -> {forge_image(image, args.to)}")
            continue
        run = subprocess.run(["skopeo", "copy", "--all", "--preserve-digests", src, dst])
        failed += run.returncode != 0
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
