"""CI minutes: docs-only changes skip CI, and ci.yml can use a self-hosted runner.

See docs/ops/self-hosted-runner.md. These tests read the workflow YAML and run the
"pick runner" script with a fake curl, so they need no network and no token.
"""
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"
DOC = ROOT / "docs" / "ops" / "self-hosted-runner.md"

FORK_GUARD = "github.event.pull_request.head.repo.full_name == github.repository"
SELF_HOSTED = '["self-hosted","linux"]'
HOSTED = '"ubuntu-latest"'


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(workflow: dict) -> dict:
    # PyYAML reads the bare key `on` as True.
    return workflow.get("on", workflow.get(True))


@pytest.mark.parametrize("path", [CI], ids=lambda p: p.name)
def test_docs_only_changes_skip_on_push_and_pull_request(path: Path) -> None:
    triggers = _triggers(_load(path))
    # merge_group (3 Nov): the merge queue runs CI on each queued group before it lands.
    # No push trigger (3 Nov, founder): the queue already tested the exact commit that lands
    # on main. workflow_dispatch stays so main can still be tested by hand.
    assert set(triggers) == {"pull_request", "merge_group", "workflow_dispatch", "workflow_call"}
    assert triggers["merge_group"] == {"types": ["checks_requested"]}
    # The security job runs on every PR, docs-only included, so there is no
    # paths-ignore. Build jobs skip docs-only changes through ci_scope.py instead.
    assert "paths-ignore" not in (triggers["pull_request"] or {})
    scope = _scope_module().select(["docs/ops/self-hosted-runner.md", "README.md"])
    assert scope["run"] is False
    assert "needs.changes.outputs.run == 'true'" in _load(path)["jobs"]["tank"]["if"]


@pytest.mark.parametrize("path", [CI], ids=lambda p: p.name)
def test_no_workflow_uses_pull_request_target(path: Path) -> None:
    # pull_request_target runs fork code with this repository's secrets.
    assert "pull_request_target" not in _triggers(_load(path))


def test_ci_keeps_job_names_and_no_main_push_trigger() -> None:
    text = CI.read_text(encoding="utf-8")
    jobs = _load(CI)["jobs"]
    assert set(jobs) == {"security", "lint", "routing", "changes", "runner", "tank", "workspace", "command-acceptance", "savings-page", "gates78", "ci-ok"}
    # Routing always runs, including docs-only edits to the ingress authority.
    routing = jobs["routing"]
    assert "if" not in routing and "needs" not in routing
    assert routing["runs-on"] == "ubuntu-24.04"
    assert any(step.get("run") == "python3 tests/test_routing.py" for step in routing["steps"])
    # ci-ok is the one check the merge queue requires: it waits for every other job.
    assert jobs["ci-ok"]["if"] == "always()"
    assert set(jobs["ci-ok"]["needs"]) == set(jobs) - {"runner", "ci-ok"}
    assert "push" not in _triggers(_load(CI)) and "branches: [main]" not in text
    assert _load(CI)["permissions"] == {"contents": "read"}
    canonical = jobs["gates78"]
    proof = next(step for step in canonical["steps"] if step.get("name") == "Gate 7/8 foundation and every submitted product")
    assert proof["env"]["POOL_SCHEMA_DATABASE_URL"] == proof["env"]["MEMORY_TEST_DATABASE_URL"]
    assert proof["env"]["DATABASE_URL"] == proof["env"]["MEMORY_TEST_DATABASE_URL"]
    assert "gates78" in jobs["ci-ok"]["needs"]


def test_preflight_is_cheap_hosted_and_guarded() -> None:
    job = _load(CI)["jobs"]["runner"]
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] <= 2
    assert job["outputs"]["runner"] == "${{ steps.pick.outputs.runner }}"
    # One shell step: no checkout, no setup actions.
    assert len(job["steps"]) == 1 and "uses" not in job["steps"][0]
    # Skipped (zero minutes) unless the founder switched the runner on, and never for forks.
    assert "vars.SELF_HOSTED_RUNNER_ONLINE == 'true'" in job["if"]
    assert FORK_GUARD in job["if"]


