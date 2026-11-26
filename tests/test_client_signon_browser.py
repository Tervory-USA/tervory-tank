"""Run explicitly after installing the pinned tests/browser and workspace dependencies."""
import json

import pytest

from fixtures.client_signon.browser_check import journey

pytest_plugins = ("test_command",)


@pytest.mark.parametrize("width", [1440, 375])
@pytest.mark.asyncio
async def test_signup_through_product_activation(width, command_pool, runtime, monkeypatch, tmp_path):
    timings = await journey(command_pool, runtime, monkeypatch, width, tmp_path)
    print(json.dumps({"width": width, "milliseconds": timings}))


def test_public_workspace_entry():
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    subprocess.run(["node", "tests/fixtures/client_signon/workspace.cjs"], cwd=root, check=True)
