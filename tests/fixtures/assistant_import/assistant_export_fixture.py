"""Synthetic archive builder. Writes each conversation node directly to the ZIP."""
from __future__ import annotations

import json
from zipfile import ZIP_DEFLATED, ZipFile

FILE_ID = 'file-00000000000000000000000000000001'


def build(path, total=7, *, profile_metadata=False):
    if total < 7:
        raise ValueError('The branch fixture needs seven messages')
    with ZipFile(path, 'w', ZIP_DEFLATED, allowZip64=True) as archive:
        with archive.open('conversations-000.json', 'w', force_zip64=True) as member:
            member.write(b'[{"mapping":{"root":{"id":"root","parent":null,"message":null,"children":["0"]}')
            for i in range(total):
                parent = 'root' if not i else str(i - 1)
                if i == 3:
                    parent = '1'
                content = {'content_type': 'text', 'parts': [f'Turn {i}']}
                if i == 0:
                    content = {'content_type': 'user_editable_context', 'user_instructions': 'Write succinctly'}
                elif i == 1:
                    content = {'content_type': 'model_editable_context', 'model_set_context': 'Review this memory'}
                elif i == 2:
                    content['parts'] = []
                elif i == 3:
                    content = {'content_type': 'code', 'text': 'print("café ☕")'}
                elif i == 4:
                    content = {'content_type': 'multimodal_text', 'parts': [
                        '画像 🐳', {'content_type': 'image_asset_pointer', 'asset_pointer': 'sediment://' + FILE_ID}]}
                if i == 1:
                    children = ['2', '3']
                elif i == 2 or i == total - 1:
                    children = []
                else:
                    children = [str(i + 1)]
                data = {'id': str(i), 'parent': parent, 'children': children, 'message': {
                    'id': str(i), 'author': {'role': 'user' if i % 2 == 0 else 'assistant'}, 'content': content,
                    'create_time': 1700000000 + i, 'metadata': {'model_slug': 'archived-model-name'}}}
                if i == 0 and profile_metadata:
                    data['message']['metadata']['user_context_message_data'] = {
                        'about_user_message':'Review the saved profile', 'about_model_message':'Write succinctly'}
                member.write((',' + json.dumps(str(i)) + ':' + json.dumps(data, ensure_ascii=False)).encode())
            member.write(('},"title":"History","id":"conversation-one","current_node":"' + str(total - 1)
                          + '","gizmo_id":"g-p-project-one","create_time":1700000000}]').encode())
        archive.writestr(FILE_ID + '.dat', bytes.fromhex('89504e470d0a1a0a'))
        archive.writestr('conversation_asset_file_names.json',json.dumps({FILE_ID+'.dat':'画像.png'}))
        archive.writestr('user.json', '{}')