@pytest.mark.parametrize("name", ["tank", "workspace"])
def test_main_jobs_fall_back_to_ubuntu_latest(name: str) -> None:
    job = _load(CI)["jobs"][name]
    assert job["needs"] == ["changes", "runner"]
    # Still runs when "pick runner" was skipped.
    assert "!cancelled()" in job["if"]
    runs_on = job["runs-on"]
    assert "fromJSON(needs.runner.outputs.runner)" in runs_on
    assert runs_on.rstrip(" }").endswith("|| 'ubuntu-latest'")
    # Second fork guard on the job itself, in case the preflight is ever changed.
    assert FORK_GUARD in runs_on
    # An empty output (preflight skipped) must short-circuit before fromJSON.
    assert runs_on.index("needs.runner.outputs.runner &&") < runs_on.index("fromJSON(")


def test_ci_carries_no_production_secrets() -> None:
    text = CI.read_text(encoding="utf-8")
    for banned in ("COOLIFY", "TANK_KEY", "TANK_API_KEY", "DATABASE_URL: postgresql://tank", "GITHUB_APP_PRIVATE_KEY"):
        assert banned not in text
    # Only ${{ secrets.NAME }} expressions; the file name tests/test_secrets.py is not a secret.
    secrets = set(re.findall(r"\$\{\{\s*secrets\.([A-Z0-9_]+)\s*\}\}", text))
    assert secrets == {"RUNNER_STATUS_TOKEN"}


def _pick_script() -> str:
    return _load(CI)["jobs"]["runner"]["steps"][0]["run"]


def _run_pick(tmp_path: Path, *, event="push", head="", switch="true", token="", api=None, curl_fails=False) -> str:
    if shutil.which("jq") is None:
        pytest.skip("jq not installed")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "curl"
    body = json.dumps(api if api is not None else {"total_count": 0, "runners": []})
    fake.write_text(
        "#!/bin/sh\n" + ("exit 22\n" if curl_fails else f"cat <<'JSON'\n{body}\nJSON\n"),
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "output"
    out.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "GITHUB_OUTPUT": str(out),
        "SELF_HOSTED_ONLINE": switch,
        "EVENT_NAME": event,
        "HEAD_REPO": head,
        "THIS_REPO": "Tervory-AI/tervory-tank",
        "RUNNER_STATUS_TOKEN": token,
    }
    subprocess.run(["bash", "-e", "-c", _pick_script()], env=env, check=True, capture_output=True)
    lines = [line for line in out.read_text(encoding="utf-8").splitlines() if line.startswith("runner=")]
    assert len(lines) == 1
    return lines[0].removeprefix("runner=")


def _runner(status: str, labels: list[str]) -> dict:
    return {"status": status, "busy": False, "labels": [{"name": label} for label in labels]}


def test_pick_switch_off_uses_hosted(tmp_path: Path) -> None:
    assert _run_pick(tmp_path, switch="") == HOSTED
    assert _run_pick(tmp_path, switch="false") == HOSTED


def test_pick_fork_pull_request_uses_hosted(tmp_path: Path) -> None:
    online = {"runners": [_runner("online", ["self-hosted", "Linux"])]}
    assert _run_pick(tmp_path, event="pull_request", head="someone/tervory-tank", token="t", api=online) == HOSTED
    assert _run_pick(tmp_path, event="pull_request", head="someone/tervory-tank") == HOSTED


def test_pick_same_repo_pull_request_can_self_host(tmp_path: Path) -> None:
    assert _run_pick(tmp_path, event="pull_request", head="Tervory-AI/tervory-tank") == SELF_HOSTED


def test_pick_switch_on_without_token_trusts_switch(tmp_path: Path) -> None:
    assert _run_pick(tmp_path) == SELF_HOSTED


