"""Tervory's own build as training data: the collector (ops/training/build_history.py) and
Tank's ingest (tank/build_history.py). Offline: fake GitHub, fake storage, fake connection."""
import asyncio
import importlib.util
import io
import json
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_history_collector", ROOT / "ops/training/build_history.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)

import build_history  # tank/


def test_scrub_cuts_credential_lines_and_private_keys_but_keeps_code():
    key = "ghp_" + "A" * 36
    text = "def add(a, b):\n    return a + b\nTOKEN = '" + key + "'\n" + \
        "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----\nok"
    out = collector.scrub(text)
    assert key not in out and "abc" not in out
    assert "return a + b" in out and out.endswith("ok")
    assert collector.scrub("password = 'correct-horse-battery'") == "[redacted]"
    assert collector.scrub("hf_" + "x" * 34) == "[redacted]"


def test_reverted_prs_are_found_from_the_revert_title_or_body():
    prs = [{"number": 7, "title": "Add the thing", "merged_at": "x", "body": ""},
           {"number": 9, "title": 'Revert "Add the thing"', "merged_at": "y", "body": "Reverts Tervory-USA/x#7"},
           {"number": 11, "title": "Fix", "merged_at": "z", "body": "This reverts pull request #3"},
           {"number": 12, "title": 'Revert "Never merged"', "merged_at": None, "body": "reverts #5"}]
    assert collector.reverted_numbers(prs) == {7, 3}


class FakeGitHub:
    """Answers the REST paths the collector uses, from a dict."""
    def __init__(self, answers):
        self.answers, self.calls = answers, 0

    def get(self, path, params=None):
        self.calls += 1
        return self.answers.get(path)

    def pages(self, path, params=None, limit=100000):
        self.calls += 1
        return list(self.answers.get(path, []))[:limit]


def fake_repo():
    repo = "Tervory-USA/tervory-pay"
    pr = {"number": 4, "title": "Finance archive v22", "body": "Build the archive.\napi_key = 'abcdefghijklmnop1234'",
          "user": {"login": "claude"}, "merged_at": "2026-12-14T01:00:00Z", "closed_at": "2026-12-14T01:00:00Z",
          "created_at": "2026-12-14T00:00:00Z", "updated_at": "2026-12-14T01:00:00Z", "html_url": "u",
          "merged_by": {"login": "zenascapetown-code"}, "merge_commit_sha": "m1",
          "base": {"ref": "main", "sha": "p0"}, "head": {"ref": "claude/archive"}}
    lock = {**pr, "number": 5, "title": "Lock rig at abc", "head": {"ref": "lock/rig-abc"}}
    answers = {
        f"/repos/{repo}/pulls": [pr, lock],
        f"/repos/{repo}/pulls/4": pr,
        f"/repos/{repo}/pulls/4/files": [{"filename": "zinzan_pay/archive.py", "status": "modified",
                                           "patch": "@@\n-x = 1\n+x = 2", "additions": 1, "deletions": 1}],
        f"/repos/{repo}/pulls/4/commits": [
            {"sha": "c1", "commit": {"message": "first", "committer": {"date": "2026-12-14T00:10:00Z"}}},
            {"sha": "c2", "commit": {"message": "fix ci", "committer": {"date": "2026-12-14T00:30:00Z"}}}],
        f"/repos/{repo}/commits/c1/check-runs": {"check_runs": [
            {"name": "check", "conclusion": "failure", "output": {"title": "1 test failed", "summary": "AssertionError"}}]},
        f"/repos/{repo}/commits/c2/check-runs": {"check_runs": [{"name": "check", "conclusion": "success"}]},
        f"/repos/{repo}/commits/c2": {"commit": {"message": "fix ci"}, "files": [
            {"filename": "zinzan_pay/archive.py", "status": "modified", "patch": "@@\n-x = 2\n+x = 3"}]},
        f"/repos/{repo}/pulls/4/comments": [
            {"id": 1, "user": {"login": "zenascapetown-code"}, "created_at": "2026-12-14T00:20:00Z",
             "path": "zinzan_pay/archive.py", "body": "Use 3, not 2.", "diff_hunk": "@@ x"}],
        f"/repos/{repo}/issues/4/comments": [{"id": 2, "user": {"login": "zenascapetown-code"}, "body": "Ship it."},
                                             {"id": 3, "user": {"login": "someone"}, "body": "noise"}],
        f"/repos/{repo}/pulls/4/reviews": [],
    }
    return repo, answers


