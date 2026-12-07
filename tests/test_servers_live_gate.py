"""Timed checks that need servers wait for the repository variable SERVERS_LIVE.

With it unset a scheduled run stops at the servers job, green, says why and opens no issue.
A run by hand (and a pull request or a call from server-release) still checks.
"""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
GATED = ("watchdog", "signed-in-check", "engine-live-proof", "engine-side-by-side", "product-live-checks")
LIVE_IF = "${{ needs.servers.outputs.live == 'true' }}"


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"))


def gate_step(name: str) -> dict:
    job = load(name)["jobs"]["servers"]
    return next(step for step in job["steps"] if step.get("id") == "gate")


def run_gate(name: str, tmp_path: Path, event: str, servers_live: str) -> tuple[dict, str, str]:
    step = gate_step(name)
    output, summary = tmp_path / "output", tmp_path / "summary"
    output.write_text("")
    summary.write_text("")
    env = {"PATH": os.environ["PATH"], "EVENT": event, "SERVERS_LIVE": servers_live,
           "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)}
    done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=True)
    values = dict(line.split("=", 1) for line in output.read_text().splitlines() if line)
    return values, done.stdout, summary.read_text()


@pytest.mark.parametrize("name", GATED)
def test_every_job_waits_for_the_servers_gate(name):
    workflow = load(name)
    assert "schedule" in workflow[True]  # PyYAML reads the bare key "on" as True
    gate = workflow["jobs"]["servers"]
    assert "needs" not in gate and "if" not in gate
    assert gate["outputs"] == {"live": "${{ steps.gate.outputs.live }}"}
    assert gate["permissions"] == {} and gate["timeout-minutes"] <= 2
    assert [step.get("uses") for step in gate["steps"]] == [None], "the gate checks out nothing"
    assert gate_step(name)["env"] == {"EVENT": "${{ github.event_name }}", "SERVERS_LIVE": "${{ vars.SERVERS_LIVE }}"}
    for job_name, job in workflow["jobs"].items():
        if job_name == "servers":
            continue
        assert job["needs"] == "servers", job_name
        assert job["if"].startswith("${{ needs.servers.outputs.live == 'true'"), job_name


@pytest.mark.parametrize("name", GATED)
def test_the_gate_is_the_same_in_every_workflow(name):
    assert gate_step(name)["run"] == gate_step(GATED[0])["run"]


@pytest.mark.parametrize("name", GATED)
@pytest.mark.parametrize("servers_live", ["", "false", "TRUE", "yes"])
def test_scheduled_run_without_servers_stops_green_and_says_why(name, servers_live, tmp_path):
    values, stdout, summary = run_gate(name, tmp_path, "schedule", servers_live)
    assert values == {"live": "false"}
    assert "SERVERS_LIVE" in stdout and "SERVERS_LIVE" in summary
    # Every job that can open an issue is skipped, which GitHub reports as a green run.
    for job_name, job in load(name)["jobs"].items():
        if job_name != "servers":
            assert job["if"].startswith(LIVE_IF[:-3])


@pytest.mark.parametrize("name", GATED)
def test_scheduled_run_with_servers_live_checks(name, tmp_path):
    values, stdout, summary = run_gate(name, tmp_path, "schedule", "true")
    assert values == {"live": "true"} and stdout == "" and summary == ""


@pytest.mark.parametrize("name", GATED)
@pytest.mark.parametrize("servers_live", ["", "true"])
def test_a_run_by_hand_always_checks(name, servers_live, tmp_path):
    for event in ("workflow_dispatch", "pull_request", "push", "workflow_run"):
        assert run_gate(name, tmp_path, event, servers_live)[0] == {"live": "true"}


def test_engine_live_proof_still_runs_after_a_release():
    # server-release calls it; a called workflow sees the caller's event, never "schedule".
    workflow = load("engine-live-proof")
    assert "workflow_call" in workflow[True]
    assert workflow["jobs"]["client-semantic-receipt"]["if"] == (
        "${{ needs.servers.outputs.live == 'true' && vars.ENGINE_SEMANTIC_LIVE_URL != '' }}")


def test_signed_in_offline_checker_still_runs_on_pull_requests(tmp_path):
    workflow = load("signed-in-check")
    assert "pull_request" in workflow[True]
    assert run_gate("signed-in-check", tmp_path, "pull_request", "")[0] == {"live": "true"}
    steps = workflow["jobs"]["check"]["steps"]
    offline = next(step for step in steps if step.get("run") == "python3 tests/test_signed_in_runner.py")
    assert "if" not in offline


def test_live_check_offline_regression_step_keeps_running():
    workflow = load("live-check")
    assert "servers" not in workflow["jobs"]
    job = workflow["jobs"]["check"]
    assert "if" not in job and "needs" not in job
    offline = next(step for step in job["steps"] if step.get("run") == "python3 tests/test_live_check.py")
    assert "if" not in offline


def test_servers_live_is_on_the_settings_list_once():
    doc = (ROOT / "docs/ops/FOUNDER-SETTINGS.md").read_text(encoding="utf-8")
    assert sum(line.startswith("| `SERVERS_LIVE` |") for line in doc.splitlines()) == 1
    template = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assert template.count("SERVERS_LIVE=") == 1