def test_pick_with_token_needs_an_online_linux_runner(tmp_path: Path) -> None:
    online = {"runners": [_runner("online", ["self-hosted", "Linux", "X64"])]}
    offline = {"runners": [_runner("offline", ["self-hosted", "Linux"])]}
    wrong_os = {"runners": [_runner("online", ["self-hosted", "macOS"])]}
    assert _run_pick(tmp_path, token="t", api=online) == SELF_HOSTED
    assert _run_pick(tmp_path, token="t", api=offline) == HOSTED
    assert _run_pick(tmp_path, token="t", api=wrong_os) == HOSTED
    assert _run_pick(tmp_path, token="t", api={"runners": []}) == HOSTED


def test_pick_api_failure_falls_back_to_hosted(tmp_path: Path) -> None:
    assert _run_pick(tmp_path, token="t", curl_fails=True) == HOSTED
    assert _run_pick(tmp_path, token="t", api={"message": "Bad credentials"}) == HOSTED


def test_runner_outputs_are_valid_json_labels() -> None:
    assert json.loads(SELF_HOSTED) == ["self-hosted", "linux"]
    assert json.loads(HOSTED) == "ubuntu-latest"
    assert SELF_HOSTED in _pick_script() and HOSTED in _pick_script()


def test_founder_doc_covers_setup_and_security() -> None:
    doc = DOC.read_text(encoding="utf-8")
    lowered = doc.lower()
    for needle in (
        "SELF_HOSTED_RUNNER_ONLINE",
        "RUNNER_STATUS_TOKEN",
        "--ephemeral",
        "--labels self-hosted,linux",
        FORK_GUARD,
        "paths-ignore",
        "required status check",
    ):
        assert needle in doc, needle
    for needle in ("unprivileged", "boston", "docker socket", "coolify", "tank key", "rootless"):
        assert needle in lowered, needle


def _scope_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ci_scope", ROOT / ".github/scripts/ci_scope.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("paths", [[], ["README.md"], ["docs/spec.json", "agents/rig/README.md"]])
def test_docs_select_no_checks(paths):
    assert _scope_module().select(paths) == {"run": False, "full": False, "tisan": False, "tests": [], "savings": False}


@pytest.mark.parametrize("room", ["base", "tiger", "market_lab", "radix", "rig", "tisan", "zenas"])
def test_room_changes_keep_safety_without_unrelated_room_tests(room):
    scope = _scope_module().select([f"agents/{room}/app.py", "docs/notes.md"])
    assert scope["run"] and not scope["full"]
    assert scope["tisan"] == (room == "tisan")
    for required in ("test_secrets.py", "test_agent_roles.py", "test_c10_rooms.py",
                     "test_tenant_scoping.py", "test_za_region.py", "test_zenas_schema_apply.py",
                     "test_zenas_pool_schema_postgres.py", "test_radix_business_schema.py",
                     "test_deploy_changed.py", "test_train1.py"):
        assert f"tests/{required}" in scope["tests"]
    assert any(room in path for path in scope["tests"])
    if room == "radix":
        assert "agents/radix/tests/test_live_scan.py" in scope["tests"]
    for other in ("rig", "tiger", "zenas", "tisan"):
        if other != room:
            assert f"tests/test_{other}_page.py" not in scope["tests"]


@pytest.mark.parametrize("path", ["tank/main.py", "agents/_chassis/chassis/db.py", "workspace/app/page.tsx",
                                  "agents/_template/app.py", "agents/vshop/app.py", "agents/check_isolation.sh",
                                  ".github/workflows/ci.yml", "tests/test_rig.py", "docker-compose.yml"])
def test_shared_or_unknown_paths_run_everything(path):
    scope = _scope_module().select(["agents/rig/app.py", path])
    scope.pop("savings")
    assert scope == {"run": True, "full": True, "tisan": True, "tests": ["."]}


@pytest.mark.parametrize(("paths", "expected"), [
    (["workspace/app/page.tsx"], True),
    (["workspace/app/tank/proof/view.tsx"], True),
    (["tests/test_core2_savings_page.mjs"], True),
    (["workspace/app/tiger/view.tsx"], False),
    (["tank/main.py"], False),
    (["agents/rig/app.py"], False),
    (["docs/notes.md"], False),
])
def test_savings_page_runs_only_when_its_pages_change(paths, expected):
    assert _scope_module().select(paths)["savings"] is expected


