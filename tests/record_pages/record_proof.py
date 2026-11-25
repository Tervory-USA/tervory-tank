"""Render the approved Workspace record pages offline (tests/record_pages/browser.cjs).

frames() compares every approved frame at 1440 and 375 with its Figma screenshot.
render() feeds real rows through the production Workspace model and components and
returns what each width shows. CI's pinned test tools (tests/acceptance/tiger-browser)
are used unless TIGER_TEST_TOOLS names another already-installed prefix.
"""
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = 'tests/record_pages/browser.cjs'


def _run(env_extra: dict[str, str]) -> str:
    env = dict(os.environ, **env_extra)
    env.setdefault('TIGER_TEST_TOOLS', str(ROOT / 'tests/acceptance/tiger-browser/node_modules'))
    result = subprocess.run(['node', SCRIPT], cwd=ROOT, env=env, capture_output=True, text=True, timeout=240)
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return result.stdout


def frames() -> str:
    return _run({})


def render(view: str, data: dict, folder: Path) -> list[dict]:
    file = folder / f'record-page-{view}.json'
    file.write_text(json.dumps(data, default=str))
    output = _run({'RECORD_PAGES_DATA': str(file), 'RECORD_PAGES_VIEW': view})
    return [json.loads(line[5:]) for line in output.splitlines() if line.startswith('DATA ')]
