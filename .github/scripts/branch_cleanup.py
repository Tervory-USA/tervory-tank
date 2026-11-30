"""Delete branches whose exact tip was merged through a pull request; list everything else.

Run by .github/workflows/branch-cleanup.yml (by hand only). A branch is deleted only when all are true:
- it is not the repository's default branch;
- it is not protected;
- no open pull request uses it as head;
- a merged pull request from this same repository has head ref equal to the branch name and head sha
  equal to the branch's current tip.
Anything else is left, with one reason. mode "list" deletes nothing.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass

API = "https://api.github.com"

DEFAULT = "default branch"
PROTECTED = "protected"
OPEN = "open"
PUSHED_AFTER_MERGE = "pushed to after merge"
CLOSED_UNMERGED = "closed without merging"
NO_PULL_REQUEST = "no pull request"
# One reason per branch, first that applies.
REASONS = (DEFAULT, PROTECTED, OPEN, PUSHED_AFTER_MERGE, CLOSED_UNMERGED, NO_PULL_REQUEST)


@dataclass(frozen=True)
class Branch:
    name: str
    sha: str
    protected: bool


@dataclass(frozen=True)
class Pull:
    number: int
    head_ref: str
    head_sha: str
    head_repo: str  # owner/name of the head repository; "" when that repository is gone
    state: str  # open or closed
    merged: bool


def select(branches: list[Branch], pulls: list[Pull], *, repo: str, default_branch: str
           ) -> tuple[list[Branch], list[tuple[Branch, str]]]:
    """Return (branches to delete, [(branch left, reason)]). Pure: reads nothing, deletes nothing."""
    own: dict[str, list[Pull]] = {}
    for pull in pulls:
        if pull.head_repo.lower() == repo.lower():
            own.setdefault(pull.head_ref, []).append(pull)
    delete: list[Branch] = []
    left: list[tuple[Branch, str]] = []
    for branch in sorted(branches, key=lambda b: b.name):
        mine = own.get(branch.name, [])
        merged_at_tip = any(p.merged and p.head_sha == branch.sha for p in mine)
        if branch.name == default_branch:
            left.append((branch, DEFAULT))
        elif branch.protected:
            left.append((branch, PROTECTED))
        elif any(p.state == "open" for p in mine):
            left.append((branch, OPEN))
        elif merged_at_tip:
            delete.append(branch)
        elif any(p.merged for p in mine):
            left.append((branch, PUSHED_AFTER_MERGE))
        elif mine:
            left.append((branch, CLOSED_UNMERGED))
        else:
            left.append((branch, NO_PULL_REQUEST))
    return delete, left


def summary(mode: str, delete: list[Branch], left: list[tuple[Branch, str]],
            deleted: list[str] | None = None, failures: list[tuple[str, str]] | None = None) -> str:
    counts = Counter(reason for _, reason in left)
    lines = [f"## Branch cleanup ({mode})", ""]
    if mode == "list":
        lines.append(f"Would delete: **{len(delete)}**. Nothing was deleted.")
    else:
        lines.append(f"Qualified to delete: **{len(delete)}**. Deleted: **{len(deleted or [])}**. "
                     f"Failed: **{len(failures or [])}**.")
    lines += ["", f"Left: **{len(left)}**", ""]
    lines += [f"- {reason}: {counts[reason]}" for reason in REASONS if counts[reason]]
    if failures:
        lines += ["", "### Failures", "", "| Branch | Error |", "| --- | --- |"]
        lines += [f"| `{name}` | {error} |" for name, error in failures]
    lines += ["", "### Branches left", "", "| Branch | Reason |", "| --- | --- |"]
    lines += [f"| `{branch.name}` | {reason} |" for branch, reason in left]
    if mode == "list":
        lines += ["", "### Branches that would be deleted", ""]
        lines += [f"- `{branch.name}`" for branch in delete]
    return "\n".join(lines) + "\n"


def _request(method: str, path: str, token: str) -> tuple[int, object]:
    request = urllib.request.Request(API + path, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "tervory-branch-cleanup",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        return response.status, (json.loads(body) if body else None)


def _pages(path: str, token: str) -> list[dict]:
    items: list[dict] = []
    page = 1
    while True:
        joiner = "&" if "?" in path else "?"
        _, batch = _request("GET", f"{path}{joiner}per_page=100&page={page}", token)
        assert isinstance(batch, list)
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def fetch(repo: str, token: str) -> tuple[str, list[Branch], list[Pull]]:
    _, info = _request("GET", f"/repos/{repo}", token)
    assert isinstance(info, dict)
    branches = [Branch(b["name"], b["commit"]["sha"], bool(b.get("protected")))
                for b in _pages(f"/repos/{repo}/branches", token)]
    pulls = [Pull(p["number"], p["head"]["ref"], p["head"]["sha"],
                  (p["head"].get("repo") or {}).get("full_name") or "", p["state"], bool(p.get("merged_at")))
             for p in _pages(f"/repos/{repo}/pulls?state=all", token)]
    return str(info["default_branch"]), branches, pulls


def remove(repo: str, branches: list[Branch], token: str, *, pause: float = 1.0
           ) -> tuple[list[str], list[tuple[str, str]]]:
    """Delete each branch; one failure never stops the rest.

    GitHub asks for about a second between write requests, and the job token has an hourly limit.
    If that limit runs out, the branches not yet tried are reported as failures; a later run picks
    them up, because they still qualify.
    """
    deleted: list[str] = []
    failures: list[tuple[str, str]] = []
    for index, branch in enumerate(branches):
        ref = urllib.parse.quote(branch.name, safe="/")
        try:
            _request("DELETE", f"/repos/{repo}/git/refs/heads/{ref}", token)
            deleted.append(branch.name)
        except urllib.error.HTTPError as error:
            failures.append((branch.name, f"HTTP {error.code}"))
            if error.code in (403, 429) and error.headers.get("X-RateLimit-Remaining") == "0":
                failures += [(rest.name, "not tried: hourly API limit reached") for rest in branches[index + 1:]]
                break
        except (urllib.error.URLError, OSError) as error:
            failures.append((branch.name, str(error)[:200]))
        time.sleep(pause)
    return deleted, failures


def main() -> int:
    mode = os.environ.get("BRANCH_CLEANUP_MODE", "list")
    if mode not in ("list", "delete"):
        print(f"mode must be list or delete, not {mode!r}", file=sys.stderr)
        return 2
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    default_branch, branches, pulls = fetch(repo, token)
    delete, left = select(branches, pulls, repo=repo, default_branch=default_branch)
    deleted, failures = remove(repo, delete, token) if mode == "delete" else (None, None)
    text = summary(mode, delete, left, deleted, failures)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(text)
    counts = Counter(reason for _, reason in left)
    print(f"{mode}: {len(delete)} qualify; left {len(left)} "
          + ", ".join(f"{reason} {counts[reason]}" for reason in REASONS if counts[reason])
          + (f"; deleted {len(deleted or [])}, failed {len(failures or [])}" if mode == "delete" else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
