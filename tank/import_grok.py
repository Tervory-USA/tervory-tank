"""xAI account export conversations and sibling asset-service objects."""

from pathlib import PurePosixPath

import ijson
from import_archive import ImportFormatError
from import_json import discard, fields, one
from import_time import timestamp

SOURCE = "grok"


def member_kind(name):
    path = PurePosixPath(name)
    if path.name == "prod-grok-backend.json":
        return "conversations"
    if (
        len(path.parts) >= 3
        and path.parts[-3] == "prod-mc-asset-server"
        and path.name == "content"
    ):
        return "file"
    return "unmapped"


def detect(archive):
    return any(member_kind(name) == "conversations" for name in archive.namelist())


def thread(events, directory):
    yield "begin", {}
    info, last = {}, None
    for key, first in fields(events):
        if key == "conversation":
            info = one(events, first)
        elif key == "responses" and first[0] == "start_array":
            for token in events:
                if token[0] == "end_array":
                    break
                message = one(events, token)["response"]
                ident = message["_id"]
                moment = message.get("create_time")
                if isinstance(moment, dict):
                    date = moment["$date"]
                    moment = int(date.get("$numberLong", date.get("$numberInt"))) / 1000
                files = [
                    str(directory / "prod-mc-asset-server" / asset / "content")
                    for asset in message.get("file_attachments", [])
                    if isinstance(asset, str)
                ]
                yield (
                    "node",
                    {
                        "key": ident,
                        "parent": message.get("parent_response_id") or last,
                        "message": {
                            "id": ident,
                            "role": "user"
                            if message["sender"].lower() == "human"
                            else message["sender"].lower(),
                            "created": timestamp(moment),
                            "text": message.get("message") or "",
                            "files": files,
                            "original": message,
                            "model": message.get("model"),
                        },
                    },
                )
                last = ident
        else:
            discard(events, first)
    yield (
        "conversation",
        {
            "id": info["id"],
            "title": info.get("title"),
            "created": timestamp(info.get("create_time")),
            "updated": timestamp(info.get("modify_time")),
            "current": info.get("leaf_response_id") or last,
            "project": None,
        },
    )


def conversations(archive, name):
    with archive.open(name) as member:
        events = iter(ijson.basic_parse(member, use_float=True))
        if next(events, None) != ("start_map", None):
            raise ImportFormatError("Invalid Grok backend export")
        for key, first in fields(events):
            if key != "conversations":
                discard(events, first)
                continue
            if first[0] != "start_array":
                raise ImportFormatError("Invalid Grok conversations")
            for token in events:
                if token[0] == "end_array":
                    break
                if token[0] != "start_map":
                    raise ImportFormatError("Invalid Grok conversation")
                yield from thread(events, PurePosixPath(name).parent)
