#!/usr/bin/env python3
"""List what each GitHub workflow needs changed to run on Forgejo Actions (forge move, 15 Dec 2026).

  audit_workflows.py REPO_DIR [REPO_DIR ...]          markdown report on stdout

REPO_DIR is a checkout, or a bare/mirror clone (read at HEAD with git). Nothing is changed.
Findings per workflow file:
  runner    a runs-on label our runner doesn't offer (macOS, Windows, GPU, self-hosted names)
  action    a `uses:` action that is not one of the plain actions/* we mirror into the forge
  github    a GitHub-only feature: merge queue (merge_group), GitHub API calls (gh / api.github.com),
            ghcr.io, deployment environments, GitHub-hosted packages permission
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

OUR_LABELS = {"ubuntu-latest", "ubuntu-24.04", "ubuntu-22.04"}
MIRRORED_ACTIONS = {"actions/checkout", "actions/setup-python", "actions/setup-node",
                    "actions/upload-artifact", "actions/download-artifact", "actions/cache",
                    "actions/setup-java", "actions/setup-go"}
GITHUB_ONLY = [
    ("merge queue", re.compile(r"^\s*merge_group\s*:|github\.event\.merge_group", re.M)),
    ("GitHub API", re.compile(r"api\.github\.com|\bgh (api|pr|run|release|workflow)\b")),
    ("ghcr.io", re.compile(r"ghcr\.io")),
    ("environment", re.compile(r"^\s*environment\s*:", re.M)),
    ("packages permission", re.compile(r"packages\s*:\s*write")),
]


def workflows(repo: Path) -> dict[str, str]:
    wf = repo / ".github" / "workflows"
    if wf.is_dir():
        return {p.name: p.read_text(errors="replace") for p in sorted(wf.glob("*.y*ml"))}
    names = subprocess.run(["git", "-C", str(repo), "ls-tree", "--name-only", "HEAD", ".github/workflows/"],
                           capture_output=True, text=True).stdout.split()
    return {Path(n).name: subprocess.run(["git", "-C", str(repo), "show", f"HEAD:{n}"], capture_output=True,
                                         text=True, errors="replace").stdout
            for n in names if n.endswith((".yml", ".yaml"))}


def audit(text: str) -> list[str]:
    found = []
    for label in sorted(set(re.findall(r"runs-on:\s*\[?\s*['\"]?([\w.${}-]+)", text))):
        if label not in OUR_LABELS and not label.startswith("${{"):
            found.append(f"runner `{label}`")
    for action in sorted(set(re.findall(r"uses:\s*['\"]?([^@\s'\"]+)", text))):
        if action.startswith("./") or action in MIRRORED_ACTIONS:
            continue
        found.append(f"action `{action}`")
    for name, rx in GITHUB_ONLY:
        if rx.search(text):
            found.append(name)
    return found


def main(argv: list[str]) -> int:
    total = changed = 0
    print("| repo | workflow | needs |\n| --- | --- | --- |")
    for arg in argv:
        repo = Path(arg)
        label = repo.name.removesuffix(".git")
        for name, text in workflows(repo).items():
            total += 1
            needs = audit(text)
            if needs:
                changed += 1
                print(f"| {label} | {name} | {', '.join(needs)} |")
    print(f"\n{total} workflows, {changed} need a change, {total - changed} run as they are.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
