"""Diff gate (founder, 6 Nov 2026): one positive and one negative case per rule, offline."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("diff_gate", ROOT / ".github/scripts/diff_gate.py")
gate = importlib.util.module_from_spec(spec)
sys.modules["diff_gate"] = gate
spec.loader.exec_module(gate)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "placeholder@example.invalid")
    _git(tmp_path, "config", "user.name", "placeholder")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _commit(repo: Path, files: dict[str, str | None]) -> str:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "change")
    return _git(repo, "rev-parse", "HEAD")


def _run(repo, before, after, unlocked=False):
    base = _commit(repo, before)
    head = _commit(repo, after)
    rep = gate.check(base, head)
    _, code = gate.receipt(rep)
    return rep, code


def test_clean_change_passes(repo):
    rep, code = _run(repo, {"app/x.py": "a = 1\n"}, {"app/x.py": "a = 2\nb = 3\n"})
    assert code == 0 and not rep.blocks and not rep.unlockable


@pytest.mark.parametrize("line", ["import os  # noqa: F401", "x = f()  # type: ignore", "// @ts-ignore",
                                  "/* eslint-disable */"])
def test_suppressions_block(repo, line):
    name = "app/x.py" if line.startswith(("import", "x =")) else "web/x.ts"
    rep, code = _run(repo, {name: "a = 1\n"}, {name: f"a = 1\n{line}\n"})
    assert code == 1 and rep.blocks


def test_existing_suppression_is_not_flagged(repo):
    rep, code = _run(repo, {"app/x.py": "import os  # noqa: F401\n"}, {"app/x.py": "import os  # noqa: F401\nb = 1\n"})
    assert code == 0


def test_eval_exec_pickle_block_but_model_eval_passes(repo):
    rep, code = _run(repo, {"app/x.py": "a = 1\n"}, {"app/x.py": "a = 1\neval('1')\nexec('a=2')\nimport pickle\npickle.loads(b'')\n"})
    assert code == 1 and len([b for b in rep.blocks if "call" in b]) == 3
    rep, code = _run(repo, {"app/y.py": "m = None\n"}, {"app/y.py": "m = None\nm.eval()\nre_exec = 1\n"})
    assert code == 0


def test_wildcard_cors_and_extra_allow_block(repo):
    rep, code = _run(repo, {"app/x.py": "a = 1\n"},
                     {"app/x.py": "a = 1\nallow_origins=['*']\nmodel_config = ConfigDict(extra='allow')\n"})
    assert code == 1 and any("CORS" in b for b in rep.blocks) and any("extra" in b for b in rep.blocks)
    rep, code = _run(repo, {"app/y.py": "a = 1\n"}, {"app/y.py": "a = 1\nmodel_config = ConfigDict(extra='forbid')\n"})
    assert code == 0


@pytest.mark.parametrize("path", [".github/workflows/ci.yml", ".gitleaks.toml", "hermes/auth.py",
                                  "agents/x/requirements.txt", "cli/package.json", "ops/seal-check.sh"])
def test_protected_files_are_listed_for_review(repo, path):
    rep, code = _run(repo, {path: "a\n"}, {path: "b\n"})
    assert code == 0 and rep.unlockable
    _, code = gate.receipt(rep)
    assert code == 0


# Hash-locked pip requirement files and CI scripts (26 Nov 2026): one case per new pattern.
LOCK = "pytest==9.0.1 \\\n    --hash=sha256:" + "a" * 64 + "\n"


@pytest.mark.parametrize("path", [
    "tank/requirements.lock",                     # requirements*.lock
    "tank/requirements-dev.lock",                 # requirements*.lock
    "agents/base/requirements.browser.lock",      # requirements*.lock, nested
    "agents/rig/forge/gpu/meshroom-requirements.lock",  # *-requirements*.lock
    ".github/requirements-tests.lock",            # .github/requirements-*.lock
    "locks/engine.lock",                          # locks/*.lock
    "scripts/locks/router.lock",                  # **/locks/*.lock
    "tools/pins.lock",                            # any *.lock holding --hash= lines
    ".github/scripts/security_scan.py",           # .github/scripts/*
    ".github/scripts/install-security-tools.sh",  # .github/scripts/*
])
def test_hash_locks_and_ci_scripts_need_the_founder(repo, path):
    rep, code = _run(repo, {path: LOCK}, {path: LOCK.replace("9.0.1", "9.0.2").replace("a" * 64, "b" * 64)})
    assert code == 0 and any(f"{path}: protected file changed" in u for u in rep.unlockable)
    _, code = gate.receipt(rep)
    assert code == 0


def test_deleting_or_renaming_a_hash_lock_needs_the_founder(repo):
    rep, code = _run(repo, {"tools/pins.lock": LOCK}, {"tools/pins.lock": None, "tools/pins2.lock": "pytest\n"})
    assert code == 0 and any("tools/pins.lock: protected file deleted" in u for u in rep.unlockable)


@pytest.mark.parametrize("path", ["Cargo.lock", "web/Gemfile.lock", "flake.lock", "composer.lock",
                                  "ops/run/deploy.lock", "scripts/lockstep.lock", ".github/actions.lock"])
def test_unrelated_lock_files_pass(repo, path):
    rep, code = _run(repo, {path: "a\n"}, {path: "b\n"})
    assert code == 0 and not rep.unlockable


def test_rls_lines_in_nested_schema_are_listed_for_review(repo):
    rep, code = _run(repo, {"agents/z/schema.sql": "CREATE TABLE t(a int);\n"},
                     {"agents/z/schema.sql": "CREATE TABLE t(a int);\nCREATE POLICY p ON t USING (true);\n"})
    assert code == 0 and any("RLS" in u for u in rep.unlockable)
    rep, code = _run(repo, {"tank/schema.sql": "CREATE TABLE t(a int);\n"},
                     {"tank/schema.sql": "CREATE TABLE t(a int);\nCREATE INDEX i ON t(a);\n"})
    assert code == 0


def test_policy_table_columns_pass_but_access_rules_need_the_founder(repo):
    base = "CREATE TABLE IF NOT EXISTS tank.policy (task_type text);\n"
    rep, code = _run(repo, {"tank/schema.sql": base},
                     {"tank/schema.sql": base + "-- Routing policy TTL per task type.\n"
                      "ALTER TABLE tank.policy ADD COLUMN IF NOT EXISTS cache_ttl_seconds integer;\n"})
    assert code == 0 and not rep.unlockable
    for line in ("ALTER TABLE tank.policy ENABLE ROW LEVEL SECURITY;", "DROP POLICY p ON tank.policy;",
                 "  GRANT SELECT ON tank.policy TO app;", "REVOKE ALL ON tank.policy FROM app;"):
        rep, code = _run(repo, {"tank/schema.sql": base}, {"tank/schema.sql": base + line + "\n"})
        assert code == 0 and rep.unlockable, line


def test_nested_compose_risks_block_but_plain_edits_pass(repo):
    rep, code = _run(repo, {"agents/zenas/docker-compose.za.yml": "services:\n  a:\n    image: x\n"},
                     {"agents/zenas/docker-compose.za.yml": "services:\n  a:\n    image: x\n    privileged: true\n    volumes:\n      - /var/run/docker.sock:/var/run/docker.sock\n"})
    assert code == 1 and any("privileged" in b for b in rep.blocks) and any("socket" in b for b in rep.blocks)
    rep, code = _run(repo, {"agents/tiger/docker-compose.yml": "services:\n  a:\n    image: x\n"},
                     {"agents/tiger/docker-compose.yml": "services:\n  a:\n    image: y\n    environment:\n      HF_TOKEN: ${HF_TOKEN}\n"})
    assert code == 0


def test_removed_hardening_needs_the_founder(repo):
    rep, code = _run(repo, {"agents/x/docker-compose.yml": "services:\n  a:\n    read_only: true\n    cap_drop: [ALL]\n"},
                     {"agents/x/docker-compose.yml": "services:\n  a:\n    image: x\n"})
    assert code == 0 and rep.unlockable


def test_adding_tests_passes_and_removing_an_assert_blocks(repo):
    before = "def test_a():\n    assert 1\n    assert 2\n"
    rep, code = _run(repo, {"tests/test_a.py": before}, {"tests/test_a.py": before + "\ndef test_b():\n    assert 3\n"})
    assert code == 0
    rep, code = _run(repo, {"tests/test_c.py": before}, {"tests/test_c.py": "def test_a():\n    assert 1\n"})
    assert code == 0 and any("asserts" in u for u in rep.unlockable)


def test_skip_only_and_loose_xfail_block_strict_xfail_passes(repo):
    base = "import pytest\n\ndef test_a():\n    assert 1\n"
    rep, code = _run(repo, {"tests/test_d.py": base}, {"tests/test_d.py": base + "\n@pytest.mark.skip\ndef test_b():\n    assert 1\n"})
    assert code == 1
    rep, code = _run(repo, {"tests/test_e.py": base}, {"tests/test_e.py": base + "\n@pytest.mark.xfail(reason='x')\ndef test_b():\n    assert 1\n"})
    assert code == 1
    rep, code = _run(repo, {"tests/test_f.py": base},
                     {"tests/test_f.py": base + "\n@pytest.mark.xfail(strict=True, reason='codex/hermes-user-scope')\ndef test_b():\n    assert 1\n"})
    assert code == 0
    rep, code = _run(repo, {"web/a.test.ts": "it('a', () => expect(1))\n"}, {"web/a.test.ts": "it.only('a', () => expect(1))\n"})
    assert code == 1


def test_deleting_a_test_file_needs_the_founder(repo):
    rep, code = _run(repo, {"tests/test_g.py": "def test_a():\n    assert 1\n"}, {"tests/test_g.py": None})
    assert code == 0 and any("deleted" in u for u in rep.unlockable)


def test_warnings_never_block(repo):
    rep, code = _run(repo, {"app/x.py": "a = 1\n"}, {"app/big.py": "x = 1\n" * 300})
    assert code == 0 and any("cap 250" in w for w in rep.warnings)


def test_workflow_has_no_founder_unlock_label():
    # Founder, 6 Dec 2026: no founder-unlock label. Protected changes are listed, not blocked.
    text = (ROOT / ".github/workflows/diff-gate.yml").read_text(encoding="utf-8")
    assert "FOUNDER_UNLOCK" not in text and "founder-unlock\")" not in text
    assert "unlabeled" not in text
    assert "FOUNDER_UNLOCK" not in (ROOT / "scripts/precheck.sh").read_text(encoding="utf-8")


# ---------------------------------------------------------------- moved products (25 Nov 2026)

MOVED = ("skala Tervory-AI/tervory-skala tank/skills/ mirror\n"
         "skala Tervory-AI/tervory-skala tests/test_skills_offline.py\n"
         "tiger Tervory-AI/tervory-tiger agents/tiger/\n"
         "tiger Tervory-AI/tervory-tiger tests/*tiger*\n")


def _lock(tree: str, commit=None, digest=None) -> str:
    import json
    return json.dumps({"schema": 1, "products": {"skala": {
        "repo": "Tervory-AI/tervory-skala", "commit": commit, "image": "ghcr.io/tervory-ai/skala",
        "digest": digest, "mirror": {"path": "tank/skills", "tree": tree}}}})


def _tree(repo, rev, path="tank/skills"):
    return _git(repo, "rev-parse", f"{rev}:{path}")


def _split(repo):
    """A base commit with the moved list and a lock whose mirror tree matches tank/skills."""
    _commit(repo, {"MOVED-PATHS.txt": MOVED, "tank/skills/a/run.py": "x = 1\n"})
    tree = _tree(repo, "HEAD")
    return _commit(repo, {"ops/servers/products-lock.json": _lock(tree)})


def test_parse_moved_rejects_bad_lines():
    with pytest.raises(ValueError):
        gate.parse_moved("skala tank/skills/\n")
    with pytest.raises(ValueError):
        gate.parse_moved("skala Tervory-AI/tervory-skala tank/skills/ copy\n")
    moved = gate.parse_moved("# comment\n\nskala Tervory-AI/tervory-skala tank/skills/ mirror  # engine\n")
    assert moved == [gate.Moved("skala", "Tervory-AI/tervory-skala", "tank/skills/", True)]


@pytest.mark.parametrize("path", ["agents/tiger/app.py", "tests/test_tiger_watch.py", "tests/test_skills_offline.py"])
def test_change_under_moved_path_blocks_and_names_repo(repo, path):
    base = _split(repo)
    head = _commit(repo, {path: "x = 1\n"})
    rep = gate.check(base, head)
    _, code = gate.receipt(rep)  # founder-unlock does not free a moved path
    assert code == 1
    repo_name = "Tervory-AI/tervory-skala" if "skills" in path else "Tervory-AI/tervory-tiger"
    assert any(path in b and repo_name in b for b in rep.blocks)


def test_moved_list_from_base_still_counts(repo):
    base = _split(repo)
    head = _commit(repo, {"MOVED-PATHS.txt": "", "agents/tiger/app.py": "x = 2\n"})
    rep = gate.check(base, head)
    assert any("agents/tiger/app.py" in b and "tervory-tiger" in b for b in rep.blocks)
    assert any("MOVED-PATHS.txt: protected" in u for u in rep.unlockable)


def test_deleting_a_moved_path_is_the_move(repo):
    base = _commit(repo, {"MOVED-PATHS.txt": MOVED, "agents/tiger/app.py": "x = 1\n", "app/x.py": "a = 1\n"})
    head = _commit(repo, {"agents/tiger/app.py": None})
    rep = gate.check(base, head)
    assert not rep.blocks


def test_unmoved_paths_are_untouched(repo):
    base = _split(repo)
    head = _commit(repo, {"agents/rig/app.py": "x = 1\n", "tank/skala.py": "y = 2\n"})
    rep = gate.check(base, head)
    assert not rep.blocks


def test_mirror_change_without_lock_bump_blocks(repo):
    base = _split(repo)
    head = _commit(repo, {"tank/skills/a/run.py": "x = 2\n"})
    rep = gate.check(base, head)
    assert any("tank/skills/a/run.py" in b and "lock bump" in b for b in rep.blocks)


def test_mirror_change_in_matching_lock_bump_passes(repo):
    base = _split(repo)
    _commit(repo, {"tank/skills/a/run.py": "x = 2\n", "tank/skills/b/run.py": "y = 1\n"})
    tree = _tree(repo, "HEAD")
    head = _commit(repo, {"ops/servers/products-lock.json": _lock(tree, "a" * 40, "sha256:" + "b" * 64)})
    rep = gate.check(base, head)
    assert not rep.blocks


def test_mirror_bump_with_wrong_tree_blocks(repo):
    base = _split(repo)
    head = _commit(repo, {"tank/skills/a/run.py": "x = 2\n",
                          "ops/servers/products-lock.json": _lock("c" * 40, "a" * 40, "sha256:" + "b" * 64)})
    rep = gate.check(base, head)
    assert any("not the tree the lock records" in b for b in rep.blocks)
    assert any("tank/skills/a/run.py" in b for b in rep.blocks)


def test_mirror_bump_without_built_digest_blocks(repo):
    base = _split(repo)
    _commit(repo, {"tank/skills/a/run.py": "x = 2\n"})
    tree = _tree(repo, "HEAD")
    head = _commit(repo, {"ops/servers/products-lock.json": _lock(tree, "a" * 40, None)})
    rep = gate.check(base, head)
    assert any("tank/skills/a/run.py" in b for b in rep.blocks)


def test_repository_moved_list_and_lock_agree():
    """Tank's own MOVED-PATHS.txt parses, and every mirror path's tree is the one the lock records."""
    import json
    moved = gate.parse_moved((ROOT / "MOVED-PATHS.txt").read_text())
    lock = json.loads((ROOT / "ops/servers/products-lock.json").read_text())["products"]
    for m in moved:
        assert not any((ROOT / p).exists() for p in [m.pattern] if not m.mirror and "*" not in p and not p.endswith("/")), m
        if m.mirror:
            entry = lock[m.product]
            if "mirror" not in entry:
                # A mirror whose first lock bump is still to come (Zenas's engine.py): Tank holds no
                # copy of it yet, so nothing can drift. That bump brings the file and records its tree.
                assert entry["repo"] == m.repo and not (ROOT / m.pattern.rstrip("/")).exists(), m
                continue
            assert entry["repo"] == m.repo and entry["mirror"]["path"] == m.pattern.rstrip("/")
            tree = subprocess.run(["git", "-C", str(ROOT), "rev-parse", f"HEAD:{entry['mirror']['path']}"],
                                  capture_output=True, text=True).stdout.strip()
            assert tree == entry["mirror"]["tree"]
