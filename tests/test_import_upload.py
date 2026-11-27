import hashlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import asyncpg
import pgserver
import pytest
from import_archive import BLOCK_BYTES, ImportFormatError
from import_upload import Owner, Uploads
from tenant_db import TenantPool, tenant_scope


class OfflineObjects:
    def __init__(self):
        self.data = {}
        self.interrupt = True

    async def put(self, tenant, category, name, data):
        self.data[tenant, category, name] = data
        if self.interrupt:
            self.interrupt = False
            raise ConnectionError('interrupted after write')

    async def get(self, tenant, category, name):
        return self.data[tenant, category, name]

    async def delete(self, tenant, category, name):
        self.data.pop((tenant, category, name), None)


@pytest.fixture
def database_uri():
    # The local socket path must fit in sockaddr_un even in long CI worktrees.
    with TemporaryDirectory(prefix='import-pg-', dir='/tmp') as folder:
        server = pgserver.get_server(Path(folder) / 'db', cleanup_mode='delete')
        try:
            yield server.get_uri()
        finally:
            server.cleanup()


@pytest.mark.asyncio
async def test_r2_write_restart_and_removal_with_real_rls(database_uri):
    uri = database_uri
    ddl = (Path(__file__).resolve().parents[1] / 'tank/schema.sql').read_text()
    schema = ddl.split('-- BEGIN assistant_import\n', 1)[1].split('-- END assistant_import', 1)[0]
    admin = await asyncpg.connect(uri)
    try:
        await admin.execute('CREATE SCHEMA tank')
        await admin.execute('CREATE TABLE tank.command_threads(thread_id uuid PRIMARY KEY)')
        await admin.execute('ALTER TABLE tank.command_threads ENABLE ROW LEVEL SECURITY')
        await admin.execute(schema)
        await admin.execute(schema)
        await admin.execute('CREATE ROLE import_reader')
        await admin.execute('GRANT USAGE ON SCHEMA tank TO import_reader')
        await admin.execute('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA tank TO import_reader')
    finally:
        await admin.close()
    raw = await asyncpg.create_pool(uri, min_size=1, max_size=3, server_settings={'role': 'import_reader'})
    try:
        pool = TenantPool(raw)
        objects = OfflineObjects()
        owner = Owner(uuid4(), 'owner', 'issuer')
        same_tenant = Owner(owner.tenant, 'second-user', 'issuer')
        outsider = Owner(uuid4(), owner.user, owner.issuer)
        initial = Uploads(pool, objects, owner)
        first = bytes(BLOCK_BYTES)
        last = b'last'
        digest = hashlib.sha256(first + last).hexdigest()
        part_digest = hashlib.sha256(first).hexdigest()
        last_digest = hashlib.sha256(last).hexdigest()
        row = await initial.start('chatgpt', digest, len(first + last))
        job = row['id']
        with pytest.raises(ConnectionError, match='interrupted'):
            await initial.append(job, 0, first, part_digest)
        for other in [outsider, same_tenant]:
            with pytest.raises(LookupError):
                await Uploads(pool, objects, other).append(job, 0, first, part_digest)
            with pytest.raises(LookupError):
                await Uploads(pool, objects, other).delete_archive(job)
        with tenant_scope(outsider.tenant):
            assert await pool.fetchval('SELECT count(*) FROM tank.assistant_imports') == 0
            assert await pool.fetchval('SELECT count(*) FROM tank.assistant_import_parts') == 0
        resumed = Uploads(pool, objects, owner)
        assert await resumed.start('chatgpt', digest, len(first + last)) == row
        assert await resumed.append(job, 0, first, part_digest) == BLOCK_BYTES
        assert await resumed.append(job, 0, first, part_digest) == BLOCK_BYTES
        assert await resumed.append(job, BLOCK_BYTES, last, last_digest) == BLOCK_BYTES + len(last)
        assert len(objects.data) == 2
        target = io.BytesIO()
        await resumed.copy_archive(job, target)
        assert target.read() == first + last
        with pytest.raises(ImportFormatError, match='checksum'):
            await resumed.append(job, BLOCK_BYTES, last, part_digest)
        await resumed.delete_archive(job)
        assert not objects.data
        with tenant_scope(owner.tenant):
            assert await pool.fetchval('SELECT count(*) FROM tank.assistant_imports') == 0
            assert await pool.fetchval('SELECT count(*) FROM tank.assistant_import_parts') == 0
    finally:
        await raw.close()
