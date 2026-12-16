#!/usr/bin/env python3
"""Copy repos from GitHub into our Forgejo, and later point GitHub at the forge as a read-only copy.

Forge move, 15 Dec 2026. Standard library only, so it runs on the bare forge box.

  migrate_repos.py import  [--wave N] [--only owner/name] [--dry-run]
      Forgejo's own GitHub importer: code with every branch and tag, issues, pull requests
      (with comments and reviews), labels, milestones and releases. Issue and PR numbers keep
      their GitHub numbers. Repos land private. A repo already on the forge is skipped.
  migrate_repos.py mirror-to-github --enable-push-mirrors [--wave N] [--only owner/name] [--dry-run]
      OFF BY DEFAULT: without --enable-push-mirrors it adds nothing and exits 0. When enabled,
      after a repo's cutover: add a push mirror that copies only the branches named in its
      branch filter. Production-trigger branches (main and release/*, e.g. tngo-tv's release/tngo.tv and
      release/tngo-tv, plus any repo's `production_branches` in repos.json) are never in the
      filter, so a push to the forge can never start a production deploy from GitHub. A repo
      with no safe branch gets no mirror. GitHub is never written by people again and nothing
      on GitHub is deleted.
  migrate_repos.py check [--only owner/name]
      Compare branch tips on GitHub and the forge (ls-remote), so cutover is proven per repo.

Environment: FORGE_URL (https://git.tervory.com), FORGE_TOKEN (forge admin token),
GITHUB_TOKEN (read for import; contents write only for mirror-to-github). Tokens are read from the
environment and never printed.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOS = HERE / "repos.json"


def load_repos(wave: int | None = None, only: str | None = None) -> list[dict]:
    repos = json.loads(REPOS.read_text())["repos"]
    if only:
        repos = [r for r in repos if r["github"].lower() == only.lower()]
    if wave is not None:
        repos = [r for r in repos if r["wave"] <= wave]
    return repos


def forge_name(repo: dict) -> tuple[str, str]:
    return repo["forge_org"], repo["github"].split("/", 1)[1]


def import_body(repo: dict, github_token: str) -> dict:
    org, name = forge_name(repo)
    return {
        "clone_addr": f"https://github.com/{repo['github']}.git",
        "service": "github",
        "auth_token": github_token,
        "repo_owner": org,
        "repo_name": name,
        "mirror": False,          # the forge becomes the source of truth at cutover, not a copy
        "private": True,
        "issues": True,
        "pull_requests": True,
        "labels": True,
        "milestones": True,
        "releases": True,
        "wiki": True,
        "lfs": True,
    }


# A push to any of these can start a production deploy, so they are never push-mirrored.
# release/* covers release/tngo.tv and release/tngo-tv. main deploys production in several repos
# (tank: Tank/Workspace/ZA via Coolify; zinzan: edge; pay: pay.tervory.com; opli:
# studio.tervory.com), so main is never mirrored in any repo (Jonathan, 16 Dec 2026).
PRODUCTION_BRANCHES = ("main", "release/*", "release/tngo.tv", "release/tngo-tv", "production", "prod", "deploy/*")


def is_production(repo: dict, branch: str) -> bool:
    patterns = PRODUCTION_BRANCHES + tuple(repo.get("production_branches", ()))
    return any(fnmatch.fnmatchcase(branch, p) for p in patterns)


def mirror_branches(repo: dict, branches: list[str]) -> list[str]:
    """The forge branches a push mirror may copy: every branch that is not a production trigger."""
    return sorted(b for b in branches if not is_production(repo, b))


def push_mirror_body(repo: dict, github_token: str, branches: list[str]) -> dict:
    safe = mirror_branches(repo, branches)
    if not safe:
        raise ValueError(f"{repo['github']}: no branch is safe to mirror")
    return {
        "remote_address": f"https://github.com/{repo['github']}.git",
        "remote_username": "x-access-token",
        "remote_password": github_token,
        "interval": "8h",
        "sync_on_commit": True,   # every push to the forge reaches GitHub within seconds
        # Exact names, never empty: an empty filter would mirror every branch, release/* included.
        "branch_filter": ",".join(safe),
    }


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    url = os.environ["FORGE_URL"].rstrip("/") + "/api/v1" + path
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "token " + os.environ["FORGE_TOKEN"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=3600) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        return err.code, {"message": err.read().decode(errors="replace")[:300]}


def heads(url: str) -> dict[str, str]:
    out = subprocess.run(["git", "ls-remote", "--heads", "--tags", url], capture_output=True,
                         text=True, check=True).stdout
    return {ref: sha for sha, ref in (line.split("\t") for line in out.splitlines() if line)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["import", "mirror-to-github", "check"])
    ap.add_argument("--wave", type=int)
    ap.add_argument("--only")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--enable-push-mirrors", action="store_true",
                    help="push mirrors are off by default; this is the only way to add one")
    args = ap.parse_args(argv)
    if args.command == "mirror-to-github" and not args.enable_push_mirrors:
        print("push mirrors to GitHub are off by default; nothing added (pass --enable-push-mirrors)")
        return 0
    repos = load_repos(args.wave, args.only)
    failed = 0
    for repo in repos:
        org, name = forge_name(repo)
        if args.command == "check":
            gh = heads(f"https://github.com/{repo['github']}.git")
            fg = heads(os.environ["FORGE_URL"].rstrip("/") + f"/{org}/{name}.git")
            diff = sorted(ref for ref in set(gh) | set(fg) if gh.get(ref) != fg.get(ref))
            print(f"{repo['github']}: {'same' if not diff else f'{len(diff)} refs differ, e.g. {diff[:3]}'}")
            failed += bool(diff)
            continue
        if args.dry_run:
            print(f"would {args.command} {repo['github']} -> {org}/{name}")
            continue
        token = os.environ["GITHUB_TOKEN"]
        if args.command == "mirror-to-github":
            status, listed = call("GET", f"/repos/{org}/{name}/branches?limit=200")
            names = [b["name"] for b in listed] if status == 200 and isinstance(listed, list) else []
            if len(names) >= 200:
                print(f"{repo['github']}: FAILED over 200 branches, list them in pages first")
                failed += 1
                continue
            if not mirror_branches(repo, names):
                print(f"{repo['github']}: no push mirror, every branch is a production trigger")
                continue
            status, body = call("POST", f"/repos/{org}/{name}/push_mirrors", push_mirror_body(repo, token, names))
        elif args.command == "import":
            status, _ = call("GET", f"/repos/{org}/{name}")
            if status == 200:
                print(f"{repo['github']}: already on the forge, skipped")
                continue
            status, body = call("POST", "/repos/migrate", import_body(repo, token))
        ok = status in (200, 201)
        failed += not ok
        result = "ok" if ok else f"FAILED {status} {body.get('message', '')}"
        print(f"{repo['github']}: {args.command} {result}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
