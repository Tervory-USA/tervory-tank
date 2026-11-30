"""Every image build Tank runs from a product's mirrored Dockerfile passes Tank as the "tank" context.

One Tank (29 Nov 2026): product Dockerfiles take Tank files only with COPY --from=tank, and
product-image.yml supplies that context with --build-context tank=<Tank checkout>. Tank keeps
mirrors of those Dockerfiles (the "mirror" lines of MOVED-PATHS.txt). A Tank test or workflow that
builds one without the context makes Docker look for an image called "tank" (pull access denied),
which is how lock pull request #1182 went red. This finds every such build in Tank's own tests,
workflows and scripts, and fails if one does not pass the context.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = re.compile(r"""docker["',\s]+build\b|buildx["',\s]+build\b|\bpodman["',\s]+build\b""")
WINDOW = 4  # a build command and its flags span at most this many lines in these files


def mirrors() -> list[str]:
    paths = []
    for line in (ROOT / "MOVED-PATHS.txt").read_text(encoding="utf-8").splitlines():
        fields = line.split("#", 1)[0].split()
        if len(fields) == 4 and fields[3] == "mirror":
            paths.append(fields[2].rstrip("/") + "/")
    return paths


def sources() -> list[Path]:
    files = [*ROOT.glob(".github/workflows/*.yml"), *ROOT.glob(".github/scripts/*.py"),
             *ROOT.glob(".github/scripts/*.sh"), *ROOT.glob("scripts/**/*"), *ROOT.glob("ops/**/*.py"),
             *ROOT.glob("ops/**/*.sh"), *ROOT.glob("tests/**/*.py")]
    return sorted(p for p in files if p.is_file() and p.name != Path(__file__).name)


def mirrored_builds() -> list[tuple[str, int, str]]:
    dockerfiles = re.compile("|".join(re.escape(m) + r"[\w./-]*Dockerfile[\w.-]*" for m in mirrors()))
    found = []
    for path in sources():
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(lines):
            if not BUILD.search(line):
                continue
            window = "\n".join(lines[number:number + WINDOW])
            if dockerfiles.search(window):
                found.append((str(path.relative_to(ROOT)), number + 1, window))
    return found


def test_the_mirror_list_is_read():
    assert "agents/base/" in mirrors() and "workspace/" in mirrors() and "agents/market_lab/" in mirrors()


def test_every_build_of_a_mirrored_dockerfile_passes_tank_as_a_build_context():
    builds = mirrored_builds()
    # Today: Base's browser and gateway (tests/test_agent1_public_render.py) and Workspace's
    # CLI stage (.github/workflows/cli.yml). Finding none would mean this check went blind.
    assert {name for name, _, _ in builds} >= {"tests/test_agent1_public_render.py", ".github/workflows/cli.yml"}
    missing = [f"{name}:{number}" for name, number, window in builds
               if not re.search(r"""--build-context["',\s]+(?:"|')?tank=""", window)]
    assert not missing, "builds a mirrored Dockerfile without --build-context tank=<Tank checkout>: " + ", ".join(missing)