def test_collect_writes_every_kind_of_record_and_skips_lock_prs(tmp_path):
    repo, answers = fake_repo()
    summary = collector.collect(FakeGitHub(answers), "Tervory-USA", tmp_path, only=["tervory-pay"])
    lines = [json.loads(line) for name in summary["parts"] for line in (tmp_path / name).read_text().splitlines()]
    kinds = sorted(r["task_type"] for r in lines)
    assert kinds == ["opli.ci_fix", "opli.founder_correction", "opli.founder_correction",
                     "opli.pr_change", "opli.review_fix", "opli.shadow_task"]
    assert all(r["pr"] == 4 for r in lines)  # the lock PR taught nothing
    change = next(r for r in lines if r["task_type"] == "opli.pr_change")
    assert change["approved_by"] == "merged by zenascapetown-code" and change["licence"] == "Tervory-owned source"
    assert "abcdefghijklmnop1234" not in json.dumps(lines)  # the api_key line in the body was cut
    shadow = next(r for r in lines if r["task_type"] == "opli.shadow_task")
    assert shadow["shadow_product"] == "payco" and shadow["input"]["parent"] == "p0"
    fix = next(r for r in lines if r["task_type"] == "opli.ci_fix")
    assert fix["input"]["failing_checks"][0]["title"] == "1 test failed" and fix["output"]["commit"] == "c2"
    review = next(r for r in lines if r["task_type"] == "opli.review_fix")
    assert review["input"]["comment"] == "Use 3, not 2." and review["output"]["commit"] == "c2"
    assert {r["output"]["text"] for r in lines if r["task_type"] == "opli.founder_correction"} == {"Use 3, not 2.", "Ship it."}
    assert summary["records"] == 6


def test_redact_replaces_what_gitleaks_found(tmp_path):
    secret = "Zq8" + "x" * 30
    (tmp_path / "part-0001.jsonl").write_text(json.dumps({"input": {"body": "k=" + secret}}) + "\n")
    (tmp_path / "summary.json").write_text("{}")
    report = tmp_path / "report.json"
    report.write_text(json.dumps([{"File": str(tmp_path / "part-0001.jsonl"), "Secret": secret}]))
    assert collector.redact(tmp_path, report) == 1
    assert secret not in (tmp_path / "part-0001.jsonl").read_text()
    assert json.loads((tmp_path / "summary.json").read_text())["counts"]["gitleaks_redacted"] == 1


def record(**changes):
    base = {"tenant_id": str(build_history.PLATFORM), "task_type": "opli.pr_change", "licence": "Tervory-owned source",
            "source_ref": "tervory-pay#4:m1", "input": {"title": "t"}, "output": {"files": []},
            "approved_by": "merged by x", "polarity": "positive", "public": False, "client_matter": False}
    return {**base, **changes}


def test_admit_takes_only_our_own_known_clean_rows():
    assert build_history.admit(record())["source"] == "build.pr_change"
    negative = build_history.admit(record(task_type="opli.pr_reverted", polarity="negative"))
    assert (negative["active"], negative["polarity"]) == (False, "negative")
    for bad in (record(tenant_id=str(uuid.uuid4())), record(task_type="rig.quote"), record(licence="Client"),
                record(public=True), record(client_matter=True), record(source_ref=""),
                record(output={"text": "token: ghp_" + "B" * 36})):
        assert build_history.admit(bad) is None


class FakeConn:
    def __init__(self, done=()):
        self.done, self.pairs, self.parts = set(done), [], {}

    async def execute(self, sql, *args):
        if "INSERT INTO tank.training_pairs" in sql:
            self.pairs.append(args)
        elif "INSERT INTO tank.build_history_parts" in sql:
            self.parts[args[0]] = args[1:]

    async def fetch(self, sql, *args):
        return [{"name": n} for n in self.done]

    def transaction(self):
        class T:
            async def __aenter__(self_inner):
                return None

            async def __aexit__(self_inner, *exc):
                return False
        return T()


class FakeStore:
    region = "us-east"

    def __init__(self, objects):
        self.objects_ = objects

    async def objects(self, tenant, category):
        assert (tenant, category) == (str(build_history.PLATFORM), "training")
        return [{"key": f"us-east/{tenant}/training/{n}", "size_bytes": len(b)} for n, b in self.objects_.items()]

    async def get(self, tenant, category, name):
        return self.objects_[name]


def test_collect_drains_each_new_part_once():
    good = json.dumps(record()) + "\n" + json.dumps(record(source_ref="x#1:y", tenant_id=str(uuid.uuid4()))) + "\n"
    store = FakeStore({"build-history/20261214T2030Z-1/part-0001.jsonl": good.encode(),
                       "build-history/20261214T2000Z-0/part-0001.jsonl": b"",
                       "build-history/notes.txt": b"ignored"})
    conn = FakeConn(done={"build-history/20261214T2000Z-0/part-0001.jsonl"})
    totals = asyncio.run(build_history.collect(conn, "us-east", storage=store))
    assert totals == {"parts": 1, "rows": 1, "dropped": 1}
    assert conn.parts == {"build-history/20261214T2030Z-1/part-0001.jsonl": (1, 1)}
    assert asyncio.run(build_history.collect(conn, "za", storage=store)) == {}
