#!/usr/bin/env python3
"""Bump one product's line in ops/servers/products-lock.json (founder, 25 Nov 2026).

Run by .github/workflows/product-image.yml in a checkout of Tank's main, after the product repo
built and pushed ghcr.io/tervory-ai/<product>:<commit>. The change goes to Tank as a pull request,
so every production image change is reviewed; release.py then pins that digest.

  product_lock.py bump --product P --repo R --commit C --digest D [--source DIR --tree T]
                       [--tank-commit K --tank-paths "a b"]

With --source (a checkout of the product repo at C), a path Tank keeps as a mirror of that
product (MOVED-PATHS.txt "mirror", e.g. tank/skills for Skala) is replaced by the product's tree
at C, and the bump is refused unless the staged tree is exactly T (git tree ids compare every
file's bytes and mode). The mirror path comes from the product's lock line or, for a line that has
none yet (a product's first bump), from its MOVED-PATHS.txt "mirror" line, so a bump never moves
the commit and digest while leaving Tank's own copy and an older tree behind.

--tank-commit and --tank-paths (founder, 28 Nov 2026: one Tank) record the Tank commit the image
was built against and the Tank paths its Dockerfile copies (the image's org.tervory.tank.commit
and org.tervory.tank.paths labels) as "tank_commit" and "tank_paths"; release.py refuses a release
whose Tank changed under those paths. Without them an existing line keeps the values it has.
Exit 0 = the lock (and mirror) were written and staged.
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
MOVED = "MOVED-PATHS.txt"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def lock_repo(repo: str) -> str:
    """Recognize verified transfers while retaining the current lock source identities."""
    # GitHub repository IDs: Rig 1417191876; Zin.Zan 1470896317; Autumbra 1432977392.
    # Registry names and other repository identities are not inferred from these aliases.
    return {
        "Tervory-USA/tervory-rig": "Tervory-AI/tervory-rig",
        "Tervory-USA/tervory-zinzan": "Tervory-AI/tervory-zinzan",
        "Tervory-USA/tervory-autumbra": "Tervory-AI/tervory-autumbra",
        "Tervory-USA/tervory-workspace": "Tervory-AI/tervory-workspace",
    }.get(repo, repo)


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def moved_mirror(root: Path, product: str, repo: str) -> str:
    """The path MOVED-PATHS.txt keeps in Tank as a mirror of this product, or ""."""
    moved = root / MOVED
    paths = set()
    for line in (moved.read_text().splitlines() if moved.exists() else []):
        parts = line.split("#", 1)[0].split()
        if (len(parts) == 4 and parts[3] == "mirror" and parts[0] == product
                and lock_repo(parts[1]) == lock_repo(repo)):
            paths.add(parts[2].rstrip("/"))
    if len(paths) > 1:
        raise SystemExit(f"{MOVED} names more than one mirror for {product}: {', '.join(sorted(paths))}")
    return paths.pop() if paths else ""


def sync_mirror(root: Path, source: Path, path: str, commit: str, tree: str) -> None:
    """root/path <- source/path at commit, byte for byte, then check the staged tree."""
    if git("rev-parse", f"{commit}:{path}", cwd=source) != tree:
        raise SystemExit(f"{path} at {commit[:8]} in the product repo is not tree {tree[:12]}")
    target = root / path
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    elif target.exists() or target.is_symlink():
        target.unlink()  # a mirror may be one file (Zenas's agents/zenas/core/engine.py)
    archive = subprocess.run(["git", "archive", "--format=tar", commit, path], cwd=source,
                             capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(root)], input=archive, check=True)
    # tar keeps the archive's mtimes, so a rewritten file of the same size can look unchanged to
    # git's stat check and keep Tank's old blob staged. Drop the path from the index and re-add it,
    # which hashes every file again.
    git("rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", path, cwd=root)
    git("add", "-A", "--", path, cwd=root)
    # A folder's staged tree, or a file's staged blob: either is what rev-parse <commit>:<path> gives.
    staged = (git("write-tree", f"--prefix={path}/", cwd=root) if (root / path).is_dir()
              else git("rev-parse", f":{path}", cwd=root))
    if staged != tree:
        raise SystemExit(f"the synced {path} is tree {staged[:12]}, not {tree[:12]}; nothing is bumped")


def tank_paths_value(paths: str) -> str:
    """Sorted, unique, one space between: the form tank_paths.py prints and the image label holds."""
    names = paths.split()
    for name in names:
        if name.startswith("/") or ".." in name.split("/") or set("*?[]") & set(name):
            raise SystemExit(f"bad Tank path {name!r}")
    if names != sorted(set(names)) or paths != " ".join(names):
        raise SystemExit("--tank-paths must be sorted, unique and joined by one space")
    return paths


def bump(root: Path, product: str, repo: str, commit: str, digest: str, *,
         source: Path | None = None, tree: str = "", image: str | None = None,
         tank_commit: str | None = None, tank_paths: str | None = None) -> dict:
    if not re.fullmatch(r"[a-z][a-z0-9-]*", product):
        raise SystemExit(f"bad product name {product!r}")
    repo = lock_repo(repo)
    if not re.fullmatch(r"Tervory-AI/tervory-[a-z0-9-]+", repo):
        raise SystemExit(f"{repo} is not a Tervory-AI product repo")
    if not SHA.fullmatch(commit) or not DIGEST.fullmatch(digest):
        raise SystemExit("commit must be a full sha and digest sha256:<64 hex>")
    allowed_images = (f"ghcr.io/tervory-ai/{product}", f"ghcr.io/tervory-usa/{product}")
    if image is not None and image not in allowed_images:
        raise SystemExit(f"{image} is not a valid image for {product}")
    if (tank_commit is None) != (tank_paths is None):
        raise SystemExit("pass --tank-commit and --tank-paths together")
    if tank_commit is not None and not SHA.fullmatch(tank_commit):
        raise SystemExit("--tank-commit must be a full 40-character sha")
    if tank_paths is not None:
        tank_paths = tank_paths_value(tank_paths)
    path = root / LOCK
    data = json.loads(path.read_text())
    products = data.setdefault("products", {})
    entry = dict(products.get(product) or {})
    if entry.get("repo") is not None and lock_repo(entry["repo"]) != repo:
        raise SystemExit(f"{product} belongs to {entry['repo']}, not {repo}")
    # Without --image, keep the image the lock already names (the org moved to Tervory-USA on
    # 13 Dec 2026, and lock PRs from product repos that omit --image reset it to tervory-ai).
    resolved_image = image or entry.get("image") or f"ghcr.io/tervory-usa/{product}"
    if resolved_image not in allowed_images:
        raise SystemExit(f"{resolved_image} is not a valid image for {product}")
    entry.update({"repo": repo, "commit": commit, "image": resolved_image, "digest": digest})
    locked = str((entry.get("mirror") or {}).get("path") or "").rstrip("/")
    declared = moved_mirror(root, product, repo)
    if locked and declared and locked != declared:
        raise SystemExit(f"{product}'s lock mirrors {locked} but {MOVED} mirrors {declared}")
    mirror = locked or declared
    if mirror:
        if source is None or not SHA.fullmatch(tree or ""):
            raise SystemExit(f"{product} keeps a mirror at {mirror}: pass --source and --tree")
        sync_mirror(root, source, mirror, commit, tree)
        entry["mirror"] = {"path": mirror, "tree": tree}
    elif tree:
        raise SystemExit(f"a mirror tree was passed for {product}, but Tank keeps no mirror of it")
    if tank_commit is not None:
        entry["tank_commit"] = tank_commit
        entry["tank_paths"] = tank_paths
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
    p.add_argument("--image", default=None)
    p.add_argument("--source")
    p.add_argument("--tree", default="")
    p.add_argument("--tank-commit", default=None)
    p.add_argument("--tank-paths", default=None)
    args = parser.parse_args(argv)
    entry = bump(ROOT, args.product, args.repo, args.commit, args.digest,
                 source=Path(args.source).resolve() if args.source else None, tree=args.tree,
                 image=args.image,
                 tank_commit=args.tank_commit, tank_paths=args.tank_paths)
    print(json.dumps({args.product: entry}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
