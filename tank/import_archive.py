"""Read untrusted assistant archives in place. Member names never become disk paths."""

from __future__ import annotations

import hashlib
import os
import stat
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import PurePosixPath, PureWindowsPath
from typing import BinaryIO

# Capacity above observed exports (4.25 GB ZIP, 2,651 entries). The expanded
# budget also covers highly compressible JSON. All sizes are checked before reads.
MAX_ARCHIVE_BYTES = 8 * 1024**3
MAX_EXPANDED_BYTES = 16 * 1024**3
MAX_ENTRIES = 8192
BLOCK_BYTES = 1024**2


class ImportFormatError(ValueError):
    pass


def _check_directory(stream: BinaryIO) -> None:
    size = stream.seek(0, os.SEEK_END)
    if size > MAX_ARCHIVE_BYTES:
        raise ImportFormatError("Archive exceeds the 8 GiB upload limit")
    # ZipFile reads the whole central directory in its constructor. Inspect the
    # ZIP64-aware end record first and bound both its byte length and entry count.
    end = zipfile._EndRecData(stream)
    if not end:
        raise ImportFormatError("Missing ZIP central directory")
    if end[zipfile._ECD_ENTRIES_TOTAL] > MAX_ENTRIES:
        raise ImportFormatError("Archive exceeds 8192 entries")
    if end[zipfile._ECD_SIZE] > 16 * 1024**2:
        raise ImportFormatError("ZIP directory exceeds 16 MiB")
    stream.seek(0)


def _check_members(archive: zipfile.ZipFile) -> None:
    members = archive.infolist()
    if len(members) > MAX_ENTRIES:
        raise ImportFormatError("Archive exceeds 8192 entries")
    if sum(item.file_size for item in members) > MAX_EXPANDED_BYTES:
        raise ImportFormatError("Expanded archive exceeds 16 GiB")
    seen = set()
    for item in members:
        name = item.orig_filename
        path = PurePosixPath(name)
        parts = name.removesuffix("/").split("/")
        if (
            any(part in {"", ".", ".."} for part in parts)
            or path.is_absolute()
            or PureWindowsPath(name).drive
            or "\\" in name
            or "\0" in name
        ):
            raise ImportFormatError("Archive contains an unsafe member path")
        if path in seen:
            raise ImportFormatError("Archive contains duplicate member names")
        seen.add(path)
        kind = stat.S_IFMT(item.external_attr >> 16)
        if kind not in {0, stat.S_IFREG, stat.S_IFDIR}:
            raise ImportFormatError("Archive contains a link or special file")
        if item.flag_bits & 1:
            raise ImportFormatError("Archive contains an encrypted member")


@contextmanager
def open_archive(stream: BinaryIO) -> Iterator[zipfile.ZipFile]:
    try:
        _check_directory(stream)
        with zipfile.ZipFile(stream) as archive:
            _check_members(archive)
            yield archive
    except (zipfile.BadZipFile, EOFError, NotImplementedError) as error:
        raise ImportFormatError("Damaged or unsupported ZIP archive") from error


def checksum(stream: BinaryIO) -> str:
    digest = hashlib.sha256()
    while block := stream.read(BLOCK_BYTES):
        digest.update(block)
    return digest.hexdigest()
