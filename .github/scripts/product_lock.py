#!/usr/bin/env python3
"""Bump one product's line in ops/servers/products-lock.json (founder, 25 Nov 2026).

Run by .github/workflows/product-image.yml in a checkout of Tank's main, after the product repo
built and pushed ghcr.io/tervory-ai/<product>:<commit>. The change goes to Tank as a pull request,
so every production image change is reviewed; release.py then pins that digest.

  product_lock.py bump --product P --repo R --commit C --digest D [--source DIR --tree T]

With --source (a checkout of the product repo at C), a path Tank keeps as a mirror of that
product (MOVED-PATHS.txt "mirror", e.g. tank/skills for Skala) is replaced by the product's tree
at C, and the bump is refused unless the staged tree is exactly T (git tree ids compare every
file's bytes and mode). Exit 0 = the lock (and mirror) were written and staged.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path.cwd()
LOCK = "ops/servers/products-lock.json"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def sync_mirror(root: Path, source: Path, path: str, commit: str, tree: str) -> None:
    """root/path <- source/path at commit, byte for byte, then check the staged tree."""
    if git("rev-parse", f"{commit}:{path}", cwd=source) != tree:
        raise SystemExit(f"{path} at {commit[:8]} in the product repo is not tree {tree[:12]}")
    target = root / path
    if target.exists():
        shutil.rmtree(target)
    archive = subprocess.run(["git", "archive", "--format=tar", commit, path], cwd=source,
                             capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(root)], input=archive, check=True)
    git("add", "-A", "--", path, cwd=root)
    staged = git("write-tree", f"--prefix={path}/", cwd=root)
    if staged != tree:
        raise SystemExit(f"the synced {path} is tree {staged[:12]}, not {tree[:12]}; nothing is bumped")


def bump(root: Path, product: str, repo: str, commit: str, digest: str, *,
         source: Path | None = None, tree: str = "") -> dict:
    if not re.fullmatch(r"[a-z][a-z0-9-]*", product):
        raise SystemExit(f"bad product name {product!r}")
    if not re.fullmatch(r"Tervory-AI/tervory-[a-z0-9-]+", repo):
        raise SystemExit(f"{repo} is not a Tervory-AI product repo")
    if not SHA.fullmatch(commit) or not DIGEST.fullmatch(digest):
        raise SystemExit("commit must be a full sha and digest sha256:<64 hex>")
    path = root / LOCK
    data = json.loads(path.read_text())
    products = data.setdefault("products", {})
    entry = dict(products.get(product) or {})
    if entry.get("repo") not in (None, repo):
        raise SystemExit(f"{product} belongs to {entry['repo']}, not {repo}")
    entry.update({"repo": repo, "commit": commit, "image": f"ghcr.io/tervory-ai/{product}", "digest": digest})
    mirror = entry.get("mirror")
    if mirror:
        if source is None or not SHA.fullmatch(tree or ""):
            raise SystemExit(f"{product} keeps a mirror at {mirror['path']}: pass --source and --tree")
        sync_mirror(root, source, mirror["path"], commit, tree)
        entry["mirror"] = {"path": mirror["path"], "tree": tree}
    products[product] = entry
    path.write_text(json.dumps(data, indent=2) + "\n")
    git("add", "--", LOCK, cwd=root)
    return entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("bump")
    p.add_argument("--product", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--source")
    p.add_argument("--tree", default="")
    args = parser.parse_args(argv)
    entry = bump(ROOT, args.product, args.repo, args.commit, args.digest,
                 source=Path(args.source).resolve() if args.source else None, tree=args.tree)
    print(json.dumps({args.product: entry}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
