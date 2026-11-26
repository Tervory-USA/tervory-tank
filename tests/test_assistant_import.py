import importlib.util
import io
import json
import sqlite3
import stat
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import import_chatgpt
import pytest
from import_archive import ImportFormatError, open_archive
from import_engine import stage

spec = importlib.util.spec_from_file_location('assistant_fixture', Path(__file__).parent / 'fixtures/assistant_import/assistant_export_fixture.py')
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


def test_preview_preserves_both_branches_and_review_items(tmp_path):
    path = tmp_path / 'history.zip'
    staged = tmp_path / 'preview.db'
    fixture.build(path)
    with path.open('rb') as source:
        result = stage(source, staged, import_chatgpt)
    assert result['counts'] == {'conversations': 1, 'messages': 7, 'projects': 1,
                                'files': 1, 'memories': 1, 'instructions': 1}
    assert result['date_range'] == [1700000000, 1700000006]
    assert result['absent'] == []
    assert result['largest'][0]['name'] == 'conversations-000.json'
    assert result['unread'] == [{'name': 'user.json', 'reason': 'No import mapping for this member'}]
    with sqlite3.connect(staged) as db:
        assert db.execute('SELECT key,label FROM filename').fetchone() == (fixture.FILE_ID+'.dat','画像.png')
        assert db.execute('SELECT current_node FROM conversation').fetchone() == ('6',)
        assert db.execute('SELECT id FROM node WHERE parent=? ORDER BY id', ('1',)).fetchall() == [('2',), ('3',)]
        assert db.execute("SELECT message FROM node WHERE id='root'").fetchone() == (None,)
        messages = {key: json.loads(value) for key, value in db.execute('SELECT id,message FROM node WHERE message IS NOT NULL')}
        assert messages['2']['text'] == ''
        assert messages['3']['text'] == 'print("café ☕")'
        assert messages['4']['text'] == '画像 🐳'
        assert messages['4']['files'] == ['sediment://' + fixture.FILE_ID]


@pytest.mark.parametrize('member,mode', [('../outside', stat.S_IFREG), ('link', stat.S_IFLNK)])
def test_archive_refuses_unsafe_entries_without_extraction(member, mode):
    stream = io.BytesIO()
    with ZipFile(stream, 'w') as zipped:
        entry = ZipInfo(member)
        entry.external_attr = (mode | 0o600) << 16
        zipped.writestr(entry, '')
    with pytest.raises(ImportFormatError), open_archive(stream):
        pytest.fail('Unsafe entry accepted')


def test_damaged_and_wrong_archive(tmp_path):
    with pytest.raises(ImportFormatError), open_archive(io.BytesIO(b'plain text')):
        pytest.fail('Non-archive accepted')
    path = tmp_path / 'archive'
    fixture.build(path)
    truncated = path.read_bytes()[:-30]
    with pytest.raises(ImportFormatError), open_archive(io.BytesIO(truncated)):
        pytest.fail('Truncated archive accepted')
    stream = io.BytesIO()
    with ZipFile(stream, 'w') as zipped:
        zipped.writestr('ordinary.txt', '')
    with open_archive(stream) as archive:
        assert not import_chatgpt.detect(archive)


@pytest.mark.parametrize('source', ['claude','gemini','copilot','grok','gemini-prompted'])
def test_official_export_layouts_detect_and_preview(source,tmp_path):
    import import_jobs
    providers_spec = importlib.util.spec_from_file_location('provider_fixtures', Path(fixture.__file__).with_name('providers.py'))
    providers = importlib.util.module_from_spec(providers_spec)
    providers_spec.loader.exec_module(providers)
    path = tmp_path / 'archive'
    providers.build(path,source)
    report, archive_path = import_jobs.scan(path,tmp_path/'preview.sqlite','auto')
    with archive_path.open('rb') as archived, open_archive(archived) as source_zip:
        assert source_zip.namelist()
    assert report['source']==source.split('-')[0] and report['counts']['conversations']==1 and report['counts']['messages']==2
    if source == 'claude':
        assert report['counts']['memories']==1 and report['counts']['projects']==1 and report['counts']['instructions']==1
    else:
        assert report['absent']==['projects','instructions','memories']

    if source == 'gemini-prompted':
        assert report['counts']['files']==1
        with sqlite3.connect(tmp_path/'preview.sqlite') as db:
            messages=[json.loads(row[0]) for row in db.execute("SELECT message FROM node ORDER BY rowid")]
        assert [m['text'] for m in messages]==['a question','A reply & a citation']
        assert messages[0]['files']==['Takeout/My Activity/Gemini Apps/photo.png']


def test_chatgpt_archived_profile_metadata_is_reviewable_and_deduplicated(tmp_path):
    path = tmp_path/'profile.zip'
    fixture.build(path,profile_metadata=True)
    with path.open('rb') as member:
        summary = stage(member,tmp_path/'staged',import_chatgpt)
    assert summary['counts']['instructions']==2
    with sqlite3.connect(tmp_path/'staged') as db:
        texts={row[0] for row in db.execute("SELECT text FROM note WHERE kind='instruction'")}
    assert texts=={'Review the saved profile','Write succinctly'}
