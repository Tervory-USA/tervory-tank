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
