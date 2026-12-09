"""The offline suite fails fast, with stacks, instead of hanging until the job timeout.

ci run 41241674166 (31 Oct 2026): xdist worker gw0 died in tests/test_rig_landing_overflow.py
at 21:17:42 UTC, then the tank job printed nothing until its 30-minute timeout cancelled it
at 21:32:44 UTC. These tests run real pytest/xdist subprocesses on tiny fixture suites.
"""
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "offline_suite.py"


def _suite():
    spec = importlib.util.spec_from_file_location("offline_suite_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _arg(args, name):
    return args[args.index(name) + 1]


def test_crash_ends_the_run_and_stacks_print_before_the_test_timeout():
    args = _suite().pytest_args("auto", "300")
    assert _arg(args, "--max-worker-restart") == "0"
    assert _arg(args, "--timeout") == "300" and _arg(args, "--timeout-method") == "thread"
    assert _arg(args, "-o") == "faulthandler_timeout=240"
    assert _suite()._faulthandler(0) == [] and _suite()._faulthandler(60) == ["-o", "faulthandler_timeout=30"]


def test_budgets_cover_every_run_and_fit_inside_the_tank_job_timeout():
    suite = _suite()
    assert set(suite.BUDGETS) == {"main", *suite.ALONE}
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["tank"]
    setup = 4 * 60  # checkout, installs, Chromium, npm ci: about 1.5 minutes on main
    assert sum(suite.BUDGETS.values()) + setup <= job["timeout-minutes"] * 60
    # Slowest main run on hosted runners, 31 Oct 2026, was 834s: keep real headroom.
    assert suite.BUDGETS["main"] >= 834 * 1.25


def test_over_budget_run_dumps_stacks_and_kills_the_whole_group(tmp_path):
    child = tmp_path / "child.py"
    pidfile = tmp_path / "grandchild.pid"
    child.write_text(
        "import faulthandler, subprocess, sys, time\n"
        "faulthandler.enable()\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "def stuck_here():\n    time.sleep(600)\n"
        "stuck_here()\n")
    out = tmp_path / "out.txt"
    t0 = time.monotonic()
    with out.open("w") as fh:
        code = _suite().run([sys.executable, str(child)], 3, "fixture", grace=5, stdout=fh, stderr=subprocess.STDOUT)
    assert code == _suite().OVER_BUDGET and time.monotonic() - t0 < 30
    assert "stuck_here" in out.read_text()  # faulthandler stack from SIGABRT
    grandchild = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(grandchild, 0)
            # Minimal container init processes may leave an already killed
            # orphan as a zombie; a retained PID is not a running process.
            status = Path(f"/proc/{grandchild}/stat")
            try:
                if status.is_file() and status.read_text().rpartition(") ")[2].split()[0] == "Z":
                    break
            except FileNotFoundError:
                break
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(grandchild, signal.SIGKILL)
        pytest.fail("a process started by the run outlived its budget")


def _fixture_suite(tmp_path, body):
    for name in ("a", "b", "c"):
        (tmp_path / f"test_{name}.py").write_text(body if name == "a" else "def test_ok():\n    pass\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    return tmp_path


@pytest.mark.parametrize("body, needle", [
    ("import os\ndef test_native_crash():\n    os._exit(9)\n", "test_native_crash"),
    ("import time\ndef test_hangs():\n    time.sleep(60)\n", "test_hangs"),
])
def test_worker_crash_or_hang_fails_the_run_fast_with_the_test_named(tmp_path, body, needle):
    suite = _suite()
    folder = _fixture_suite(tmp_path, body)
    args = suite.pytest_args("2", "6")  # hang: stack printed at 3s, worker killed at 6s
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    out = tmp_path / "out.txt"
    t0 = time.monotonic()
    with out.open("w") as fh:
        code = suite.run([*args, "-p", "no:randomly", str(folder)], 90, "fixture", cwd=folder, env=env,
                         stdout=fh, stderr=subprocess.STDOUT)
    text = out.read_text()
    assert code != 0, text
    assert time.monotonic() - t0 < 60, text
    assert needle in text and ("node down" in text or "crashed" in text), text
    if needle == "test_hangs":
        # faulthandler's stack, with the hung test's own frame, before the worker is killed
        assert "Timeout (0:00:03)!" in text and 'test_a.py", line 3 in test_hangs' in text, text


def _never_ran_hooks() -> str:
    """The 'tests that never ran' section of tests/conftest.py, as its own conftest."""
    text = (ROOT / "tests" / "conftest.py").read_text()
    start = text.index("# --- Tests that never ran")
    end = text.find("\n# --- ", start + 1)
    return "import pytest\n\n" + text[start:None if end < 0 else end]


_RAN_BEFORE_THE_CRASH = (
    "import os, pytest\n"
    "@pytest.mark.skip(reason='skipped counts as ran')\n"
    "def test_1_skipped():\n    pass\n"
    "@pytest.mark.xfail(reason='xfailed counts as ran', strict=True)\n"
    "def test_2_xfailed():\n    assert False\n"
    "def test_3_passes():\n    pass\n")


@pytest.mark.parametrize("crash, expected", [
    # one worker, files in order: a's skip, xfail, pass and crash ran; a's last test, b and c never did
    (True, "::error::3 of 7 collected tests never ran"),
    (False, None),  # a full run, skips and xfails included, prints nothing
])
def test_a_crash_says_how_many_collected_tests_never_ran(tmp_path, crash, expected):
    suite = _suite()
    body = _RAN_BEFORE_THE_CRASH + ("def test_4_kills_its_worker():\n    os._exit(9)\n" if crash
                                    else "def test_4_passes():\n    pass\n") + "def test_5_after():\n    pass\n"
    folder = _fixture_suite(tmp_path, body)
    (folder / "conftest.py").write_text(_never_ran_hooks())
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    out = tmp_path / "out.txt"
    with out.open("w") as fh:
        code = suite.run([*suite.pytest_args("1", "30"), "-p", "no:randomly", str(folder)], 90, "fixture",
                         cwd=folder, env=env, stdout=fh, stderr=subprocess.STDOUT)
    text = out.read_text()
    print(text)
    never = [line for line in text.splitlines() if "never ran" in line]
    if expected:
        assert code != 0 and "test_4_kills_its_worker" in text, text
        assert never == [expected], text
    else:
        assert code == 0 and "5 passed, 1 skipped, 1 xfailed" in text, text
        assert never == [], text


def test_a_cancel_re_raises_the_interrupt_even_when_the_child_ignores_sigint(tmp_path):
    child = tmp_path / "child.py"
    child.write_text("import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\ntime.sleep(600)\n")

    def cancel(signum, frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGALRM, cancel)
    signal.setitimer(signal.ITIMER_REAL, 1)
    t0 = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):  # not subprocess.TimeoutExpired from the grace wait
            _suite().run([sys.executable, str(child)], 60, "fixture", grace=1)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert time.monotonic() - t0 < 20


def test_shards_cover_every_collected_file_exactly_once_and_stay_balanced():
    suite = _suite()
    counts = {f"tests/test_{i:03d}.py": (i * 7) % 23 + 1 for i in range(200)}
    shards = [suite.split_files(counts, index, 3) for index in (1, 2, 3)]
    assert sorted(f for shard in shards for f in shard) == sorted(counts)
    assert shards == [suite.split_files(dict(reversed(counts.items())), index, 3) for index in (1, 2, 3)]
    loads = [sum(counts[f] for f in shard) for shard in shards]
    assert max(loads) - min(loads) <= max(counts.values())


def test_ci_runs_ten_shards_and_unsharded_runs_everything(monkeypatch):
    suite = _suite()
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["tank"]
    # 9 Dec 2026: lock-only PRs use one shard (tests/test_ci_minutes_workflows.py); every other
    # pull request keeps ten. The expression's fallback is the full matrix.
    shard = job["strategy"]["matrix"]["shard"]
    full = json.loads(shard.split("|| '", 1)[1].split("'", 1)[0])
    assert full == list(range(1, 11)) and job["strategy"]["fail-fast"] is False
    step = next(s for s in job["steps"] if s.get("name") == "Full offline test suite")
    assert step["env"]["SUITE_SHARDS"].split("|| '", 1)[1].split("'", 1)[0] == str(len(full))
    monkeypatch.delenv("SUITE_SHARDS", raising=False)
    monkeypatch.delenv("SUITE_SHARD", raising=False)
    assert suite.shard_of() == (1, 1)
    monkeypatch.setenv("SUITE_SHARDS", "10")
    monkeypatch.setenv("SUITE_SHARD", "11")
    with pytest.raises(SystemExit):
        suite.shard_of()


@pytest.mark.parametrize("count", [1, 2, 3, 6, 10])
def test_each_alone_group_runs_on_exactly_one_shard(count, monkeypatch):
    suite = _suite()
    # tests/tiger_g5 and tests/zenas_regulation_alerts moved with Tiger and Zenas: no group is left.
    assert suite.ALONE == []
    # The placement rule still holds for any group listed again.
    monkeypatch.setattr(suite, "ALONE", ["tests/group_a", "tests/group_b"])
    owners = {p: [i for i in range(1, count + 1) if p in suite.alone_for(i, count)] for p in suite.ALONE}
    assert all(len(shards) == 1 for shards in owners.values()), owners
    if count >= len(suite.ALONE):
        assert len({shards[0] for shards in owners.values()}) == len(suite.ALONE)
    if count in (6, 10):
        assert owners == {"tests/group_a": [1], "tests/group_b": [2]}
