"""Adapter for legacy and numbered ChatGPT conversation exports."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import PurePosixPath
from zipfile import ZipFile

import ijson
from import_archive import ImportFormatError

SHARD = re.compile(r'conversations(?:-\d+)?\.json\Z')
SOURCE = 'chatgpt'


def _one(events, first):
    """Consume one JSON value, never a whole conversation mapping."""
    event, value = first
    if event not in {'start_map', 'start_array'}:
        return value
    builder = ijson.ObjectBuilder()
    depth = 1
    builder.event(event, value)
    for event, value in events:
        builder.event(event, value)
        if event in {'start_array', 'start_map'}:
            depth += 1
        elif event in {'end_array', 'end_map'}:
            depth -= 1
        if not depth:
            return builder.value
    raise ImportFormatError('Incomplete JSON value')


def _fields(events):
    for event, key in events:
        if event == 'end_map':
            return
        if event != 'map_key':
            raise ImportFormatError('Expected an object field')
        yield key, next(events)
    raise ImportFormatError('Incomplete conversation object')


def _discard(events, first):
    event, _ = first
    if event not in {'start_array', 'start_map'}:
        return
    depth = 1
    for event, _ in events:
        depth += int(event in {'start_array', 'start_map'}) - int(event in {'end_array', 'end_map'})
        if not depth:
            return


def _node(key, node):
    if not isinstance(node, dict) or node.get('id', key) != key:
        raise ImportFormatError('Invalid message mapping node')
    message = node.get('message')
    if message is None:
        return {'key': key, 'parent': node.get('parent'), 'message': None}
    if not isinstance(message, dict):
        raise ImportFormatError('Invalid message')
    content = message.get('content') or {}
    parts = content.get('parts', [])
    strings = [p for p in parts if isinstance(p, str)]
    if isinstance(content.get('text'), str):
        strings.append(content['text'])
    metadata = message.get('metadata') or {}
    files = [p['asset_pointer'] for p in parts if isinstance(p, dict) and isinstance(p.get('asset_pointer'), str)]
    files.extend(a['id'] for a in metadata.get('attachments') or [] if isinstance(a, dict) and isinstance(a.get('id'), str))
    return {'key': key, 'parent': node.get('parent'), 'children': node.get('children', []),
            'message': {'id': message.get('id', key), 'role': (message.get('author') or {}).get('role'),
                        'text': '\n'.join(strings), 'created': message.get('create_time'),
                        'model': metadata.get('model_slug'), 'files': files, 'original': message}}


def conversations(archive: ZipFile, filename: str) -> Iterator[tuple[str, dict]]:
    with archive.open(filename) as member:
        events = iter(ijson.basic_parse(member, use_float=True))
        if next(events, None) != ('start_array', None):
            raise ImportFormatError('Expected a conversation array')
        for event, _ in events:
            if event == 'end_array':
                if next(events, None) is not None:
                    raise ImportFormatError('Unexpected data after conversations')
                return
            if event != 'start_map':
                raise ImportFormatError('Expected a conversation object')
            yield 'begin', {}
            info = {}
            mapped = False
            for key, first in _fields(events):
                if key == 'mapping':
                    if first[0] != 'start_map':
                        raise ImportFormatError('Expected a message mapping')
                    mapped = True
                    for node_id, token in _fields(events):
                        node = _node(node_id, _one(events, token))
                        yield 'node', node
                        if node['message']:
                            content = node['message']['original'].get('content') or {}
                            for source_key, kind in [('user_profile', 'instruction'), ('user_instructions', 'instruction'),
                                                     ('model_set_context', 'memory')]:
                                if isinstance(content.get(source_key), str) and content[source_key]:
                                    yield kind, {'text': content[source_key], 'field': source_key}
                elif key in {'id', 'conversation_id', 'title', 'create_time', 'update_time', 'current_node', 'gizmo_id'}:
                    info[key] = _one(events, first)
                else:
                    _discard(events, first)
            identifier = info.get('id') or info.get('conversation_id')
            if not mapped:
                raise ImportFormatError('Missing conversation mapping')
            if not isinstance(identifier, str) or not identifier:
                raise ImportFormatError('Missing conversation identifier')
            project = info.get('gizmo_id')
            yield 'conversation', {'id': identifier, 'title': info.get('title'), 'created': info.get('create_time'),
                                   'updated': info.get('update_time'), 'current': info.get('current_node'),
                                   'project': project if isinstance(project, str) and project.startswith('g-p-') else None}
        raise ImportFormatError('Incomplete conversation array')


def shards(archive: ZipFile) -> list[str]:
    return sorted(name for name in archive.namelist() if SHARD.fullmatch(PurePosixPath(name).name))


def detect(archive: ZipFile) -> bool:
    names = shards(archive)
    if not names:
        return False
    with archive.open(names[0]) as member:
        for prefix, event, value in ijson.parse(member):
            if prefix == 'item' and event == 'map_key' and value == 'mapping':
                return True
            if prefix == 'item' and event == 'end_map':
                break
    return False


def member_kind(name):
    basename = PurePosixPath(name).name
    if SHARD.fullmatch(basename):
        return 'conversations'
    if re.match(r'file[-_]', basename) or any(part.startswith(('dalle-', 'file-', 'file_')) for part in PurePosixPath(name).parts):
        return 'file'
    return 'unmapped'
