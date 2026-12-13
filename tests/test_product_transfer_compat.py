"""Offline regression coverage for verified product source aliases; no provider calls."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lock = _load("transfer_compat_lock", ROOT / ".github/scripts/product_lock.py")
release = _load("transfer_compat_release", ROOT / "ops/servers/release.py")
COMMIT = "a" * 40
DIGEST = "sha256:" + "b" * 64


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _repo(root, files):
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Fixture")
    _git(root, "config", "user.email", "fixture@example.invalid")
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    return _git(root, "rev-parse", "HEAD")


def _entry(product, owner="Tervory-AI"):
    return {"repo": f"{owner}/tervory-{product}", "commit": COMMIT,
            "image": f"ghcr.io/tervory-ai/{product}", "digest": DIGEST}


@pytest.mark.parametrize("product", ["rig", "zinzan"])
@pytest.mark.parametrize("owner", ["Tervory-AI", "Tervory-USA"])
def test_cli_accepts_only_known_aliases_and_keeps_lock_format(tmp_path, monkeypatch, product, owner):
    root = tmp_path / "tank"
    original = _entry(product)
    _repo(root, {lock.LOCK: json.dumps({"schema": 1, "products": {product: original}})})
    monkeypatch.setattr(lock, "ROOT", root)
    assert lock.main(["bump", "--product", product, "--repo", f"{owner}/tervory-{product}",
                      "--commit", COMMIT, "--digest", DIGEST]) == 0
    assert json.loads((root / lock.LOCK).read_text())["products"][product] == original
    assert release.load_lock(root)[product] == original


@pytest.mark.parametrize("repo", [
    "Tervory-USA/tervory-unverified", "Tervory-USA/tervory-tiger",
    "someone/tervory-rig", "Tervory-USA/tervory-rig-fork",
])
def test_unverified_alias_fails_before_any_files_are_written(tmp_path, repo):
    with pytest.raises(SystemExit, match="not a Tervory-AI product repo"):
        lock.bump(tmp_path, "rig", repo, COMMIT, DIGEST)
    assert list(tmp_path.iterdir()) == []


def test_alias_does_not_allow_another_product_to_replace_existing_owner(tmp_path):
    root = tmp_path / "tank"
    _repo(root, {lock.LOCK: json.dumps({"schema": 1, "products": {"rig": _entry("rig")}})})
    before = (root / lock.LOCK).read_bytes()
    with pytest.raises(SystemExit, match="belongs to"):
        lock.bump(root, "rig", "Tervory-USA/tervory-zinzan", COMMIT, DIGEST)
    assert (root / lock.LOCK).read_bytes() == before
    assert _git(root, "status", "--porcelain") == ""


@pytest.mark.parametrize("declared_owner", ["Tervory-AI", "Tervory-USA"])
@pytest.mark.parametrize("recorded_owner", ["Tervory-AI", "Tervory-USA"])
def test_transferred_mirror_keeps_source_and_tree_guards(tmp_path, declared_owner, recorded_owner):
    source, root = tmp_path / "source", tmp_path / "tank"
    commit = _repo(source, {"agents/example/data.txt": "new fixture\n"})
    tree = _git(source, "rev-parse", f"{commit}:agents/example")
    _repo(root, {"agents/example/data.txt": "old fixture\n"})
    old_tree = _git(root, "rev-parse", "HEAD:agents/example")
    entry = {**_entry("rig", recorded_owner), "mirror": {"path": "agents/example", "tree": old_tree}}
    path = root / lock.LOCK
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema": 1, "products": {"rig": entry}}))
    (root / lock.MOVED).write_text(f"rig {declared_owner}/tervory-rig agents/example/ mirror\n")
    before = path.read_bytes()
    with pytest.raises(SystemExit, match="pass --source and --tree"):
        lock.bump(root, "rig", "Tervory-USA/tervory-rig", commit, DIGEST)
    with pytest.raises(SystemExit, match="is not tree"):
        lock.bump(root, "rig", "Tervory-USA/tervory-rig", commit, DIGEST,
                  source=source, tree="f" * 40)
    assert path.read_bytes() == before
    updated = lock.bump(root, "rig", "Tervory-USA/tervory-rig", commit, DIGEST,
                        source=source, tree=tree)
    assert updated == {**_entry("rig"), "commit": commit,
                       "mirror": {"path": "agents/example", "tree": tree}}
    assert _git(root, "write-tree", "--prefix=agents/example/") == tree
    assert release.load_lock(root)["rig"] == updated


def test_aliases_cannot_hide_conflicting_mirror_declarations(tmp_path):
    (tmp_path / lock.MOVED).write_text(
        "rig Tervory-AI/tervory-rig agents/one/ mirror\n"
        "rig Tervory-USA/tervory-rig agents/two/ mirror\n")
    with pytest.raises(SystemExit, match="more than one mirror"):
        lock.moved_mirror(tmp_path, "rig", "Tervory-USA/tervory-rig")


def test_mismatched_locked_and_declared_mirror_still_fails(tmp_path):
    root = tmp_path / "tank"
    entry = {**_entry("rig"), "mirror": {"path": "agents/one", "tree": "c" * 40}}
    _repo(root, {lock.LOCK: json.dumps({"schema": 1, "products": {"rig": entry}}),
                 lock.MOVED: "rig Tervory-USA/tervory-rig agents/two/ mirror\n"})
    before = (root / lock.LOCK).read_bytes()
    with pytest.raises(SystemExit, match="mirrors agents/one"):
        lock.bump(root, "rig", "Tervory-USA/tervory-rig", COMMIT, DIGEST)
    assert (root / lock.LOCK).read_bytes() == before


def test_product_workflow_uses_canonical_source_without_opening_publish_gate():
    text = (ROOT / ".github/workflows/product-image.yml").read_text()
    flow = yaml.safe_load(text)
    jobs = flow["jobs"]
    assert "Tervory-AI/tervory-tank" not in text
    assert jobs["read-proof"]["if"] == (
        "github.event_name == 'pull_request' && github.repository == 'Tervory-USA/tervory-tank'")
    assert jobs["check"]["if"] == (
        "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)")
    assert jobs["image"]["needs"] == "check"
    assert jobs["lock-pr"]["needs"] == "image"
    assert jobs["check"]["permissions"] == {"contents": "read"}
    assert jobs["image"]["permissions"] == {"contents": "read", "packages": "write"}
    assert jobs["lock-pr"]["permissions"] == {"contents": "read"}
    checkouts = [step["with"] for job in jobs.values() for step in job.get("steps", [])
                 if step.get("with", {}).get("repository")]
    assert len(checkouts) == 4
    assert all(step["repository"] == "Tervory-USA/tervory-tank" for step in checkouts)
    assert checkouts[-1]["token"] == "${{ secrets.TANK_LOCK_PR_TOKEN }}"
    assert all(step["token"] == "${{ secrets.TANK_READ_TOKEN }}" for step in checkouts[:-1])
    assert "gh pr create --repo Tervory-USA/tervory-tank" in text
    assert 'image="ghcr.io/$owner_lc/$PRODUCT"' in text


def test_autumbra_room_alias_keeps_legacy_lock_and_image(tmp_path, monkeypatch):
    root = tmp_path / "tank"
    entry = {**_entry("autumbra-room"), "repo": "Tervory-AI/tervory-autumbra"}
    _repo(root, {lock.LOCK: json.dumps({"schema": 1, "products": {"autumbra-room": entry}})})
    monkeypatch.setattr(lock, "ROOT", root)
    assert lock.main(["bump", "--product", "autumbra-room",
                      "--repo", "Tervory-USA/tervory-autumbra",
                      "--commit", COMMIT, "--digest", DIGEST]) == 0
    assert release.load_lock(root)["autumbra-room"] == entry


def test_workspace_usa_alias_and_usa_registry_image(tmp_path, monkeypatch):
    root = tmp_path / "tank"
    original = _entry("workspace")
    _repo(root, {lock.LOCK: json.dumps({"schema": 1, "products": {"workspace": original}})})
    monkeypatch.setattr(lock, "ROOT", root)
    assert lock.main(["bump", "--product", "workspace",
                      "--repo", "Tervory-USA/tervory-workspace",
                      "--image", "ghcr.io/tervory-usa/workspace",
                      "--commit", COMMIT, "--digest", DIGEST]) == 0
    expected = {**original, "image": "ghcr.io/tervory-usa/workspace"}
    assert release.load_lock(root)["workspace"] == expected
