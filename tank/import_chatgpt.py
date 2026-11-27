"""Adapter for legacy and numbered ChatGPT conversation exports."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import PurePosixPath
from zipfile import ZipFile

import ijson
from import_archive import ImportFormatError
from import_json import discard, fields, one

SHARD = re.compile(r"conversations(?:-\d+)?\.json\Z")
SOURCE = "chatgpt"


def _node(key, node):
    if not isinstance(node, dict) or node.get("id", key) != key:
        raise ImportFormatError("Invalid message mapping node")
    message = node.get("message")
    if message is None:
        return {"key": key, "parent": node.get("parent"), "message": None}
    if not isinstance(message, dict):
        raise ImportFormatError("Invalid message")
    content = message.get("content") or {}
    parts = content.get("parts", [])
    strings = [p for p in parts if isinstance(p, str)]
    if isinstance(content.get("text"), str):
        strings.append(content["text"])
    metadata = message.get("metadata") or {}
    files = [
        p["asset_pointer"]
        for p in parts
        if isinstance(p, dict) and isinstance(p.get("asset_pointer"), str)
    ]
    files.extend(
        a["id"]
        for a in metadata.get("attachments") or []
        if isinstance(a, dict) and isinstance(a.get("id"), str)
    )
    return {
        "key": key,
        "parent": node.get("parent"),
        "children": node.get("children", []),
        "message": {
            "id": message.get("id", key),
            "role": (message.get("author") or {}).get("role"),
            "text": "\n".join(strings),
            "created": message.get("create_time"),
            "model": metadata.get("model_slug"),
            "files": files,
            "original": message,
        },
    }


def conversations(archive: ZipFile, filename: str) -> Iterator[tuple[str, dict]]:
    with archive.open(filename) as member:
        if PurePosixPath(filename).name == "conversation_asset_file_names.json":
            for key, label in ijson.kvitems(member, ""):
                if not isinstance(label, str):
                    raise ImportFormatError("Invalid attachment filename")
                yield "filename", {"key": key, "label": label}
            return
        events = iter(ijson.basic_parse(member, use_float=True))
        if next(events, None) != ("start_array", None):
            raise ImportFormatError("Expected a conversation array")
        for event, _ in events:
            if event == "end_array":
                if next(events, None) is not None:
                    raise ImportFormatError("Unexpected data after conversations")
                return
            if event != "start_map":
                raise ImportFormatError("Expected a conversation object")
            yield "begin", {}
            info = {}
            mapped = False
            for key, first in fields(events):
                if key == "mapping":
                    if first[0] != "start_map":
                        raise ImportFormatError("Expected a message mapping")
                    mapped = True
                    for node_id, token in fields(events):
                        node = _node(node_id, one(events, token))
                        yield "node", node
                        if node["message"]:
                            original = node["message"]["original"]
                            content = original.get("content") or {}
                            context = (original.get("metadata") or {}).get(
                                "user_context_message_data"
                            ) or {}
                            for fields_with_notes, source_key, kind in (
                                (content, "user_profile", "instruction"),
                                (content, "user_instructions", "instruction"),
                                (content, "model_set_context", "memory"),
                                (context, "about_user_message", "instruction"),
                                (context, "about_model_message", "instruction"),
                            ):
                                text = (
                                    fields_with_notes.get(source_key)
                                    if isinstance(fields_with_notes, dict)
                                    else None
                                )
                                if isinstance(text, str) and text:
                                    yield kind, {"text": text, "field": source_key}
                elif key in {
                    "id",
                    "conversation_id",
                    "title",
                    "create_time",
                    "update_time",
                    "current_node",
                    "gizmo_id",
                    "conversation_template_id",
                }:
                    info[key] = one(events, first)
                else:
                    discard(events, first)
            identifier = info.get("id") or info.get("conversation_id")
            if not mapped:
                raise ImportFormatError("Missing conversation mapping")
            if not isinstance(identifier, str) or not identifier:
                raise ImportFormatError("Missing conversation identifier")
            project = info.get("gizmo_id") or info.get("conversation_template_id")
            yield (
                "conversation",
                {
                    "id": identifier,
                    "title": info.get("title"),
                    "created": info.get("create_time"),
                    "updated": info.get("update_time"),
                    "current": info.get("current_node"),
                    "project": project
                    if isinstance(project, str) and project.startswith("g-p-")
                    else None,
                },
            )
        raise ImportFormatError("Incomplete conversation array")


def shards(archive: ZipFile) -> list[str]:
    return sorted(
        name for name in archive.namelist() if SHARD.fullmatch(PurePosixPath(name).name)
    )


def detect(archive: ZipFile) -> bool:
    names = shards(archive)
    if not names:
        return False
    with archive.open(names[0]) as member:
        for prefix, event, value in ijson.parse(member):
            if event == "map_key" and (
                prefix == "item"
                and value in {"current_node", "gizmo_id", "conversation_id"}
                or prefix.startswith("item.mapping.")
                and prefix.endswith(".message")
                and value == "author"
            ):
                return True
            if prefix == "item" and event == "end_map":
                break
    return False


def member_kind(name):
    basename = PurePosixPath(name).name
    if basename == "conversation_asset_file_names.json":
        return "metadata"
    if SHARD.fullmatch(basename):
        return "conversations"
    if re.match(r"file[-_]", basename) or any(
        part.startswith(("dalle-", "file-", "file_"))
        for part in PurePosixPath(name).parts
    ):
        return "file"
    return "unmapped"
