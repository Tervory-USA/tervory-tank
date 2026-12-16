"""Forge move toolkit (ops/forge, 15 Dec 2026): no network, no forge needed."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORGE = ROOT / "ops" / "forge"


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"forge_{name}", FORGE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_lock_image_maps_to_the_forge_registry_with_its_digest():
    copy = load("copy_images")
    lock = json.loads((ROOT / "ops" / "servers" / "products-lock.json").read_text())
    images = copy.pinned(lock)
    assert images, "the lock has pinned ghcr images"
    for _name, image, digest, _commit in images:
        moved = copy.forge_image(image, "git.tervory.com/tervory")
        assert moved.startswith("git.tervory.com/tervory/") and "ghcr" not in moved
        assert digest.startswith("sha256:")


def test_imports_are_private_with_history_issues_and_prs_and_never_mirrors():
    migrate = load("migrate_repos")
    repo = migrate.load_repos(only="Tervory-USA/tervory-pay")[0]
    body = migrate.import_body(repo, "token")
    assert body["private"] and body["issues"] and body["pull_requests"] and body["releases"]
    assert body["mirror"] is False and body["service"] == "github"
    assert body["repo_owner"] == "tervory" and body["repo_name"] == "tervory-pay"


def test_repo_list_has_every_repo_once_and_tank_moves_last():
    migrate = load("migrate_repos")
    repos = migrate.load_repos()
    names = [r["github"].lower() for r in repos]
    assert len(names) == len(set(names))
    assert max(r["wave"] for r in repos) == next(r["wave"] for r in repos if r["github"].endswith("tervory-tank"))


def test_audit_flags_what_forgejo_cannot_run_as_is():
    audit = load("audit_workflows")
    text = "on:\n  merge_group:\njobs:\n  a:\n    runs-on: macos-15\n    steps:\n      - uses: actions/checkout@v4\n      - uses: reactivecircus/android-emulator-runner@v2\n      - run: gh api repos/x\n"
    found = audit.audit(text)
    assert "runner `macos-15`" in found and "merge queue" in found and "GitHub API" in found
    assert "action `reactivecircus/android-emulator-runner`" in found
    assert not any("actions/checkout" in f for f in found)


def test_tool_names_leave_paths_and_branches_but_product_features_and_provenance_stay(tmp_path):
    import subprocess
    tidy = load("tidy_names")
    repo = tmp_path / "repo"
    files = ["docs/cursor/B3-base.md", "docs/HANDOFF-GROK-STOP.md", ".cursor/rules/x.mdc",
             "tank/import_claude.py", "public/__grok/icon.png", "src/app.py"]
    for f in files:
        (repo / f).parent.mkdir(parents=True, exist_ok=True)
        (repo / f).write_text("x")
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
    run("init", "-q", "-b", "main")
    run("add", "-A")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x")
    for b in ("claude/fix-x", "codex/old", "anti/ui", "lock/workspace-1", "release/site"):
        run("branch", b)
    plan = {old: (action, new) for action, old, new in tidy.path_plan(str(repo))}
    assert plan["docs/cursor/B3-base.md"] == ("move", "docs/briefs/B3-base.md")
    assert plan["docs/HANDOFF-GROK-STOP.md"] == ("move", "docs/HANDOFF-STOP.md")
    assert plan[".cursor/rules/x.mdc"][0] == "remove"
    assert plan["tank/import_claude.py"][0] == "keep"
    assert plan["public/__grok/icon.png"] == ("redirect", "public/icon.png")
    assert "src/app.py" not in plan
    branches, provenance = tidy.branch_plan(str(repo), {"claude/fix-x"})
    by = {old: (action, new) for action, old, new in branches}
    assert by["main"] == ("keep", "main") and by["release/site"] == ("keep", "release/site")
    assert by["claude/fix-x"] == ("rename", "work/fix-x")
    assert by["codex/old"][0] == by["lock/workspace-1"][0] == "drop"
    assert {p["branch"]: p["provider"] for p in provenance} == {
        "claude/fix-x": "anthropic", "codex/old": "openai", "anti/ui": "google"}


def _repo_with_branches(tmp_path, name="tervory-pay"):
    import subprocess
    repo = tmp_path / name
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip()
    repo.mkdir()
    run("init", "-q", "-b", "main")
    commit = lambda msg: (
        (repo / "f.txt").write_text(msg),
        run("add", "-A"),
        run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", msg),
        run("rev-parse", "HEAD"),
    )[-1]
    base = commit("base")
    for branch in ("codex/payco-handoff", "claude/stale", "anti/old-ui"):
        run("checkout", "-q", "-b", branch, base)
        commit(branch)
    run("checkout", "-q", "-b", "lock/orphan-handoff", base)
    orphan = commit("handoff commit, then branch deleted")
    run("checkout", "-q", "main")
    run("branch", "-D", "lock/orphan-handoff")
    return repo, run, orphan


def test_pinned_handoff_branches_and_commits_survive_under_neutral_names(tmp_path):
    import pytest
    tidy = load("tidy_names")
    repo, run, orphan = _repo_with_branches(tmp_path)
    handoff_tip = run("rev-parse", "codex/payco-handoff")
    pins = [
        {"repo": "*", "commit": handoff_tip[:8], "as": "work/payco-integration"},
        {"repo": "tervory-pay", "branch": "anti/old-ui", "as": "work/old-ui"},
        {"repo": "tervory-pay", "commit": orphan[:8], "as": "work/orphan-handoff"},
        {"repo": "tervory-other", "branch": "claude/stale", "as": "work/elsewhere"},
    ]
    plan, provenance = tidy.branch_plan(str(repo), set(), pins)
    by = {(action, old): new for action, old, new in plan}
    assert by[("pin", "codex/payco-handoff")] == "work/payco-integration"
    assert by[("pin", "anti/old-ui")] == "work/old-ui"
    assert by[("create", orphan)] == "work/orphan-handoff"
    assert ("drop", "claude/stale") in by          # a pin for another repo does not apply here
    assert not any("claude" in n or "codex" in n or "anti" in n for n in by.values())
    assert {p["branch"] for p in provenance} == {"codex/payco-handoff", "claude/stale", "anti/old-ui"}
    # The shipped allowlist carries the PayCo integration commit.
    shipped = tidy.load_pins()
    payco = next(p for p in shipped if p.get("commit", "").startswith("0e52b297"))
    assert payco["commit"] == "0e52b29713926e48b9d89718404d868ee68b9d2c"
    assert payco["repo"] == "tervory-pay" and payco["branch"] == "codex/payco-v1-integration"
    assert payco["as"] == "work/payco-v1-integration"
    # A pin for this repo that matches nothing stops the plan, so nothing is dropped.
    with pytest.raises(tidy.PinError):
        tidy.branch_plan(str(repo), set(), [{"repo": "tervory-pay", "commit": "0e52b297", "as": "work/payco-integration"}])
    assert tidy.main(["branch-plan", str(repo), "--pins", str(_pins_file(tmp_path, [
        {"repo": "tervory-pay", "branch": "lock/missing", "as": "work/missing"}]))]) == 2
    assert tidy.check_pins([str(repo)], [{"repo": "*", "commit": "0e52b297", "as": "work/payco-integration"}])
    assert tidy.check_pins([str(repo)], pins[:3]) == []
    assert any("not among the repos given" in p for p in tidy.check_pins([str(repo)], pins))
    # An open-PR rename never takes a name a pin has reserved.
    plan, _ = tidy.branch_plan(str(repo), {"claude/stale"}, [{"repo": "*", "branch": "anti/old-ui", "as": "work/stale"}])
    assert {new for _, _, new in plan if new.startswith("work/")} == {"work/stale", "work/stale-2"}


def _pins_file(tmp_path, pins):
    path = tmp_path / "pins.json"
    path.write_text(json.dumps({"pins": pins}))
    return path


def test_a_dropped_branch_comes_back_by_exact_sha_from_the_full_history_bundle(tmp_path):
    import pytest
    import subprocess
    tidy = load("tidy_names")
    repo, run, _ = _repo_with_branches(tmp_path)
    bundle = tmp_path / "tervory-pay.bundle"
    run("bundle", "create", "-q", str(bundle), "--all")
    plan, provenance = tidy.branch_plan(str(repo), set(), [])
    dropped = {old for action, old, _ in plan if action == "drop"}
    assert "claude/stale" in dropped
    tip = next(p["tip"] for p in provenance if p["branch"] == "claude/stale")
    tree, log = run("rev-parse", tip + "^{tree}"), run("log", "--format=%H %s", tip)
    # The forge copy: a fresh clone that never had the dropped branches.
    forge = tmp_path / "forge"
    subprocess.run(["git", "clone", "-q", "--no-local", "--single-branch", "-b", "main", "file://" + str(repo), str(forge)], check=True)
    fg = lambda *a: subprocess.run(["git", "-C", str(forge), *a], check=True, capture_output=True, text=True).stdout.strip()
    assert subprocess.run(["git", "-C", str(forge), "cat-file", "-e", tip + "^{commit}"]).returncode != 0
    assert tidy.main(["restore", str(forge), "--bundle", str(bundle), "--sha", tip, "--as", "work/stale"]) == 0
    assert fg("rev-parse", "work/stale") == tip
    assert fg("rev-parse", "work/stale^{tree}") == tree
    assert fg("log", "--format=%H %s", "work/stale") == log
    assert fg("fsck", "--no-progress", "--no-dangling", "--connectivity-only") == ""
    # Never moves an existing branch, never takes a short or unknown SHA.
    with pytest.raises(ValueError):
        tidy.restore(str(forge), str(bundle), tip, "work/stale")
    with pytest.raises(ValueError):
        tidy.restore(str(forge), str(bundle), tip[:12], "work/other")
    with pytest.raises(ValueError):
        tidy.restore(str(forge), str(bundle), "f" * 40, "work/other")


def test_push_mirrors_are_off_by_default_and_never_carry_production_branches(capsys, monkeypatch):
    migrate = load("migrate_repos")
    monkeypatch.setattr(migrate, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no forge call")))
    assert migrate.main(["mirror-to-github"]) == 0
    assert "off by default" in capsys.readouterr().out
    tngo = migrate.load_repos(only="TNGO-TV/tngo-tv")[0]
    for branch in ("release/tngo.tv", "release/tngo-tv", "release/site"):
        assert migrate.is_production(tngo, branch)
    assert migrate.mirror_branches(tngo, ["release/tngo.tv", "release/tngo-tv"]) == []
    with pytest_raises(ValueError):
        migrate.push_mirror_body(tngo, "token", ["release/tngo.tv"])
    tank = migrate.load_repos(only="Tervory-USA/tervory-tank")[0]
    body = migrate.push_mirror_body(tank, "token", ["main", "work/x", "release/2026-12", "release/tngo.tv"])
    assert body["branch_filter"] == "work/x"
    for name in ("tervory-tank", "tervory-zinzan", "tervory-pay", "tervory-opli"):
        repo = migrate.load_repos(only=f"Tervory-USA/{name}")[0]
        assert migrate.is_production(repo, "main"), name
        assert migrate.mirror_branches(repo, ["main", "release/x"]) == []
    ini = (FORGE / "app.ini.example").read_text()
    assert "DISABLE_NEW_PUSH = true" in ini


def pytest_raises(exc):
    import pytest
    return pytest.raises(exc)
