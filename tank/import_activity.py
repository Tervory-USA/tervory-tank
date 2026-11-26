"""Reconstruct chronological threads from disk-sorted Takeout and privacy-dashboard activity."""

import csv
import hashlib
import io
import json
import sqlite3
from contextlib import closing
from html.parser import HTMLParser
from itertools import groupby
from pathlib import PurePosixPath

import ijson
from import_archive import ImportFormatError
from import_time import timestamp


class ActivityText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"style", "script"}:
            self.hidden += 1
        if tag in {"p", "div", "br", "pre", "li"} and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"style", "script"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def threads(rows):
    with closing(sqlite3.connect("")) as db:
        db.execute(
            "CREATE TABLE activity(scope,title,created,role,text,original,files)"
        )
        db.executemany("INSERT INTO activity VALUES(?,?,?,?,?,?,?)", rows)
        ordered = db.execute(
            "SELECT scope,title,created,role,text,original,files,rowid FROM activity ORDER BY scope,created,rowid"
        )
        for scope, group in groupby(ordered, key=lambda row: row[0]):
            yield "begin", {}
            parent, first = None, None
            for _, title, created, role, text, original, files, number in group:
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
                            "files": json.loads(files),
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
        if name.endswith("My Activity/Gemini Apps/MyActivity.json"):
            return "conversations"
        if "/Gemini Apps/" in name and PurePosixPath(name).name not in {
            "MyActivity.html",
            "MyActivity.json",
        }:
            return "file"
        return "unmapped"

    @classmethod
    def detect(cls, archive):
        return any(
            cls.member_kind(name) == "conversations" for name in archive.namelist()
        )

    @staticmethod
    def conversations(archive, name):
        def rows(stream):
            for index, entry in enumerate(ijson.items(stream, "item", use_float=True)):
                details = entry.get("details") or []
                group = entry.get("titleUrl") or next(
                    (detail["url"] for detail in details if detail.get("url")),
                    f"activity/{index}",
                )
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
                    title = entry.get("title") or ""
                    if title.startswith("Prompted "):
                        mapped.append(("Request", title.removeprefix("Prompted ")))
                    for item in entry.get("safeHtmlItem") or []:
                        if isinstance(item.get("html"), str):
                            parser = ActivityText()
                            parser.feed(item["html"])
                            parser.close()
                            mapped.append(("Response", "".join(parser.parts).strip()))
                    if not mapped:
                        # Retain activity that contains no chat turn as source metadata.
                        mapped.append(("Activity", title))
                media = [entry.get("imageFile"), *(entry.get("attachedFiles") or [])]
                files = [
                    str(PurePosixPath(name).parent / item)
                    for item in media
                    if isinstance(item, str)
                ]
                for kind, text in mapped:
                    yield (
                        group,
                        entry.get("title"),
                        created,
                        {
                            "Request": "user",
                            "Response": "assistant",
                            "Activity": "system",
                        }[kind],
                        text,
                        json.dumps(entry),
                        json.dumps(files if kind == "Request" else []),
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

    # The privacy dashboard also supplies these activity files as standalone CSV.
    LAYOUTS = (
        ("copilot-activity-history.csv", "Conversation", "Time", "Author", "Message"),
        (
            "copilot-chat-activity.csv",
            "ChatName",
            "CreatedAt",
            "Author",
            "MessageContent",
        ),
        (
            "windows-apps-copilot-activity-history.csv",
            "ClientApp",
            "Timestamp",
            None,
            "Prompt",
        ),
    )

    @classmethod
    def layout(cls, headers):
        return next(
            (
                layout
                for layout in cls.LAYOUTS
                if all(field in headers for field in layout[1:] if field)
            ),
            None,
        )

    @classmethod
    def standalone_member(cls, header):
        try:
            fields = next(csv.reader([header.decode("utf-8-sig").rstrip()]))
        except (UnicodeError, csv.Error, StopIteration):
            return None
        layout = cls.layout(set(fields))
        return layout[0] if layout else None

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

    @classmethod
    def conversations(cls, archive, name):
        def rows(stream):
            reader = csv.DictReader(stream)
            layout = cls.layout(set(reader.fieldnames or ()))
            if layout is None:
                raise ImportFormatError("Unrecognized Copilot CSV columns")
            _, title, date, author, message = layout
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
                    "[]",
                )

        with (
            archive.open(name) as data,
            io.TextIOWrapper(data, encoding="utf-8-sig", newline="") as stream,
        ):
            yield from threads(rows(stream))
