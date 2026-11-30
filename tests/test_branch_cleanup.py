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


def _workflow():
    import yaml
    data = yaml.safe_load((ROOT / ".github/workflows/branch-cleanup.yml").read_text())
    return data, data.get("on", data.get(True))


def test_products_can_call_the_workflow_with_the_same_mode_and_its_own_run_is_kept():
    data, triggers = _workflow()
    assert set(triggers) == {"workflow_dispatch", "workflow_call"}
    dispatch = triggers["workflow_dispatch"]["inputs"]["mode"]
    assert dispatch["type"] == "choice" and dispatch["options"] == ["list", "delete"] and dispatch["default"] == "list"
    call = triggers["workflow_call"]
    assert call["inputs"]["mode"] == {"description": dispatch["description"], "type": "string", "default": "list"}
    # A call is pinned: it names the Tank commit the rule is read from, and checks it is one.
    assert call["inputs"]["tank_ref"]["required"] is True and call["inputs"]["tank_ref"]["type"] == "string"
    # The only secret is the organisation's existing Tank read token, as product-image.yml uses.
    assert call["secrets"] == {"TANK_READ_TOKEN": {"required": True}}
    assert data["permissions"] == {"contents": "write", "pull-requests": "read"}
    steps = data["jobs"]["cleanup"]["steps"]
    check = next(step for step in steps if step["name"] == "Check the pinned Tank commit")
    assert "^[0-9a-f]{40}$" in check["run"] and check["if"] == "inputs.tank_ref"
    assert steps[-1]["run"] == "python3 tank/.github/scripts/branch_cleanup.py"


def test_a_call_acts_on_the_calling_repository_with_its_own_token_and_reads_only_the_rule_from_tank():
    data, _ = _workflow()
    job = data["jobs"]["cleanup"]
    # In a called workflow github.repository and github.token are the caller's.
    assert job["env"] == {"BRANCH_CLEANUP_MODE": "${{ inputs.mode }}", "GITHUB_TOKEN": "${{ github.token }}",
                          "GITHUB_REPOSITORY": "${{ github.repository }}"}
    called = next(step for step in job["steps"] if step.get("if") == "inputs.tank_ref" and "uses" in step)
    assert called["with"] == {
        "repository": "Tervory-AI/tervory-tank", "ref": "${{ inputs.tank_ref }}",
        "token": "${{ secrets.TANK_READ_TOKEN }}", "persist-credentials": False, "path": "tank",
        "sparse-checkout": ".github/scripts/branch_cleanup.py", "sparse-checkout-cone-mode": False}
    own = next(step for step in job["steps"] if step.get("if") == "${{ !inputs.tank_ref }}")
    assert "repository" not in own["with"] and "token" not in own["with"]
    # The Tank read token reaches the checkout only, never the step that calls GitHub's API.
    for step in job["steps"]:
        if step is not called:
            assert "TANK_READ_TOKEN" not in str(step)
    assert "tervory-tank" not in str(job["env"])


def test_the_rule_acts_on_the_repository_it_is_given_and_its_own_default_branch(monkeypatch):
    product = "Tervory-AI/tervory-zinzan"
    seen = []

    def fake_request(method, path, token):
        seen.append((method, path, token))
        if method == "DELETE":
            return 204, None
        if path == f"/repos/{product}":
            return 200, {"default_branch": "claude/zinzan-start"}
        if path.startswith(f"/repos/{product}/branches"):
            return 200, [{"name": "claude/zinzan-start", "commit": {"sha": "z1"}, "protected": False},
                         {"name": "main", "commit": {"sha": "m1"}, "protected": False},
                         {"name": "claude/done", "commit": {"sha": "d1"}, "protected": False}]
        assert path.startswith(f"/repos/{product}/pulls")
        return 200, [{"number": 1, "state": "closed", "merged_at": "2026-11-30",
                      "head": {"ref": ref, "sha": sha, "repo": {"full_name": product}}}
                     for ref, sha in (("main", "m1"), ("claude/done", "d1"))]

    monkeypatch.setattr(bc, "_request", fake_request)
    monkeypatch.setenv("BRANCH_CLEANUP_MODE", "delete")
    monkeypatch.setenv("GITHUB_REPOSITORY", product)
    monkeypatch.setenv("GITHUB_TOKEN", "caller-job-token")
    monkeypatch.setattr(bc.time, "sleep", lambda seconds: None)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert bc.main() == 0
    assert all(path.startswith(f"/repos/{product}") and token == "caller-job-token" for _, path, token in seen)
    # "main" is not Zin.Zan's default branch, so it qualifies like any merged branch; its default is kept.
    deletes = [path for method, path, _ in seen if method == "DELETE"]
    assert deletes == [f"/repos/{product}/git/refs/heads/claude/done", f"/repos/{product}/git/refs/heads/main"]
