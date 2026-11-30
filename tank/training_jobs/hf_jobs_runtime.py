"""Keep the HF Jobs launcher off Tank's own Hugging Face client.

Tank's engine pins an older huggingface-hub (tank/requirements.txt) that has no Jobs API. The
launcher (run.py) needs the client pinned in requirements.lock, which the engine image installs
by itself in a separate environment and names in the existing HF_JOBS_PYTHON setting
(tank/Dockerfile). Tank's training.py already starts run.py with HF_JOBS_PYTHON; this guard
covers any other start: it moves the launcher into that environment once, and stops with a
clear message before any Hugging Face request when the right client is not there. It never
installs a package and never falls back to another client.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

LOCK = Path(__file__).with_name('requirements.lock')
METHODS = ('list_jobs_hardware', 'run_uv_job')
ERROR = ('HF Jobs needs the huggingface-hub pinned in tank/training_jobs/requirements.lock. '
         'Rebuild the engine image, which installs it at HF_JOBS_PYTHON.')


def pinned_version(lock: Path = LOCK) -> str:
    match = re.search(r'^huggingface-hub==([^\s\\]+)', lock.read_text(), re.MULTILINE)
    if match is None:
        raise SystemExit(ERROR)
    return match.group(1)


def jobs_client_ready(version: str) -> bool:
    try:
        import huggingface_hub
    except ImportError:
        return False
    return (getattr(huggingface_hub, '__version__', None) == version
            and all(callable(getattr(huggingface_hub.HfApi, name, None)) for name in METHODS))


def ensure_jobs_runtime(script: str, *, argv: list[str] | None = None) -> None:
    arguments = sys.argv[1:] if argv is None else argv
    if '--help' in arguments or '-h' in arguments:
        return
    if jobs_client_ready(pinned_version()):
        return
    python = os.environ.get('HF_JOBS_PYTHON', '').strip()
    if not python:
        raise SystemExit(ERROR)
    try:
        already_there = Path(sys.executable).resolve() == Path(python).resolve()
    except OSError:
        already_there = False
    if already_there:
        # The configured environment itself lacks the pinned client: stop, never loop.
        raise SystemExit(ERROR)
    try:
        os.execv(python, [python, str(Path(script).resolve()), *arguments])
    except OSError:
        raise SystemExit(ERROR) from None
