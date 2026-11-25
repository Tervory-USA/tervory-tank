"""Exercise the real Workspace board and proxies against local HTTP boundaries."""
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_task_board_paging_and_proxy_contracts():
    result = subprocess.run(["node", "tests/task_board_client.cjs"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_task_board_browser():
    result = subprocess.run(["node", "tests/task_board_browser.cjs"], cwd=ROOT,
                            env=os.environ.copy(), capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
