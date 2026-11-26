import subprocess
import sys
from pathlib import Path


def test_atomic_crm_journal_and_tenant_isolation(tmp_path):
    script = Path(__file__).parent / "fixtures/exchange/journal_check.py"
    subprocess.run(
        [sys.executable, str(script), str(tmp_path / "postgres")],
        check=True,
        timeout=90,
    )
