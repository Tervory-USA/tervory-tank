"""CI job selection, hosted runners and concurrency."""
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"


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
    assert set(jobs) == {"security", "lint", "routing", "changes", "tank", "command-acceptance", "savings-page", "gates78", "ci-ok"}
    # Routing always runs, including docs-only edits to the ingress authority.
    routing = jobs["routing"]
    assert "if" not in routing and "needs" not in routing
    assert routing["runs-on"] == "ubuntu-24.04"
    assert any(step.get("run") == "python3 tests/test_routing.py" for step in routing["steps"])
    # ci-ok is the one check the merge queue requires: it waits for every other job.
    assert jobs["ci-ok"]["if"] == "always()"
    assert set(jobs["ci-ok"]["needs"]) == set(jobs) - {"ci-ok"}
    assert "push" not in _triggers(_load(CI)) and "branches: [main]" not in text
    assert _load(CI)["permissions"] == {"contents": "read"}
    canonical = jobs["gates78"]
    proof = next(step for step in canonical["steps"] if step.get("name") == "Gate 7/8 foundation and every submitted product")
    assert proof["env"]["POOL_SCHEMA_DATABASE_URL"] == proof["env"]["MEMORY_TEST_DATABASE_URL"]
    assert proof["env"]["DATABASE_URL"] == proof["env"]["MEMORY_TEST_DATABASE_URL"]
    assert "gates78" in jobs["ci-ok"]["needs"]


def test_ci_jobs_use_github_hosted_runners():
    for job in _load(CI)["jobs"].values():
        assert job["runs-on"] in {"ubuntu-latest", "ubuntu-24.04"}


def test_ci_carries_no_production_secrets() -> None:
    text = CI.read_text(encoding="utf-8")
    for banned in ("COOLIFY", "TANK_KEY", "TANK_API_KEY", "DATABASE_URL: postgresql://tank", "GITHUB_APP_PRIVATE_KEY"):
        assert banned not in text
    # Only ${{ secrets.NAME }} expressions; the file name tests/test_secrets.py is not a secret.
    secrets = set(re.findall(r"\$\{\{\s*secrets\.([A-Z0-9_]+)\s*\}\}", text))
    assert secrets == set()


def _scope_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ci_scope", ROOT / ".github/scripts/ci_scope.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("paths", [[], ["README.md"], ["docs/spec.json", "agents/rig/README.md"]])
def test_docs_select_no_checks(paths):
    assert _scope_module().select(paths) == {"run": False, "full": False, "tisan": False, "tests": [], "savings": False,
                                             "lock_only": False}


@pytest.mark.parametrize("room", ["base", "tiger", "market_lab", "radix", "rig", "tisan", "zenas"])
def test_room_changes_keep_safety_without_unrelated_room_tests(room):
    scope = _scope_module().select([f"agents/{room}/app.py", "docs/notes.md"])
    assert scope["run"] and not scope["full"]
    assert scope["tisan"] == (room == "tisan")
    for required in ("test_secrets.py", "test_agent_roles.py", "test_c10_rooms.py",
                     "test_tenant_scoping.py", "test_za_region.py", "test_zenas_schema_apply.py",
                     "test_train1.py"):
        assert f"tests/{required}" in scope["tests"]
    if room == "market_lab":
        assert "tests/test_candidate_eval_runtime.py" in scope["tests"]
    else:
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
    assert scope == {"run": True, "full": True, "tisan": True, "tests": ["."], "lock_only": False}


# --- 9 Dec 2026 (Actions minutes): automatic lock PRs that only move a lock line.

LOCK = "ops/servers/products-lock.json"


@pytest.mark.parametrize("paths", [[LOCK], [LOCK, "docs/ops/notes.md"]])
def test_lock_only_change_runs_lock_and_safety_tests_on_one_shard(paths):
    scope = _scope_module().select(paths)
    assert scope["run"] and not scope["full"] and scope["lock_only"]
    assert not scope["savings"] and not scope["tisan"]
    for required in ("test_product_lock.py", "test_diff_gate.py", "test_servers_release.py",
                     "test_servers_updater.py", "test_deploy_images.py", "test_rooms_door.py",
                     "test_secrets.py", "test_tenant_scoping.py", "test_tank_one_door.py"):
        assert f"tests/{required}" in scope["tests"], required
    # Every Python test that reads the lock file is selected.
    readers = {str(p.relative_to(ROOT)) for p in (ROOT / "tests").rglob("test_*.py")
               if "products-lock" in p.read_text(encoding="utf-8")}
    assert readers <= set(scope["tests"]), sorted(readers - set(scope["tests"]))


@pytest.mark.parametrize("other", ["tank/skills/x/1.0.0/run.py", "workspace/app/page.tsx", "agents/zenas/app.py",
                                   ".github/workflows/ci.yml", "ops/servers/release.py"])
def test_lock_with_a_mirror_or_code_change_is_not_lock_only(other):
    scope = _scope_module().select([LOCK, other])
    assert not scope["lock_only"]
    if not other.startswith("agents/"):
        assert scope["full"] and scope["tests"] == ["."]


def test_tank_job_uses_one_shard_and_the_selection_only_for_lock_only():
    job = _load(CI)["jobs"]["tank"]
    assert _load(CI)["jobs"]["changes"]["outputs"]["lock_only"] == "${{ steps.scope.outputs.lock_only }}"
    shard = job["strategy"]["matrix"]["shard"]
    step = next(step for step in job["steps"] if step.get("name") == "Full offline test suite")
    for lock_only, shards, count in (("true", [1], "1"), ("false", list(range(1, 11)), "10")):
        needs = {"changes": {"outputs": {"lock_only": lock_only, "tests": '["tests/test_product_lock.py"]'}}}
        assert _eval(shard, needs=needs) == shards
        assert _eval(step["env"]["SUITE_SHARDS"], needs=needs) == count
        targets = _eval(step["env"]["SUITE_TARGETS"], needs=needs)
        assert targets == ('["tests/test_product_lock.py"]' if lock_only == "true" else "")


def test_offline_suite_targets_drop_files_run_elsewhere(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("offline_suite_t", ROOT / ".github/scripts/offline_suite.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("SUITE_TARGETS", "")
    assert module.selected_targets() == []
    monkeypatch.setenv("SUITE_TARGETS", '["."]')
    assert module.selected_targets() == []
    monkeypatch.setenv("SUITE_TARGETS", json.dumps(["tests/test_product_lock.py", "tests/test_servers_monitoring.py",
                                                    "tests/ci_security/test_security.py"]))
    assert module.selected_targets() == ["tests/test_product_lock.py"]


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
                       ("rig", "tests/test_train1.py"), ("zenas", "tests/test_train1.py")):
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
    for name in ("tank", "command-acceptance", "savings-page"):
        cond = jobs[name]["if"]
        assert "github.event_name != 'merge_group'" in cond, name
        assert "pull_request" not in cond, name
    for name in ("security", "lint", "changes"):
        assert "event_name" not in str(jobs[name].get("if", "")), name
    assert "ruff check tank tests --select E9,F" in str(jobs["lint"]["steps"])
    assert set(jobs["ci-ok"]["needs"]) >= {"security", "lint", "routing", "changes", "tank", "command-acceptance", "savings-page"}
