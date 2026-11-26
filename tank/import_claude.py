"""Anthropic privacy export. Keep message content blocks and source identifiers."""

from pathlib import PurePosixPath

import ijson
from import_archive import ImportFormatError
from import_json import discard, fields, one
from import_time import timestamp

SOURCE = "claude"


def member_kind(name):
    path = PurePosixPath(name)
    if path.parent.name == "projects" and path.suffix == ".json":
        return "metadata"
    return {
        "conversations.json": "conversations",
        "projects.json": "metadata",
        "memories.json": "metadata",
    }.get(PurePosixPath(name).name, "unmapped")


def detect(archive):
    for name in archive.namelist():
        if member_kind(name) == "conversations":
            with archive.open(name) as stream:
                for prefix, event, key in ijson.parse(stream):
                    if (
                        prefix == "item"
                        and event == "map_key"
                        and key == "chat_messages"
                    ):
                        return True
                    if prefix == "item" and event == "end_map":
                        break
    return False


def conversations(archive, name):
    with archive.open(name) as stream:
        if member_kind(name) == "metadata":
            single_project = PurePosixPath(name).parent.name == "projects"
            for record in ijson.items(
                stream, "" if single_project else "item", use_float=True
            ):
                if single_project or PurePosixPath(name).name == "projects.json":
                    yield (
                        "project",
                        {
                            "id": record["uuid"],
                            "name": record["name"],
                            "original": record,
                        },
                    )
                    if record.get("prompt_template"):
                        yield (
                            "instruction",
                            {
                                "text": record["prompt_template"],
                                "project": record["uuid"],
                            },
                        )
                else:
                    if record.get("conversations_memory"):
                        yield "memory", {"text": record["conversations_memory"]}
                    for project, text in (record.get("project_memories") or {}).items():
                        yield "memory", {"text": text, "project": project}
            return
        events = iter(ijson.basic_parse(stream, use_float=True))
        if next(events, None) != ("start_array", None):
            raise ImportFormatError("Invalid Claude conversation array")
        for event, _ in events:
            if event == "end_array":
                return
            if event != "start_map":
                raise ImportFormatError("Invalid Claude conversation")
            yield "begin", {}
            info, last = {}, None
            for key, first in fields(events):
                if key != "chat_messages":
                    if key in {
                        "uuid",
                        "name",
                        "created_at",
                        "updated_at",
                        "project_uuid",
                        "current_leaf_message_uuid",
                    }:
                        info[key] = one(events, first)
                    else:
                        discard(events, first)
                    continue
                if first[0] != "start_array":
                    raise ImportFormatError("Invalid Claude messages")
                for token in events:
                    if token[0] == "end_array":
                        break
                    msg = one(events, token)
                    ident = msg["uuid"]
                    parent = msg.get("parent_message_uuid", last)
                    if (
                        parent == "00000000-0000-4000-8000-000000000000"
                        or parent == "00000000-0000-0000-0000-000000000000"
                    ):
                        parent = None
                    text = msg.get("text") or "\n".join(
                        b["text"]
                        for b in msg.get("content", [])
                        if isinstance(b.get("text"), str)
                    )
                    yield (
                        "node",
                        {
                            "key": ident,
                            "parent": parent,
                            "message": {
                                "id": ident,
                                "text": text,
                                "role": "user"
                                if msg["sender"] == "human"
                                else msg["sender"],
                                "created": timestamp(msg.get("created_at")),
                                "model": msg.get("model"),
                                "files": [],
                                "original": msg,
                            },
                        },
                    )
                    last = ident
            yield (
                "conversation",
                {
                    "id": info["uuid"],
                    "title": info.get("name"),
                    "created": timestamp(info.get("created_at")),
                    "updated": timestamp(info.get("updated_at")),
                    "current": info.get("current_leaf_message_uuid") or last,
                    "project": info.get("project_uuid"),
                },
            )
