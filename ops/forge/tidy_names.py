#!/usr/bin/env python3
"""Clear AI-tool names out of branches and file paths as repos move to the forge (15 Dec 2026).

Founder, 15 Dec: "clear all the Codex, Claude, Grok, Anti file paths, it looks a mess". This runs
on the forge copy only; the GitHub copy and its history are never rewritten or deleted, and the
full-history bundles in R2/project files keep every old branch.

  tidy_names.py report REPO [REPO ...]
      Branch prefixes and tool-named paths per repo (checkout or bare clone, read at HEAD).
  tidy_names.py branch-plan REPO --keep-heads a,b [--pins pinned.json] [--provenance out.jsonl]
      Which branches the forge keeps, renames or drops. Kept: the default branch, release/*,
      the heads of open pull requests (renamed work/<slug>), and every branch or commit on the
      pinned allowlist (pinned.json: active handoff branches with no open PR yet, renamed to the
      neutral name the pin gives). Dropped: everything else (merged or stale; their commits stay
      in the bundles and in refs/pull/N/head). A pin that names this repo but matches no branch
      or commit stops the plan (exit 2), so nothing is dropped while a handoff is unaccounted for.
      --provenance writes one line per renamed or dropped branch: {branch, tip, provider}, so
      the training rule "agent output judges, never trains" keeps working without the prefixes.
  tidy_names.py path-plan REPO
      `git mv` lines for tool-named docs and folders (applied on the forge in one commit per repo,
      with every reference to a moved path updated in the same commit). Product code that integrates a provider
      by name (a customer's ChatGPT/Claude/Grok import, a ChatGPT sign-in) is listed as kept,
      and live public URL paths are listed for a redirect first, never moved blind.
  tidy_names.py check-pins REPO [REPO ...] [--pins pinned.json]
      Run before any branch-plan: every pin must match a branch or commit in one of the repos.
  tidy_names.py restore REPO --bundle FILE --sha SHA --as BRANCH
      Bring a dropped branch back from a full-history bundle by its exact tip SHA (from the
      provenance file or the plan). Verifies the bundle, checks the SHA is a commit the bundle
      holds, then creates BRANCH at exactly that SHA. Never moves or overwrites a branch.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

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
PINS = Path(__file__).resolve().parent / "pinned.json"
SHA = re.compile(r"^[0-9a-f]{7,40}$")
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


class PinError(Exception):
    """A pin for this repo matched nothing: the plan must not run."""


def load_pins(path: str | Path | None = None) -> list[dict]:
    return json.loads(Path(path or PINS).read_text())["pins"]


def commit_of(repo: str, ref: str) -> str | None:
    out = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", ref + "^{commit}"],
                         capture_output=True, text=True)
    return out.stdout.strip() or None


def repo_name(repo: str) -> str:
    name = Path(repo).resolve().name
    return name[:-4] if name.endswith(".git") else name


def resolve_pins(repo: str, pins: list[dict], current: dict[str, str]) -> tuple[dict[str, str], list[tuple[str, str]], set[str]]:
    """Pins that apply here -> ({existing branch: neutral name}, [(neutral name, sha) to create],
    {neutral names of the pins that matched}).

    A pin matches a branch by name, or by commit (a full or short SHA equal to a branch tip).
    A commit pin no branch points at still gets a neutral branch at that commit, so it survives.
    """
    keep, create, matched, here = {}, [], set(), repo_name(repo)
    for pin in pins:
        scope = pin.get("repo", "*")
        if scope not in ("*", here):
            continue
        name, want, neutral_name = pin.get("branch"), (pin.get("commit") or "").lower(), pin["as"]
        if want and not SHA.match(want):
            raise PinError(f"pin {neutral_name}: commit {want!r} is not a SHA")
        hits = [b for b, tip in current.items() if (name and b == name) or (want and tip.startswith(want))]
        if hits:
            for b in hits:
                keep[b] = neutral_name if len(hits) == 1 else f"{neutral_name}-{neutral(b.split('/')[-1])}"
            matched.add(neutral_name)
            continue
        sha = commit_of(repo, want) if want else None
        if sha:
            create.append((neutral_name, sha))
            matched.add(neutral_name)
        elif scope == here:
            raise PinError(f"pin {neutral_name} ({name or want}) matches no branch or commit in {here}")
    return keep, create, matched


def branch_plan(repo: str, keep_heads: set[str], pins: list[dict] | None = None) -> tuple[list[tuple[str, str, str]], list[dict]]:
    plan, provenance, default = [], [], default_branch(repo)
    current = branches(repo)
    taken = set(current)
    pinned, create, _ = resolve_pins(repo, pins or [], current)
    reserved = set(pinned.values()) | {new for new, _ in create}
    for name, tip in sorted(current.items()):
        prefix = name.split("/", 1)[0] if "/" in name else ""
        if name == default or name.startswith("release/"):
            plan.append(("keep", name, name))
            continue
        if name in pinned:
            new = pinned[name]
            if new != name and new in taken:
                raise PinError(f"pin name {new} is already a branch in {repo_name(repo)}")
            taken.add(new)
            plan.append(("pin", name, new) if new != name else ("keep", name, name))
        elif name in keep_heads:
            slug = neutral(name.split("/", 1)[1] if prefix else name) or "work"
            new = f"work/{slug}"
            while (new in taken or new in reserved) and new != name:
                new += "-2"
            taken.add(new)
            plan.append(("rename", name, new))
        else:
            plan.append(("drop", name, ""))
        if prefix.lower() in PROVIDER:
            provenance.append({"branch": name, "tip": tip, "provider": PROVIDER[prefix.lower()]})
    for new, sha in create:
        if new in taken:
            raise PinError(f"pin name {new} is already a branch in {repo_name(repo)}")
        taken.add(new)
        plan.append(("create", sha, new))
    return plan, provenance


def check_pins(repos: list[str], pins: list[dict]) -> list[str]:
    """Every pin must land somewhere. Returns one line per problem; empty means safe to plan."""
    found, problems = set(), []
    for repo in repos:
        try:
            found |= resolve_pins(repo, pins, branches(repo))[2]
        except PinError as err:
            problems.append(str(err))
    problems += [f"pin {p['as']} matches no branch or commit in any repo given"
                 for p in pins if p["as"] not in found and p.get("repo", "*") == "*"]
    # Pins find their repo by folder name (tervory-pay or tervory-pay.git): a clone under another
    # name would skip its pins silently, so a pinned repo missing from the run is a problem too.
    names = {repo_name(r) for r in repos}
    problems += [f"pin {p['as']} is for {p['repo']}, which is not among the repos given (check the folder name)"
                 for p in pins if p.get("repo", "*") not in ("*", *names)]
    return problems


def restore(repo: str, bundle: str, sha: str, branch: str) -> str:
    """Create `branch` at exactly `sha`, taking the objects from a full-history bundle."""
    sha = sha.lower()
    if not SHA.match(sha) or len(sha) != 40:
        raise ValueError("restore needs the full 40-character SHA, as the provenance file gives it")
    if subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", "refs/heads/" + branch],
                      capture_output=True).returncode == 0:
        raise ValueError(f"{branch} already exists; restore never moves a branch")
    git(repo, "bundle", "verify", "-q", str(Path(bundle).resolve()))
    tips = [line.split()[0] for line in git(repo, "bundle", "unbundle", str(Path(bundle).resolve())).splitlines() if line]
    if commit_of(repo, sha) != sha:
        raise ValueError(f"{sha} is not a commit in {bundle}")
    if not any(subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", sha, t]).returncode == 0 for t in tips):
        raise ValueError(f"{sha} is not reachable from any ref in {bundle}")
    git(repo, "update-ref", "refs/heads/" + branch, sha, "")   # "" = create only, fail if it exists
    return sha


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
    ap.add_argument("command", choices=["report", "branch-plan", "path-plan", "restore", "check-pins"])
    ap.add_argument("repos", nargs="+")
    ap.add_argument("--keep-heads", default="")
    ap.add_argument("--pins", default=str(PINS))
    ap.add_argument("--provenance")
    ap.add_argument("--bundle")
    ap.add_argument("--sha")
    ap.add_argument("--as", dest="as_branch")
    args = ap.parse_args(argv)
    if args.command == "check-pins":
        problems = check_pins(args.repos, load_pins(args.pins))
        for problem in problems:
            print(f"STOP: {problem}", file=sys.stderr)
        return 2 if problems else 0
    if args.command == "restore":
        if not (args.bundle and args.sha and args.as_branch):
            ap.error("restore needs --bundle, --sha and --as")
        print(f"restored {args.as_branch} at {restore(args.repos[0], args.bundle, args.sha, args.as_branch)}")
        return 0
    if args.command == "report":
        for repo in args.repos:
            print(report(repo))
        return 0
    repo = args.repos[0]
    if args.command == "branch-plan":
        try:
            plan, provenance = branch_plan(repo, {h for h in args.keep_heads.split(",") if h}, load_pins(args.pins))
        except PinError as err:
            print(f"STOP: {err}", file=sys.stderr)
            return 2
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
