#!/usr/bin/env python3
"""Clear AI-tool names out of branches and file paths as repos move to the forge (15 Dec 2026).

Founder, 15 Dec: "clear all the Codex, Claude, Grok, Anti file paths, it looks a mess". This runs
on the forge copy only; the GitHub copy and its history are never rewritten or deleted, and the
full-history bundles in R2/project files keep every old branch.

  tidy_names.py report REPO [REPO ...]
      Branch prefixes and tool-named paths per repo (checkout or bare clone, read at HEAD).
  tidy_names.py branch-plan REPO --keep-heads a,b [--provenance out.jsonl]
      Which branches the forge keeps, renames or drops. Kept: the default branch, release/*,
      and the heads of open pull requests (renamed work/<slug>). Dropped: everything else
      (merged or stale; their commits stay in the bundles and in refs/pull/N/head).
      --provenance writes one line per renamed or dropped branch: {branch, tip, provider}, so
      the training rule "agent output judges, never trains" keeps working without the prefixes.
  tidy_names.py path-plan REPO
      `git mv` lines for tool-named docs and folders (applied on the forge in one commit per repo,
      with every reference to a moved path updated in the same commit). Product code that integrates a provider
      by name (a customer's ChatGPT/Claude/Grok import, a ChatGPT sign-in) is listed as kept,
      and live public URL paths are listed for a redirect first, never moved blind.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import PurePosixPath

TOOLS = ("claude", "codex", "grok", "anti", "antigravity", "cursor", "copilot", "gemini", "chatgpt")
TOKEN = re.compile(r"(?i)(?<![a-z])(" + "|".join(TOOLS) + r")(?![a-z])")
# Branch prefix -> who wrote it (same map as ops/training/build_history.py branch_provider).
PROVIDER = {"claude": "anthropic", "codex": "openai", "anti": "google", "grok": "xai",
            "cursor": "cursor", "copilot": "github-copilot"}
# Product features named after the provider they connect to: these names are the feature.
KEEP_CODE = re.compile(r"(^|/)(import_(chatgpt|claude|grok)\.py|chatgpt-auth\.ts|test_chatgpt_build_model\.py)$")
# Served at a public URL today: rename only with a redirect in the same change.
PUBLIC = re.compile(r"(^|/)public/")
FOLDER_RENAMES = {"docs/cursor/": "docs/briefs/"}
REMOVE = re.compile(r"(^|/)\.cursor/")


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def branches(repo: str) -> dict[str, str]:
    out = git(repo, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
    return dict(line.split(" ", 1) for line in out.splitlines() if line)


def default_branch(repo: str) -> str:
    return git(repo, "symbolic-ref", "--short", "HEAD").strip()


def paths(repo: str) -> list[str]:
    return git(repo, "ls-tree", "-r", "--name-only", "HEAD").splitlines()


def neutral(name: str) -> str:
    """A path or branch slug with the tool names taken out (and the separators tidied)."""
    out = TOKEN.sub("", name)
    out = re.sub(r"[-_]{2,}", lambda m: m.group(0)[0], out)
    out = re.sub(r"(^|/)[-_]+|[-_]+(?=$|/|\.)", r"\1", out)
    return out.replace("//", "/")


def branch_plan(repo: str, keep_heads: set[str]) -> tuple[list[tuple[str, str, str]], list[dict]]:
    plan, provenance, default = [], [], default_branch(repo)
    taken = set(branches(repo))
    for name, tip in sorted(branches(repo).items()):
        prefix = name.split("/", 1)[0] if "/" in name else ""
        if name == default or name.startswith("release/"):
            plan.append(("keep", name, name))
            continue
        if name in keep_heads:
            slug = neutral(name.split("/", 1)[1] if prefix else name) or "work"
            new = f"work/{slug}"
            while new in taken and new != name:
                new += "-2"
            taken.add(new)
            plan.append(("rename", name, new))
        else:
            plan.append(("drop", name, ""))
        if prefix.lower() in PROVIDER:
            provenance.append({"branch": name, "tip": tip, "provider": PROVIDER[prefix.lower()]})
    return plan, provenance


def path_plan(repo: str) -> list[tuple[str, str, str]]:
    plan = []
    for path in paths(repo):
        if REMOVE.search(path):
            plan.append(("remove", path, ""))
            continue
        moved = path
        for old, new in FOLDER_RENAMES.items():
            if moved.startswith(old):
                moved = new + moved[len(old):]
        if TOKEN.search(path) and KEEP_CODE.search(path):
            plan.append(("keep", path, "product feature named after the provider it connects to"))
            continue
        if TOKEN.search(moved):
            moved = neutral(moved)
        if moved != path:
            plan.append(("redirect" if PUBLIC.search(path) else "move", path, moved))
    return plan


def report(repo: str) -> str:
    counts: dict[str, int] = {}
    for name in branches(repo):
        key = name.split("/", 1)[0] if "/" in name else "(none)"
        counts[key] = counts.get(key, 0) + 1
    tool = sum(n for k, n in counts.items() if k.lower() in PROVIDER)
    moves = path_plan(repo)
    return (f"{repo}: {sum(counts.values())} branches, {tool} named after a tool; "
            f"{sum(1 for m in moves if m[0] in ('move', 'remove'))} paths to move or remove, "
            f"{sum(1 for m in moves if m[0] == 'redirect')} public paths need a redirect, "
            f"{sum(1 for m in moves if m[0] == 'keep')} product files kept")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["report", "branch-plan", "path-plan"])
    ap.add_argument("repos", nargs="+")
    ap.add_argument("--keep-heads", default="")
    ap.add_argument("--provenance")
    args = ap.parse_args(argv)
    if args.command == "report":
        for repo in args.repos:
            print(report(repo))
        return 0
    repo = args.repos[0]
    if args.command == "branch-plan":
        plan, provenance = branch_plan(repo, {h for h in args.keep_heads.split(",") if h})
        for action, old, new in plan:
            print(f"{action}\t{old}\t{new}")
        if args.provenance:
            with open(args.provenance, "w") as out:
                out.writelines(json.dumps(p) + "\n" for p in provenance)
        return 0
    for action, old, new in path_plan(repo):
        print(f"{action}\t{old}\t{new}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
