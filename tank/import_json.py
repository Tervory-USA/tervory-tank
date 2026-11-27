"""Incremental JSON token helpers for assistant source adapters."""

import ijson
from import_archive import ImportFormatError


def one(events, first):
    """Consume one JSON value, never a whole conversation mapping."""
    event, value = first
    if event not in {"start_map", "start_array"}:
        return value
    builder = ijson.ObjectBuilder()
    depth = 1
    builder.event(event, value)
    for event, value in events:
        builder.event(event, value)
        if event in {"start_array", "start_map"}:
            depth += 1
        elif event in {"end_array", "end_map"}:
            depth -= 1
        if not depth:
            return builder.value
    raise ImportFormatError("Incomplete JSON value")


def fields(events):
    for event, key in events:
        if event == "end_map":
            return
        if event != "map_key":
            raise ImportFormatError("Expected an object field")
        yield key, next(events)
    raise ImportFormatError("Incomplete conversation object")


def discard(events, first):
    event, _ = first
    if event not in {"start_array", "start_map"}:
        return
    depth = 1
    for event, _ in events:
        depth += int(event in {"start_array", "start_map"}) - int(
            event in {"end_array", "end_map"}
        )
        if not depth:
            return
