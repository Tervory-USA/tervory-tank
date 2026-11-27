"""The actual Tank, actual Market Lab and actual Tiger on local Postgres."""

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_warning_job_on_real_tank(tmp_path):
    target = urlsplit(os.environ.get("DATABASE_URL", ""))
    if target.hostname not in {"127.0.0.1", "localhost"} or not target.path.endswith("_test"):
        pytest.skip("requires a loopback *_test Postgres database")
    # Run the room's CLI with its own imports, as the warning service runs in production.
    check = ROOT / "agents/market_lab/warning_proof/check.py"
    result = subprocess.run([sys.executable, str(check), "--output", str(tmp_path)], cwd=ROOT)
    if result.returncode:
        services_log = tmp_path / "services.log"
        if services_log.exists():
            print(services_log.read_text())
    result.check_returncode()
    assert json.loads((tmp_path / "job.json").read_text())["result"] == "passed"