def test_multiple_rooms_select_union():
    module = _scope_module()
    combined = module.select(["agents/rig/app.py", "agents/tisan/app.py"])
    assert not combined["full"] and combined["tisan"]
    assert set(combined["tests"]) == set(module.select(["agents/rig/app.py"])["tests"]) | set(
        module.select(["agents/tisan/app.py"])["tests"])


def test_changed_paths_includes_deletions_and_both_sides_of_rename(tmp_path, monkeypatch):
    module = _scope_module()
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path).decode().strip()
    git("init", "-q")
    git("config", "user.email", "ci@example.invalid")
    git("config", "user.name", "CI test")
    (tmp_path / "tank").mkdir()
    (tmp_path / "tank/old.py").write_text("old content\n")
    (tmp_path / "removed.py").write_text("removed\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "agents/rig").mkdir(parents=True)
    git("mv", "tank/old.py", "agents/rig/new.py")
    git("rm", "removed.py")
    git("commit", "-qm", "head")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setenv("DIFF_BASE", base)
    monkeypatch.setenv("DIFF_HEAD", git("rev-parse", "HEAD"))
    for event in ("pull_request", "push"):
        monkeypatch.setenv("EVENT_NAME", event)
        paths = module.changed_paths()
        assert set(paths) == {"tank/old.py", "agents/rig/new.py", "removed.py"}
        assert module.select(paths)["full"]


def test_workflows_use_scope_and_do_not_hide_failed_detection():
    ci = _load(CI)["jobs"]
    for path in (CI,):
        changes = _load(path)["jobs"]["changes"]
        assert changes["steps"][0]["with"]["fetch-depth"] == 0
        assert changes["steps"][1]["run"] == "python3 .github/scripts/ci_scope.py"
    assert "needs.changes.result == 'success'" in ci["tank"]["if"]
    assert "needs.changes.outputs.full == 'true'" in ci["workspace"]["if"]
    # The whole offline suite gates PRs again (27 Oct #351 had cut it to three files).
    step = next(step for step in ci["tank"]["steps"] if step.get("name") == "Full offline test suite")
    assert step["run"] == "python3 .github/scripts/offline_suite.py"
    assert "needs.changes.outputs.savings == 'true'" in ci["savings-page"]["if"]


@pytest.mark.parametrize("room", ["base", "tiger", "market_lab", "radix", "rig", "tisan", "zenas"])
def test_every_test_mentioning_room_is_selected(room):
    selected = set(_scope_module().select([f"agents/{room}/app.py"])["tests"])
    mentioning = set()
    for directory in (ROOT / "tests", ROOT / "agents"):
        for path in directory.rglob("*.py"):
            if not (path.name.startswith("test_") or path.name.endswith("_test.py")):
                continue
            text = path.read_text(encoding="utf-8")
            if f"agents/{room}" in text or f"agents.{room}" in text:
                mentioning.add(str(path.relative_to(ROOT)))
    assert mentioning <= selected, sorted(mentioning - selected)


@pytest.mark.parametrize("reference", ["agents/market_lab", "agents.market_lab"])
@pytest.mark.parametrize("relative", ["tests/nested/test_unrelated.py", "agents/rig/tests/unrelated_test.py"])
def test_reference_selection_is_recursive_and_independent_of_filename(tmp_path, monkeypatch, reference, relative):
    module = _scope_module()
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(f"# Covers {reference}\n", encoding="utf-8")
    unrelated = tmp_path / "tests/test_unmentioned.py"
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    unrelated.write_text("# No room reference\n", encoding="utf-8")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    assert module.select(["agents/market_lab/app.py"])["tests"] == [relative]


def test_review_reported_cross_room_tests_are_selected():
    module = _scope_module()
    for room, path in (("market_lab", "tests/test_candidate_eval_runtime.py"),
                       ("rig", "tests/test_train1.py"), ("zenas", "tests/test_train1.py"),
                       ("zenas", "tests/test_deploy_changed.py")):
        assert path in module.select([f"agents/{room}/app.py"])["tests"]


# --- CI-2: cancel superseded pull request runs, never main; savings-page limit and caches.

class _Ctx(dict):
    """Attribute access for a GitHub expression context; missing keys are falsy."""

    def __getattr__(self, name):
        value = self.get(name, _Ctx())
        return _Ctx(value) if isinstance(value, dict) else value


def _eval(expression: str, **contexts) -> object:
    """Evaluate the small subset of GitHub expression syntax these workflows use.

    `&&` and `||` return an operand, like Python's `and`/`or`; empty strings are falsy
    in both. Only ==, !=, &&, ||, ! and fromJSON are used here.
    """
    body = expression.strip()
    assert body.startswith("${{") and body.endswith("}}"), expression
    body = body[3:-2].strip()
    for token in ("&&", "||"):
        assert f" {token} " in f" {body} " or token not in body
    body = body.replace("&&", " and ").replace("||", " or ").replace("fromJSON(", "json.loads(")
    body = body.replace("!=", "<>").replace("!", " not ").replace("<>", "!=")
    scope = {name: _Ctx(value) for name, value in contexts.items()}
    return eval(body, {"json": json, "__builtins__": {}}, scope)  # noqa: S307 - test-only, our own YAML


def _github(event: str, *, pr: int | None = None, head_repo: str = "Tervory-AI/tervory-tank",
            ref: str = "refs/heads/main", run_id: str = "1001") -> dict:
    ctx = {"workflow": "ci", "event_name": event, "ref": ref, "run_id": run_id,
           "repository": "Tervory-AI/tervory-tank", "event": {}}
    if pr is not None:
        ctx["event"] = {"pull_request": {"number": pr, "head": {"repo": {"full_name": head_repo}}}}
        ctx["ref"] = f"refs/pull/{pr}/merge"
    return ctx


@pytest.mark.parametrize("path", [CI], ids=lambda p: p.name)
def test_workflow_level_concurrency_block(path: Path) -> None:
    workflow = _load(path)
    assert workflow["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }
    # No job sets its own concurrency, which could override or widen the rule.
    for name, job in workflow["jobs"].items():
        assert "concurrency" not in job, name
        assert "queue" not in job, name


def _group(path: Path, github: dict) -> str:
    group = _load(path)["concurrency"]["group"]
    left, right = group.split("}}-${{")
    return f"{_eval(left + '}}', github=github)}-{_eval('${{' + right, github=github)}"


def _cancels(path: Path, github: dict) -> bool:
    return _eval(_load(path)["concurrency"]["cancel-in-progress"], github=github) is True


@pytest.mark.parametrize("path", [CI], ids=lambda p: p.name)
def test_second_push_to_pull_request_cancels_the_first(path: Path) -> None:
    first = _github("pull_request", pr=254, run_id="1")
    second = _github("pull_request", pr=254, run_id="2")
    assert _group(path, first) == _group(path, second) == "ci-254"
    assert _cancels(path, second)
    # Another pull request is a different group, so it is never cancelled by this one.
    assert _group(path, _github("pull_request", pr=255)) != _group(path, first)


@pytest.mark.parametrize("path", [CI], ids=lambda p: p.name)
@pytest.mark.parametrize("event", ["merge_group", "workflow_dispatch"])
def test_main_runs_are_never_cancelled_or_replaced(path: Path, event: str) -> None:
    # Runs that gate or test main: the merge queue, and a manual run (no push run since 3 Nov).
    first = _github(event, run_id="9001")
    second = _github(event, run_id="9002")
    assert not _cancels(path, first) and not _cancels(path, second)
    # Each such run has its own group: it never waits as "pending" behind another
    # one, so GitHub can never replace it with a newer one.
    assert _group(path, first) != _group(path, second)
    # A pull request can never share a group with one of them.
    assert _group(path, _github("pull_request", pr=1)) not in {_group(path, first), _group(path, second)}


def _runs_on(job: str, github: dict, runner_output: str) -> object:
    return _eval(_load(CI)["jobs"][job]["runs-on"], github=github,
                 needs={"runner": {"outputs": {"runner": runner_output}}})


@pytest.mark.parametrize("job", ["tank", "workspace"])
def test_runs_on_switch_off_falls_back_to_github_hosted(job: str) -> None:
    # "pick runner" skipped: its output is empty.
    assert _runs_on(job, _github("push"), "") == "ubuntu-latest"
    assert _runs_on(job, _github("pull_request", pr=3), "") == "ubuntu-latest"
    # Switch on but no runner online: pick runner hands back ubuntu-latest.
    assert _runs_on(job, _github("push"), HOSTED) == "ubuntu-latest"


@pytest.mark.parametrize("job", ["tank", "workspace"])
def test_runs_on_switch_on_uses_our_runner(job: str) -> None:
    assert _runs_on(job, _github("push"), SELF_HOSTED) == ["self-hosted", "linux"]
    assert _runs_on(job, _github("pull_request", pr=3), SELF_HOSTED) == ["self-hosted", "linux"]


@pytest.mark.parametrize("job", ["tank", "workspace"])
def test_runs_on_fork_guard_holds_even_if_pick_runner_says_self_hosted(job: str) -> None:
    fork = _github("pull_request", pr=3, head_repo="someone/tervory-tank")
    assert _runs_on(job, fork, SELF_HOSTED) == "ubuntu-latest"


def test_savings_page_limit_and_caches() -> None:
    job = _load(CI)["jobs"]["savings-page"]
    assert job["timeout-minutes"] == 12
    assert job["runs-on"] == "ubuntu-latest"
    steps = job["steps"]
    caches = {step["with"]["path"]: index for index, step in enumerate(steps)
              if str(step.get("uses", "")).startswith("actions/cache@")}
    assert set(caches) == {"~/.npm", "~/.cache/ms-playwright"}
    install = next(index for index, step in enumerate(steps)
                   if step.get("name") == "Install workspace and browser test packages")
    # Restore before installing, so the install reuses the cache.
    assert all(index < install for index in caches.values())
    playwright_key = steps[caches["~/.cache/ms-playwright"]]["with"]["key"]
    pinned = steps[install]["run"]
    # The browser cache key follows the pinned Playwright version in the install step.
    assert "playwright@1.64.1" in pinned and "1.64.1" in playwright_key
    assert "esbuild@0.28.2" in pinned
    assert "1.64.1" in steps[caches["~/.npm"]]["with"]["key"]
    assert "0.28.2" in steps[caches["~/.npm"]]["with"]["key"]


def test_manual_ci_head_runs_full_suite_without_a_push_or_pr_base(monkeypatch):
    module = _scope_module()
    monkeypatch.setenv('EVENT_NAME', 'workflow_dispatch')
    monkeypatch.setenv('DIFF_BASE', '')
    monkeypatch.setenv('DIFF_HEAD', 'placeholder-head')
    paths = module.changed_paths()
    assert paths == ['unknown-change']
    scope = module.select(paths)
    assert scope['run'] and scope['full'] and scope['tests'] == ['.']


def test_full_suite_runs_once_on_the_pull_request_not_again_in_the_queue() -> None:
    """6 Nov (founder): the full suite runs once, on the PR. The merge queue keeps only the fast checks."""
    jobs = _load(ROOT / ".github/workflows/ci.yml")["jobs"]
    for name in ("tank", "workspace", "command-acceptance", "savings-page"):
        cond = jobs[name]["if"]
        assert "github.event_name != 'merge_group'" in cond, name
        assert "pull_request" not in cond, name
    for name in ("security", "lint", "changes"):
        assert "event_name" not in str(jobs[name].get("if", "")), name
    assert "ruff check tank tests --select E9,F" in str(jobs["lint"]["steps"])
    assert set(jobs["ci-ok"]["needs"]) >= {"security", "lint", "routing", "changes", "tank", "workspace", "command-acceptance", "savings-page"}
