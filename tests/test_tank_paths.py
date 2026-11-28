"""The Tank paths of a product Dockerfile's COPY --from=tank lines (.github/scripts/tank_paths.py).

product-image.yml records them on the image and release.py compares exactly those paths, so the
parser accepts one plain shape and refuses everything else by Dockerfile line.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github/scripts/tank_paths.py"


def run(tmp_path: Path, text: str) -> subprocess.CompletedProcess:
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(text)
    return subprocess.run([sys.executable, str(SCRIPT), str(dockerfile)], capture_output=True, text=True)


def test_no_tank_lines_prints_an_empty_line(tmp_path):
    out = run(tmp_path, "FROM python:3.12\nCOPY . /app\nCOPY --from=builder /wheels /wheels\n")
    assert (out.returncode, out.stdout) == (0, "\n")


def test_paths_are_sorted_and_joined_by_one_space(tmp_path):
    out = run(tmp_path, "FROM python:3.12\n"
                        "COPY --from=tank tank/request_identity.py /app/request_identity.py\n"
                        "COPY --from=tank agents/_chassis/chassis /app/chassis\n")
    assert (out.returncode, out.stdout) == (0, "agents/_chassis/chassis tank/request_identity.py\n")


def test_a_duplicate_is_printed_once(tmp_path):
    out = run(tmp_path, "COPY --from=tank agents/_chassis/chassis /app/chassis\n"
                        "COPY --from=tank ./agents/_chassis/chassis/ /srv/chassis\n")
    assert (out.returncode, out.stdout) == (0, "agents/_chassis/chassis\n")


def test_a_continuation_line_is_joined_before_parsing(tmp_path):
    out = run(tmp_path, "COPY --from=tank \\\n    agents/_chassis/chassis \\\n    /app/chassis\nRUN true\n")
    assert (out.returncode, out.stdout) == (0, "agents/_chassis/chassis\n")


def test_lower_case_copy_is_accepted(tmp_path):
    out = run(tmp_path, "copy --from=tank agents/_chassis/chassis /app/chassis\n")
    assert (out.returncode, out.stdout) == (0, "agents/_chassis/chassis\n")


@pytest.mark.parametrize("line, message", [
    ("COPY --from=tank tank/a.py tank/b.py /app/", "exactly one source and one destination"),
    ("COPY --from=tank tank/a.py", "exactly one source and one destination"),
    ("COPY --from=tank tank/*.py /app/", "glob characters"),
    ("COPY --from=tank tank/a?.py /app/", "glob characters"),
    ("COPY --from=tank tank/[ab].py /app/", "glob characters"),
    ("COPY --from=tank ../secrets /app/", "must not contain .."),
    ("COPY --from=tank tank/../../etc /app/", "must not contain .."),
    ("COPY --from=tank /etc/passwd /app/", "relative to Tank's root"),
    ("COPY --from=tank --chown=app:app tank/a.py /app/", "no other flag"),
    ("COPY --chown=app:app --from=tank tank/a.py /app/", "no other flag"),
    ("COPY --from=tank . /app/", "not Tank's whole root"),
    ('COPY --from=tank ["tank/a.py", "/app/"]', "not a JSON list"),
])
def test_anything_else_is_refused_by_line(tmp_path, line, message):
    out = run(tmp_path, "FROM python:3.12\n" + line + "\n")
    assert out.returncode == 1 and out.stdout == ""
    assert out.stderr.count("\n") == 1 and "line 2" in out.stderr and message in out.stderr


def test_a_refused_continued_line_names_its_first_line(tmp_path):
    out = run(tmp_path, "FROM python:3.12\nRUN true\nCOPY --from=tank \\\n  tank/a.py tank/b.py \\\n  /app/\n")
    assert out.returncode == 1 and "line 3" in out.stderr


def test_a_missing_dockerfile_is_one_line(tmp_path):
    out = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "none")], capture_output=True, text=True)
    assert out.returncode == 1 and out.stderr.count("\n") == 1
