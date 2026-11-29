#!/usr/bin/env python3
"""The Tank source paths a product Dockerfile copies (founder, 28 Nov 2026: one Tank, no copies).

Tank files enter a product image only through the named build context "tank":

  COPY --from=tank agents/_chassis/chassis /app/chassis

  tank_paths.py <Dockerfile>

prints the Tank source paths of those lines: sorted, unique, joined by one space, then a newline
(an empty line if there are none). product-image.yml records that line on the image
(org.tervory.tank.paths) and release.py compares those paths between the Tank commit the image was
built against and the release commit.

A COPY --from=tank line has exactly one source and one destination. The source is relative to
Tank's root: no leading slash, no "..", no glob characters. No other flag is allowed on the line.
Anything else exits 1 with one line naming the Dockerfile line.
"""
from __future__ import annotations

import sys
from pathlib import Path

FLAG = "--from=tank"
GLOB = set("*?[]")


class BadLine(ValueError):
    pass


def logical_lines(text: str) -> list[tuple[int, str]]:
    """(first line number, text) of each instruction, with line continuations joined."""
    out: list[tuple[int, str]] = []
    start, parts = 0, []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if parts and line.lstrip().startswith("#"):
            continue  # a comment inside a continued instruction is dropped, as Docker does
        if not parts:
            start = number
        if line.endswith("\\"):
            parts.append(line[:-1])
            continue
        parts.append(line)
        out.append((start, " ".join(parts)))
        parts = []
    if parts:
        out.append((start, " ".join(parts)))
    return out


def tank_paths(text: str, name: str = "Dockerfile") -> list[str]:
    found: set[str] = set()
    for number, line in logical_lines(text):
        words = line.split()
        if not words or words[0].startswith("#") or words[0].upper() != "COPY":
            continue
        flags = [word for word in words[1:] if word.startswith("--")]
        if not any(flag.lower().startswith("--from=") and flag[7:] == "tank" for flag in flags):
            continue
        where = f"{name} line {number}"
        if flags != [FLAG] or words[1] != FLAG:
            raise BadLine(f"{where}: a COPY {FLAG} line takes no other flag")
        rest = words[2:]
        if rest and rest[0].startswith("["):
            raise BadLine(f"{where}: a COPY {FLAG} line is written as words, not a JSON list")
        if len(rest) != 2:
            raise BadLine(f"{where}: a COPY {FLAG} line has exactly one source and one destination")
        source = rest[0]
        if source.startswith("/"):
            raise BadLine(f"{where}: the Tank path {source} must be relative to Tank's root")
        if GLOB & set(source):
            raise BadLine(f"{where}: the Tank path {source} must not use glob characters")
        segments = source.split("/")
        if ".." in segments:
            raise BadLine(f"{where}: the Tank path {source} must not contain ..")
        clean = "/".join(part for part in segments if part not in ("", "."))
        if not clean:
            raise BadLine(f"{where}: name one Tank path, not Tank's whole root")
        found.add(clean)
    return sorted(found)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: tank_paths.py <Dockerfile>", file=sys.stderr)
        return 1
    path = Path(args[0])
    try:
        paths = tank_paths(path.read_text(), str(path))
    except (OSError, BadLine) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(" ".join(paths))
    return 0


if __name__ == "__main__":
    sys.exit(main())
