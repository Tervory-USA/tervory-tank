"""Reconstruct chronological threads from disk-sorted Takeout and privacy-dashboard activity."""

import csv
import hashlib
import io
import json
import sqlite3
from contextlib import closing
from itertools import groupby
from pathlib import PurePosixPath

import ijson
from import_archive import ImportFormatError
from import_time import timestamp


def threads(rows):
    with closing(sqlite3.connect("")) as db:
        db.execute("CREATE TABLE activity(scope,title,created,role,text,original)")
        db.executemany("INSERT INTO activity VALUES(?,?,?,?,?,?)", rows)
        ordered = db.execute(
            "SELECT scope,title,created,role,text,original,rowid FROM activity ORDER BY scope,created,rowid"
        )
        for scope, group in groupby(ordered, key=lambda row: row[0]):
            yield "begin", {}
            parent, first = None, None
            for _, title, created, role, text, original, number in group:
                if parent is None:
                    first = created
                ident = str(number)
                yield (
                    "node",
                    {
                        "key": ident,
                        "parent": parent,
                        "message": {
                            "id": ident,
                            "role": role,
                            "text": text,
                            "created": created,
                            "model": None,
                            "files": [],
                            "original": json.loads(original),
                        },
                    },
                )
                parent = ident
            yield (
                "conversation",
                {
                    "id": scope,
                    "title": title,
                    "created": first,
                    "updated": created,
                    "current": parent,
                    "project": None,
                },
            )


class Gemini:
    SOURCE = "gemini"

    @staticmethod
    def member_kind(name):
        return (
            "conversations"
            if name.endswith("My Activity/Gemini Apps/MyActivity.json")
            else "unmapped"
        )

    @classmethod
    def detect(cls, archive):
        return any(
            cls.member_kind(name) == "conversations" for name in archive.namelist()
        )

    @staticmethod
    def conversations(archive, name):
        def rows(stream):
            for index, entry in enumerate(ijson.items(stream, "item", use_float=True)):
                group = entry.get("titleUrl") or f"activity/{index}"
                created = timestamp(entry.get("time"))
                parts = [
                    (p.get("name"), p.get("value")) for p in entry.get("details", [])
                ]
                for pair in entry.get("userInteractions", []):
                    data = pair.get("userInteraction") or {}
                    parts.extend(
                        [
                            ("Request", data.get("request")),
                            ("Response", data.get("response")),
                        ]
                    )
                mapped = [
                    (kind, text)
                    for kind, text in parts
                    if kind in {"Request", "Response"} and isinstance(text, str)
                ]
                if not mapped:
                    raise ImportFormatError("Unrecognized Gemini activity record")
                for kind, text in mapped:
                    yield (
                        group,
                        entry.get("title"),
                        created,
                        "user" if kind == "Request" else "assistant",
                        text,
                        json.dumps(entry),
                    )

        with archive.open(name) as stream:
            yield from threads(rows(stream))


class Copilot:
    SOURCE = "copilot"
    FILES = (
        "copilot-activity-history.csv",
        "copilot-chat-activity.csv",
        "copilot-in-microsoft-365-apps-activity.csv",
        "windows-apps-copilot-activity-history.csv",
    )

    @classmethod
    def member_kind(cls, name):
        return (
            "conversations"
            if PurePosixPath(name).name.lower() in cls.FILES
            else "unmapped"
        )

    @classmethod
    def detect(cls, archive):
        return any(
            cls.member_kind(name) == "conversations" for name in archive.namelist()
        )

    @staticmethod
    def conversations(archive, name):
        def rows(stream):
            reader = csv.DictReader(stream)
            headers = set(reader.fieldnames or [])
            if {"Conversation", "Time", "Author", "Message"} <= headers:
                title, date, author, message = (
                    "Conversation",
                    "Time",
                    "Author",
                    "Message",
                )
            elif {"ChatName", "CreatedAt", "Author", "MessageContent"} <= headers:
                title, date, author, message = (
                    "ChatName",
                    "CreatedAt",
                    "Author",
                    "MessageContent",
                )
            elif {"Timestamp", "ClientApp", "Prompt"} <= headers:
                title, date, author, message = "ClientApp", "Timestamp", None, "Prompt"
            else:
                raise ImportFormatError("Unrecognized Copilot CSV columns")
            for index, row in enumerate(reader):
                group = (
                    name + "/" + (row[title] if author and row[title] else str(index))
                )
                role = (
                    "user"
                    if author is None or row[author].lower() == "user"
                    else "assistant"
                )
                yield (
                    hashlib.sha256(group.encode()).hexdigest(),
                    row[title],
                    timestamp(row[date]),
                    role,
                    row[message],
                    json.dumps(row),
                )

        with (
            archive.open(name) as data,
            io.TextIOWrapper(data, encoding="utf-8-sig", newline="") as stream,
        ):
            yield from threads(rows(stream))
