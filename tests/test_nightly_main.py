"""Exercise nightly planning and incident reconciliation without a network."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("nightly_main", ROOT / ".github/scripts/nightly_main.py")
nightly = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nightly)


@pytest.mark.parametrize(("successful", "expected"), [
    ([], "true"), ([{"head_sha": "current"}], "false"), ([{"head_sha": "earlier"}], "true"),
])
def test_plan_uses_only_successful_nightly_main_runs(monkeypatch, tmp_path, successful, expected):
    def fake_gh(*args):
        assert args == ("api", nightly.REPO + "/actions/workflows/nightly-main.yml/runs"
                        "?branch=main&status=success&per_page=1")
        return json.dumps({"workflow_runs": successful})

    monkeypatch.setattr(nightly, "gh", fake_gh)
    monkeypatch.setenv("GITHUB_SHA", "current")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    nightly.main("plan")
    green = successful[0]["head_sha"] if successful else ""
    assert (tmp_path / "outputs").read_text().splitlines() == [f"run={expected}", f"green={green}"]


def test_one_issue_across_failures_recovery_and_recurrence(monkeypatch):
    issues = [{"number": 1, "title": "Main is red: tank (3)", "body": "Human triage", "state": "open"},
              {"number": 2, "body": nightly.MARKER, "pull_request": {}, "state": "open"}]
    writes = []

    def fake_gh(*args, payload=None):
        if "--paginate" in args:
            assert "creator=github-actions%5Bbot%5D&state=all" in args[2]
            return "\n".join(json.dumps(issue) for issue in issues)
        _, _, method, endpoint, _, _ = args
        writes.append(method)
        if method == "POST":
            assert endpoint == nightly.REPO + "/issues"
            issues.append({"number": 3, "state": "open", **payload})
        else:
            assert method == "PATCH" and endpoint == nightly.REPO + "/issues/3"
            issues[-1].update(payload)
        return ""

    monkeypatch.setattr(nightly, "gh", fake_gh)
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://example.org")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("LAST_GREEN", "abc")
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_SHA", "def")
    for result, shard in [("success", ""), ("failure", "tank (3)"), ("failure", "tank (7)"),
                          ("success", ""), ("success", ""), ("failure", "workspace")]:
        monkeypatch.setenv("SUITE_RESULT", result)
        monkeypatch.setattr(nightly, "failure_report", lambda *args, shard=shard: (f"Main is red: {shard}", nightly.MARKER))
        nightly.report()
        if len(issues) > 2:
            assert issues[2]["state"] == ("closed" if result == "success" else "open")
            if result == "failure":
                assert issues[2]["title"] == f"Main is red: {shard}"
    assert writes == ["POST", "PATCH", "PATCH", "PATCH"]
    assert len(issues) == 3 and issues[0]["state"] == "open"


def test_report_lists_failed_cases_steps_and_first_parent_merges(monkeypatch):
    def job(name, step):
        return {"id": 9, "name": "suite / " + name, "conclusion": "failure", "run_attempt": 2,
                "html_url": "https://example.org/job", "steps": [{"name": step, "conclusion": "failure"}]}

    def fake_gh(*args):
        if args[:2] == ("api", "--paginate"):
            if "/jobs?" in args[2]:
                rows = [job("tank (3)", "Full offline test suite"), job("workspace", "Build"),
                        job("ci-ok", "Required jobs")]
            else:
                assert "/artifacts?" in args[2]
                rows = [{"name": "nightly-tests-tank-3-2", "expired": False}]
            return "\n".join(json.dumps(row) for row in rows)
        if args == ("api", nightly.REPO + "/actions/jobs/9/logs"):
            return "timestamp FAIL: test_build (tests.Build)\ntimestamp   at /checkout/tests/build.cjs:12:1"
        assert args[:-1] == ("run", "download", "17", "--name", "nightly-tests-tank-3-2", "--dir")
        (Path(args[-1]) / "main.xml").write_text(
            '<testsuite><testcase classname="tests.test_count" name="test_budget"><failure/></testcase>'
            '<testcase name="test_setup"><error/></testcase><testcase name="ok"/>'
            '<testcase name="optional"><skipped/></testcase><testcase name="xml_only"><failure/></testcase></testsuite>')
        (Path(args[-1]) / "main.json").write_text(json.dumps({
            "cases": {"tests.test_count::test_budget": "FAILED", "test_setup": "FAILED"}}))
        (Path(args[-1]) / "core.json").write_text(json.dumps({
            "cases": {"tests/core.py::test_gate": "FAIL"}, "collection_errors": ["tests/broken.py"]}))
        return ""

    def fake_git(cmd, text):
        assert cmd == ["git", "log", "--first-parent", "--merges", "--format=%h %s", "old..new"]
        return "123 Merge pull request #814\n"

    monkeypatch.setattr(nightly, "gh", fake_gh)
    monkeypatch.setattr(subprocess, "check_output", fake_git)
    title, body = nightly.failure_report("17", "https://example.org/repo", "old", "new")
    assert title == "Main is red: tank (3), workspace"
    for fragment in ("tests.test_count::test_budget", "test_setup", "tests/core.py::test_gate",
                     "tests/broken.py", "workspace: test_build (tests.Build)", "tests/build.cjs", "Build", "Merge pull request #814", "/compare/old...new"):
        assert fragment in body
    assert all(absent not in body for absent in ("optional", "ci-ok", "xml_only"))


def test_nightly_calls_pr_workflow_only_for_changed_main():
    config = yaml.safe_load((ROOT / ".github/workflows/nightly-main.yml").read_text())
    assert set(config[True]) == {"schedule", "workflow_dispatch"}
    assert config["concurrency"]["cancel-in-progress"] is True
    plan, suite, report = (config["jobs"][j] for j in ("plan", "suite", "report"))
    assert plan["if"] == "github.ref == 'refs/heads/main'"
    assert suite["needs"] == "plan" and suite["if"] == "needs.plan.outputs.run == 'true'"
    assert suite["uses"] == "./.github/workflows/ci.yml" and suite["with"]["nightly"] is True
    assert "needs.plan.outputs.run == 'true'" in report["if"] and "!cancelled()" in report["if"]
    assert report["permissions"]["issues"] == "write"


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_pytest_summary_records_real_failures_and_collection_errors(tmp_path, monkeypatch, workers):
    monkeypatch.setenv("PYTHONPATH", str(ROOT / ".github/scripts"))
    (tmp_path / "test_example.py").write_text(
        "import pytest\n"
        "@pytest.fixture\ndef setup_error(): raise ValueError('fixture')\n"
        "def test_setup(setup_error): pass\n"
        "class TestCases:\n"
        "    @pytest.mark.parametrize('value', ['a::b'])\n"
        "    def test_failed(self, value): assert not value\n"
        "def test_passed(): pass\n")
    (tmp_path / "test_collection.py").write_text("raise ValueError('collection')\n")
    junit = tmp_path / "evidence/main.xml"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *workers, "-p", "nightly_pytest", "--continue-on-collection-errors",
         f"--junitxml={junit}", "-q"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
    assert junit.is_file()
    assert nightly.test_names(junit.parent) == {
        "test_collection", "test_example::test_setup", "test_example.TestCases::test_failed[a::b]"}


@pytest.mark.parametrize("report_skips", [False, True])
def test_skip_evidence_matches_command_acceptance_gate(tmp_path, monkeypatch, report_skips):
    monkeypatch.syspath_prepend(str(ROOT / ".github/scripts"))
    from nightly_pytest import Summary

    summary = Summary(tmp_path / "results.json", report_skips)
    summary.pytest_runtest_logreport(SimpleNamespace(
        failed=False, skipped=True, nodeid="tests/test_cli.py::test_device", outcome="skipped"))
    summary.pytest_sessionfinish()
    assert nightly.test_names(tmp_path) == ({"tests.test_cli::test_device"} if report_skips else set())
