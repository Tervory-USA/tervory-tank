"""Disk-backed, source-independent staging for assistant history imports."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import ijson
from import_archive import ImportFormatError, checksum, open_archive

SCHEMA = """
CREATE TABLE conversation(slot INTEGER PRIMARY KEY, source_id TEXT UNIQUE, title TEXT,
    created, updated, current_node TEXT, project TEXT);
CREATE TABLE node(slot INTEGER, id TEXT, parent TEXT, message TEXT, PRIMARY KEY(slot,id));
CREATE INDEX node_parent ON node(slot,parent);
CREATE TABLE note(kind TEXT, id TEXT, text TEXT, PRIMARY KEY(kind,id));
CREATE TABLE project(id TEXT PRIMARY KEY, name TEXT, original TEXT);
CREATE TABLE filename(key TEXT PRIMARY KEY, label TEXT);
CREATE TABLE file(name TEXT PRIMARY KEY, size INTEGER, hash TEXT);
CREATE TABLE issue(name TEXT, reason TEXT);
CREATE TABLE member(name TEXT PRIMARY KEY, size INTEGER, hash TEXT);
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _save_events(db, events):
    slot = None
    for kind, data in events:
        if kind == "begin":
            slot = db.execute("INSERT INTO conversation DEFAULT VALUES").lastrowid
        elif kind == "node":
            db.execute(
                "INSERT INTO node VALUES(?,?,?,?)",
                (
                    slot,
                    data["key"],
                    data["parent"],
                    encode(data["message"]) if data["message"] is not None else None,
                ),
            )
        elif kind in {"instruction", "memory"}:
            digest = hashlib.sha256(data["text"].encode()).hexdigest()
            db.execute(
                "INSERT OR IGNORE INTO note VALUES(?,?,?)", (kind, digest, data["text"])
            )
        elif kind == "filename":
            db.execute("INSERT INTO filename VALUES(?,?)", (data["key"], data["label"]))
        elif kind == "project":
            db.execute(
                "INSERT INTO project VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,original=excluded.original",
                (data["id"], data["name"], encode(data.get("original"))),
            )
        elif kind == "conversation":
            if data["project"]:
                db.execute(
                    "INSERT OR IGNORE INTO project(id) VALUES(?)", (data["project"],)
                )
            db.execute(
                "UPDATE conversation SET source_id=?,title=?,created=?,updated=?,current_node=?,project=? WHERE slot=?",
                (
                    data["id"],
                    data["title"],
                    data["created"],
                    data["updated"],
                    data["current"],
                    data["project"],
                    slot,
                ),
            )
            slot = None
        else:
            raise ImportFormatError("Unsupported record type")
    if slot is not None:
        raise ImportFormatError("Incomplete conversation")


def stage(stream, output: Path, adapter):
    """Store each member atomically and retain a reason for every omitted member."""
    with open_archive(stream) as archive, closing(sqlite3.connect(output)) as db:
        if not any(
            adapter.member_kind(name) == "conversations" for name in archive.namelist()
        ):
            raise ImportFormatError("Missing conversation data for the selected source")
        db.executescript(SCHEMA)
        for info in archive.infolist():
            if info.is_dir():
                continue
            kind = adapter.member_kind(info.filename)
            try:
                with db:
                    with archive.open(info) as member:
                        digest = checksum(member)
                    db.execute(
                        "INSERT INTO member VALUES(?,?,?)",
                        (info.filename, info.file_size, digest),
                    )
                    if kind in {"metadata", "conversations"}:
                        _save_events(db, adapter.conversations(archive, info.filename))
                    elif kind == "file":
                        db.execute(
                            "INSERT INTO file VALUES(?,?,?)",
                            (info.filename, info.file_size, digest),
                        )
                    else:
                        db.execute(
                            "INSERT INTO issue VALUES(?,?)",
                            (info.filename, "No import mapping for this member"),
                        )
            except (
                ImportFormatError,
                ijson.JSONError,
                sqlite3.IntegrityError,
                UnicodeError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                OverflowError,
                RuntimeError,
            ) as error:
                # Parser exceptions may contain private input. Never put those messages in logs or previews.
                reason = (
                    str(error)
                    if isinstance(error, ImportFormatError)
                    else "Invalid or conflicting export records"
                )
                with db:
                    db.execute("INSERT INTO issue VALUES(?,?)", (info.filename, reason))
        return preview(db)


def preview(db):
    queries = {
        "conversations": "SELECT count(*) FROM conversation",
        "messages": "SELECT count(message) FROM node",
        "projects": "SELECT count(*) FROM project",
        "files": "SELECT count(*) FROM file",
        "instructions": "SELECT count(*) FROM note WHERE kind='instruction'",
        "memories": "SELECT count(*) FROM note WHERE kind='memory'",
    }
    counts = {kind: db.execute(query).fetchone()[0] for kind, query in queries.items()}
    dates = db.execute("""SELECT min(moment),max(moment) FROM (
        SELECT created moment FROM conversation UNION ALL SELECT updated FROM conversation
        UNION ALL SELECT json_extract(message,'$.created') FROM node WHERE message IS NOT NULL)""").fetchone()
    largest = db.execute(
        "SELECT name,size FROM member ORDER BY size DESC,name LIMIT 10"
    )
    issues = db.execute("SELECT name,reason FROM issue ORDER BY name")
    return {
        "counts": counts,
        "date_range": list(dates),
        "absent": [
            kind
            for kind in ("projects", "instructions", "memories")
            if not counts[kind]
        ],
        "largest": [{"name": name, "bytes": size} for name, size in largest],
        "unread": [{"name": name, "reason": reason} for name, reason in issues],
    }
