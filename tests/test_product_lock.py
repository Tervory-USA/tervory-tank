"""Lock bumps from a product repo (.github/scripts/product_lock.py), checked by the diff gate.

A product repo builds its image, then product-image.yml bumps its line in
ops/servers/products-lock.json in a Tank pull request. For Skala, whose skill packages the
engine loads, the bump also replaces Tank's mirror with the product's tree at that commit.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lock = _load("product_lock", ROOT / ".github/scripts/product_lock.py")
gate = _load("diff_gate_for_lock", ROOT / ".github/scripts/diff_gate.py")
DIGEST = "sha256:" + "a" * 64


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def _repo(path: Path, files: dict[str, str]) -> str:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "placeholder@example.invalid")
    _git(path, "config", "user.name", "placeholder")
    return _write(path, files)


def _write(path: Path, files: dict[str, str | None]) -> str:
    for name, text in files.items():
        target = path / name
        if text is None:
            target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "--allow-empty", "-m", "change")
    return _git(path, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path):
    skala = tmp_path / "skala"
    commit = _repo(skala, {"tank/skills/a/run.py": "x = 2\n", "tank/skills/b/run.py": "y = 1\n",
                           "tests/test_a.py": "def test_a():\n    assert True\n"})
    (skala / "tank/skills/b/run.py").chmod(0o755)
    commit = _write(skala, {})  # the executable bit is part of the tree
    tank = tmp_path / "tank"
    _repo(tank, {"MOVED-PATHS.txt": "skala Tervory-AI/tervory-skala tank/skills/ mirror\n",
                 "tank/skills/a/run.py": "x = 1\n", "tank/skills/old/run.py": "z = 0\n"})
    tree = _git(tank, "rev-parse", "HEAD:tank/skills")
    base = _write(tank, {lock.LOCK: json.dumps({"schema": 1, "products": {"skala": {
        "repo": "Tervory-AI/tervory-skala", "commit": None, "image": "ghcr.io/tervory-ai/skala", "digest": None,
        "mirror": {"path": "tank/skills", "tree": tree}}}})})
    return skala, commit, tank, base


def test_bump_syncs_the_mirror_and_the_diff_gate_accepts_it(repos, monkeypatch):
    skala, commit, tank, base = repos
    tree = _git(skala, "rev-parse", f"{commit}:tank/skills")
    entry = lock.bump(tank, "skala", "Tervory-AI/tervory-skala", commit, DIGEST, source=skala, tree=tree)
    assert entry == {"repo": "Tervory-AI/tervory-skala", "commit": commit, "image": "ghcr.io/tervory-ai/skala",
                     "digest": DIGEST, "mirror": {"path": "tank/skills", "tree": tree}}
    _git(tank, "commit", "-q", "-m", "bump")
    head = _git(tank, "rev-parse", "HEAD")
    assert _git(tank, "rev-parse", "HEAD:tank/skills") == tree, "byte for byte, modes included"
    assert not (tank / "tank/skills/old").exists(), "files the product removed leave Tank too"
    assert not (tank / "tests/test_a.py").exists(), "only the mirror path is copied"
    monkeypatch.chdir(tank)
    rep = gate.check(base, head)
    assert not rep.blocks


def test_bump_refuses_a_tree_that_is_not_the_products(repos):
    skala, commit, tank, _ = repos
    with pytest.raises(SystemExit, match="is not tree"):
        lock.bump(tank, "skala", "Tervory-AI/tervory-skala", commit, DIGEST, source=skala, tree="b" * 40)
    assert json.loads((tank / lock.LOCK).read_text())["products"]["skala"]["commit"] is None


def test_bump_needs_the_source_for_a_mirror_and_valid_values(repos):
    skala, commit, tank, _ = repos
    with pytest.raises(SystemExit, match="pass --source and --tree"):
        lock.bump(tank, "skala", "Tervory-AI/tervory-skala", commit, DIGEST)
    with pytest.raises(SystemExit, match="full sha"):
        lock.bump(tank, "skala", "Tervory-AI/tervory-skala", "abc", DIGEST)
    with pytest.raises(SystemExit, match="belongs to"):
        lock.bump(tank, "skala", "Tervory-AI/tervory-tiger", commit, DIGEST)
    with pytest.raises(SystemExit, match="not a Tervory-AI product repo"):
        lock.bump(tank, "skala", "someone/else", commit, DIGEST)


def test_bump_of_a_product_without_a_mirror_writes_only_its_line(repos):
    _, commit, tank, base = repos
    entry = lock.bump(tank, "tiger", "Tervory-AI/tervory-tiger", commit, DIGEST)
    assert entry["image"] == "ghcr.io/tervory-ai/tiger"
    data = json.loads((tank / lock.LOCK).read_text())["products"]
    assert data["skala"]["commit"] is None and data["tiger"]["commit"] == commit
    assert _git(tank, "diff", "--cached", "--name-only") == lock.LOCK


def test_first_bump_of_a_moved_mirror_replaces_tanks_copy(repos, monkeypatch):
    # A product's first lock line has no "mirror" yet: the path comes from MOVED-PATHS.txt, so the
    # bump cannot move the commit and digest while Tank keeps its own copy (Base, Market Lab, Rig).
    skala, commit, tank, _ = repos
    data = json.loads((tank / lock.LOCK).read_text())
    del data["products"]["skala"]
    base = _write(tank, {lock.LOCK: json.dumps(data)})
    tree = _git(skala, "rev-parse", f"{commit}:tank/skills")
    entry = lock.bump(tank, "skala", "Tervory-AI/tervory-skala", commit, DIGEST, source=skala, tree=tree)
    assert entry["mirror"] == {"path": "tank/skills", "tree": tree}
    _git(tank, "commit", "-q", "-m", "bump")
    head = _git(tank, "rev-parse", "HEAD")
    assert _git(tank, "rev-parse", "HEAD:tank/skills") == tree
    assert not (tank / "tank/skills/old").exists()
    monkeypatch.chdir(tank)
    assert not gate.check(base, head).blocks


def test_first_bump_of_a_moved_mirror_needs_its_tree(repos):
    _, commit, tank, _ = repos
    data = json.loads((tank / lock.LOCK).read_text())
    del data["products"]["skala"]
    _write(tank, {lock.LOCK: json.dumps(data)})
    with pytest.raises(SystemExit, match="keeps a mirror at tank/skills: pass --source and --tree"):
        lock.bump(tank, "skala", "Tervory-AI/tervory-skala", commit, DIGEST)
    assert "skala" not in json.loads((tank / lock.LOCK).read_text())["products"]


def test_bump_refuses_a_mirror_tree_tank_does_not_keep(repos):
    skala, commit, tank, _ = repos
    tree = _git(skala, "rev-parse", f"{commit}:tank/skills")
    with pytest.raises(SystemExit, match="Tank keeps no mirror of it"):
        lock.bump(tank, "tiger", "Tervory-AI/tervory-tiger", commit, DIGEST, source=skala, tree=tree)
    assert "tiger" not in json.loads((tank / lock.LOCK).read_text())["products"]


def test_bump_refuses_a_lock_mirror_that_moved_paths_disagrees_with(repos):
    skala, commit, tank, _ = repos
    _write(tank, {"MOVED-PATHS.txt": "skala Tervory-AI/tervory-skala tank/other/ mirror\n"})
    tree = _git(skala, "rev-parse", f"{commit}:tank/skills")
    with pytest.raises(SystemExit, match="lock mirrors tank/skills but MOVED-PATHS.txt mirrors tank/other"):
        lock.bump(tank, "skala", "Tervory-AI/tervory-skala", commit, DIGEST, source=skala, tree=tree)


def test_bump_rehashes_files_whose_size_and_mtime_look_unchanged(repos, monkeypatch):
    # tar keeps the archive's mtimes. A product file of the same size as Tank's copy, extracted with
    # the mtime Tank's index already records, must still replace Tank's blob (no stale bytes kept).
    skala, _, tank, _ = repos
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:00:00Z")
    commit = _write(skala, {"tank/skills/a/run.py": "x = 3\n"})
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    stamp = int(_git(skala, "show", "-s", "--format=%ct", commit))
    _git(tank, "config", "core.checkStat", "minimal")
    _git(tank, "config", "core.trustctime", "false")
    os.utime(tank / "tank/skills/a/run.py", (stamp, stamp))
    _git(tank, "update-index", "--refresh")
    tree = _git(skala, "rev-parse", f"{commit}:tank/skills")
    lock.bump(tank, "skala", "Tervory-AI/tervory-skala", commit, DIGEST, source=skala, tree=tree)
    assert (tank / "tank/skills/a/run.py").read_text() == "x = 3\n"
    assert _git(tank, "write-tree", "--prefix=tank/skills/") == tree
