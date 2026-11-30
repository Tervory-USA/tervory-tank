"""The branch-cleanup rule, proven on fixture branches and pull requests before it touches anything."""
from __future__ import annotations

import importlib.util
import io
import sys
import urllib.error
from email.message import Message
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("branch_cleanup", ROOT / ".github/scripts/branch_cleanup.py")
bc = importlib.util.module_from_spec(_SPEC)
sys.modules["branch_cleanup"] = bc  # dataclasses look their module up here
_SPEC.loader.exec_module(bc)

REPO = "Tervory-AI/tervory-tank"
FORK = "someone/tervory-tank"


def pull(number, ref, sha, *, state="closed", merged=False, repo=REPO):
    return bc.Pull(number, ref, sha, repo, state, merged)


BRANCHES = [
    bc.Branch("main", "m1", False),                    # default
    bc.Branch("release", "r1", True),                  # protected, even with a merged PR at its tip
    bc.Branch("claude/merged", "a1", False),           # merged at its tip: delete
    bc.Branch("claude/also-closed", "b1", False),      # one closed, one merged at tip: delete
    bc.Branch("claude/open", "c1", False),             # open (and an older merged PR at the tip)
    bc.Branch("claude/pushed-after", "d2", False),     # merged at d1, tip is now d2
    bc.Branch("claude/closed", "e1", False),           # closed without merging
    bc.Branch("claude/none", "f1", False),             # no pull request at all
    bc.Branch("claude/fork-only", "g1", False),        # merged PR with same name and sha, but from a fork
]
PULLS = [
    pull(1, "release", "r1", merged=True),
    pull(2, "claude/merged", "a1", merged=True),
    pull(3, "claude/also-closed", "b0"),
    pull(4, "claude/also-closed", "b1", merged=True),
    pull(5, "claude/open", "c1", merged=True),
    pull(6, "claude/open", "c1", state="open"),
    pull(7, "claude/pushed-after", "d1", merged=True),
    pull(8, "claude/closed", "e1"),
    pull(9, "claude/fork-only", "g1", merged=True, repo=FORK),
    pull(10, "main", "m1", merged=True),
]


def test_only_branches_merged_at_their_tip_are_deleted_and_every_other_case_is_left_with_its_reason():
    delete, left = bc.select(BRANCHES, PULLS, repo=REPO, default_branch="main")
    assert [b.name for b in delete] == ["claude/also-closed", "claude/merged"]
    assert {b.name: reason for b, reason in left} == {
        "main": bc.DEFAULT,
        "release": bc.PROTECTED,
        "claude/open": bc.OPEN,
        "claude/pushed-after": bc.PUSHED_AFTER_MERGE,
        "claude/closed": bc.CLOSED_UNMERGED,
        "claude/none": bc.NO_PULL_REQUEST,
        "claude/fork-only": bc.NO_PULL_REQUEST,  # a fork's pull request is not this repository's
    }
    assert len(delete) + len(left) == len(BRANCHES)


def test_list_summary_deletes_nothing_and_counts_every_reason():
    delete, left = bc.select(BRANCHES, PULLS, repo=REPO, default_branch="main")
    text = bc.summary("list", delete, left)
    assert "Would delete: **2**. Nothing was deleted." in text
    assert "Left: **7**" in text
    for line in ("- default branch: 1", "- protected: 1", "- open: 1", "- pushed to after merge: 1",
                 "- closed without merging: 1", "- no pull request: 2"):
        assert line in text
    assert "| `claude/pushed-after` | pushed to after merge |" in text
    assert "- `claude/merged`" in text


def test_delete_keeps_going_past_a_failure_and_reports_it(monkeypatch):
    calls = []

    def fake_request(method, path, token):
        calls.append((method, path))
        if path.endswith("/broken"):
            raise urllib.error.HTTPError(path, 422, "Reference does not exist", Message(), io.BytesIO(b""))
        return 204, None

    monkeypatch.setattr(bc, "_request", fake_request)
    branches = [bc.Branch("claude/a", "1", False), bc.Branch("claude/broken", "2", False),
                bc.Branch("x/y#z", "3", False)]
    deleted, failures = bc.remove(REPO, branches, "token", pause=0)
    assert deleted == ["claude/a", "x/y#z"]
    assert failures == [("claude/broken", "HTTP 422")]
    assert calls == [("DELETE", f"/repos/{REPO}/git/refs/heads/claude/a"),
                     ("DELETE", f"/repos/{REPO}/git/refs/heads/claude/broken"),
                     ("DELETE", f"/repos/{REPO}/git/refs/heads/x/y%23z")]
    text = bc.summary("delete", branches, [], deleted, failures)
    assert "Qualified to delete: **3**. Deleted: **2**. Failed: **1**." in text
    assert "| `claude/broken` | HTTP 422 |" in text


def test_delete_stops_at_the_hourly_limit_and_reports_the_rest_as_not_tried(monkeypatch):
    def fake_request(method, path, token):
        headers = Message()
        headers["X-RateLimit-Remaining"] = "0"
        raise urllib.error.HTTPError(path, 403, "rate limit", headers, io.BytesIO(b""))

    monkeypatch.setattr(bc, "_request", fake_request)
    branches = [bc.Branch(f"claude/{n}", str(n), False) for n in range(3)]
    deleted, failures = bc.remove(REPO, branches, "token", pause=0)
    assert deleted == []
    assert failures == [("claude/0", "HTTP 403"), ("claude/1", "not tried: hourly API limit reached"),
                        ("claude/2", "not tried: hourly API limit reached")]


def test_list_mode_never_calls_delete(monkeypatch):
    seen = []

    def fake_request(method, path, token):
        seen.append(method)
        if path == f"/repos/{REPO}":
            return 200, {"default_branch": "main"}
        if path.startswith(f"/repos/{REPO}/branches"):
            return 200, [{"name": b.name, "commit": {"sha": b.sha}, "protected": b.protected} for b in BRANCHES]
        return 200, [{"number": p.number, "state": p.state, "merged_at": "2026-11-30" if p.merged else None,
                      "head": {"ref": p.head_ref, "sha": p.head_sha, "repo": {"full_name": p.head_repo}}}
                     for p in PULLS]

    monkeypatch.setattr(bc, "_request", fake_request)
    monkeypatch.setenv("BRANCH_CLEANUP_MODE", "list")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert bc.main() == 0
    assert set(seen) == {"GET"}
