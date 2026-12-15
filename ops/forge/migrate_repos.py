#!/usr/bin/env python3
"""Copy repos from GitHub into our Forgejo, and later point GitHub at the forge as a read-only copy.

Forge move, 15 Dec 2026. Standard library only, so it runs on the bare forge box.

  migrate_repos.py import  [--wave N] [--only owner/name] [--dry-run]
      Forgejo's own GitHub importer: code with every branch and tag, issues, pull requests
      (with comments and reviews), labels, milestones and releases. Issue and PR numbers keep
      their GitHub numbers. Repos land private. A repo already on the forge is skipped.
  migrate_repos.py mirror-to-github [--wave N] [--only owner/name] [--dry-run]
      After a repo's cutover: add a push mirror so every push to the forge is copied to GitHub.
      GitHub is never written by people again and nothing on GitHub is deleted.
  migrate_repos.py check [--only owner/name]
      Compare branch tips on GitHub and the forge (ls-remote), so cutover is proven per repo.

Environment: FORGE_URL (https://git.tervory.com), FORGE_TOKEN (forge admin token),
GITHUB_TOKEN (read for import; contents write only for mirror-to-github). Tokens are read from the
environment and never printed.
"""
from __future__ import annotations

import argparse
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


def push_mirror_body(repo: dict, github_token: str) -> dict:
    return {
        "remote_address": f"https://github.com/{repo['github']}.git",
        "remote_username": "x-access-token",
        "remote_password": github_token,
        "interval": "8h",
        "sync_on_commit": True,   # every push to the forge reaches GitHub within seconds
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
    args = ap.parse_args(argv)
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
        if args.command == "import":
            status, _ = call("GET", f"/repos/{org}/{name}")
            if status == 200:
                print(f"{repo['github']}: already on the forge, skipped")
                continue
            status, body = call("POST", "/repos/migrate", import_body(repo, token))
        else:
            status, body = call("POST", f"/repos/{org}/{name}/push_mirrors", push_mirror_body(repo, token))
        ok = status in (200, 201)
        failed += not ok
        result = "ok" if ok else f"FAILED {status} {body.get('message', '')}"
        print(f"{repo['github']}: {args.command} {result}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
