"""Durable private upload parts. The database records intent before R2 writes."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from uuid import UUID

from import_archive import BLOCK_BYTES, MAX_ARCHIVE_BYTES, ImportFormatError
from tenant_db import tenant_scope


@dataclass(frozen=True)
class Owner:
    tenant: UUID
    user: str
    issuer: str


def part_name(job: UUID, position: int) -> str:
    return f"imports/{job}/archive/{position}"


class Uploads:
    def __init__(self, pool, storage, owner: Owner):
        self.pool = pool
        self.storage = storage
        self.owner = owner

    async def start(self, source: str, digest: str, size: int):
        if (
            not re.fullmatch("[0-9a-f]{64}", digest)
            or not 0 < size <= MAX_ARCHIVE_BYTES
        ):
            raise ImportFormatError(
                "Expected a SHA-256 digest and an archive of at most 8 GiB"
            )
        with tenant_scope(self.owner.tenant):
            async with self.pool.acquire() as conn:
                ready = await conn.fetchval("""SELECT count(*)=3 AND bool_and(relrowsecurity AND relforcerowsecurity)
                    FROM pg_class WHERE oid IN (to_regclass('tank.assistant_imports'),
                    to_regclass('tank.assistant_import_parts'),to_regclass('tank.assistant_import_items'))""")
                if not ready:
                    raise ImportFormatError(
                        "Tenant row-level security must be active before importing"
                    )
                row = await conn.fetchrow(
                    """
                    INSERT INTO tank.assistant_imports (tenant_id,user_id,issuer,source,sha256,bytes)
                    VALUES ($1,$2,$3,$4,$5,$6)
                    ON CONFLICT (tenant_id,user_id,issuer,sha256)
                    DO UPDATE SET source=CASE WHEN tank.assistant_imports.state='failed' AND tank.assistant_imports.selection IS NULL
                        THEN excluded.source ELSE tank.assistant_imports.source END,
                        state=CASE WHEN tank.assistant_imports.state='failed' AND tank.assistant_imports.selection IS NULL
                        THEN 'uploaded' ELSE tank.assistant_imports.state END RETURNING id,received,bytes,state
                """,
                    self.owner.tenant,
                    self.owner.user,
                    self.owner.issuer,
                    source,
                    digest,
                    size,
                )
                if row["bytes"] != size:
                    raise ImportFormatError(
                        "Archive size conflicts with the earlier upload"
                    )
                return dict(row)

    async def _job(self, conn, job):
        row = await conn.fetchrow(
            """SELECT * FROM tank.assistant_imports
            WHERE tenant_id=$1 AND user_id=$2 AND issuer=$3 AND id=$4 FOR UPDATE""",
            self.owner.tenant,
            self.owner.user,
            self.owner.issuer,
            job,
        )
        if row is None:
            raise LookupError("Import not found")
        return row

    async def append(self, job: UUID, position: int, data: bytes, digest: str) -> int:
        if (
            position < 0
            or position % BLOCK_BYTES
            or not data
            or len(data) > BLOCK_BYTES
        ):
            raise ImportFormatError("Invalid upload part")
        if hashlib.sha256(data).hexdigest() != digest:
            raise ImportFormatError("Upload part checksum mismatch")
        owner = self.owner
        with tenant_scope(owner.tenant):
            async with self.pool.acquire() as conn, conn.transaction():
                row = await self._job(conn, job)
                if row["state"] == "deleting" or position > row["received"]:
                    raise ImportFormatError("Upload offset or state conflict")
                if len(data) != min(BLOCK_BYTES, row["bytes"] - position):
                    raise ImportFormatError("Upload part size mismatch")
                reserved = await conn.fetchval(
                    """INSERT INTO tank.assistant_import_parts
                    (tenant_id,import_id,position,sha256) VALUES ($1,$2,$3,$4)
                    ON CONFLICT (tenant_id,import_id,position) DO UPDATE SET position=excluded.position
                    RETURNING sha256""",
                    owner.tenant,
                    job,
                    position,
                    digest,
                )
                if reserved != digest:
                    raise ImportFormatError(
                        "Upload part conflicts with the reserved checksum"
                    )
                if position < row["received"]:
                    return row["received"]
            # An interrupted write leaves a named part that retry can safely overwrite
            # and delete can find even if R2 received it before the process died.
            async with self.pool.acquire() as conn, conn.transaction():
                row = await self._job(conn, job)
                if row["state"] == "deleting":
                    raise ImportFormatError("Import deletion in progress")
                if position < row["received"]:
                    return row["received"]
                await self.storage.put(
                    str(owner.tenant), "uploads", part_name(job, position), data
                )
                end = position + len(data)
                await conn.execute(
                    """UPDATE tank.assistant_imports SET received=$3,
                    state=CASE WHEN bytes=$3 THEN 'uploaded' ELSE 'uploading' END
                    WHERE tenant_id=$1 AND id=$2""",
                    owner.tenant,
                    job,
                    end,
                )
                return end

    async def copy_archive(self, job: UUID, target):
        with tenant_scope(self.owner.tenant):
            async with self.pool.acquire() as conn, conn.transaction():
                row = await self._job(conn, job)
                if row["received"] != row["bytes"] or row["state"] == "deleting":
                    raise ImportFormatError(
                        "Archive upload is incomplete or being deleted"
                    )
                expected = row["sha256"]
                size = row["bytes"]
        digest = hashlib.sha256()
        for position in range(0, size, BLOCK_BYTES):
            data = await self.storage.get(
                str(self.owner.tenant), "uploads", part_name(job, position)
            )
            if len(data) != min(BLOCK_BYTES, size - position):
                raise ImportFormatError("Stored archive part size mismatch")
            digest.update(data)
            target.write(data)
        if digest.hexdigest() != expected:
            raise ImportFormatError("Stored archive checksum mismatch")
        target.seek(0)

    async def delete_archive(self, job: UUID):
        with tenant_scope(self.owner.tenant):
            async with self.pool.acquire() as conn, conn.transaction():
                await self._job(conn, job)
                await conn.execute(
                    "UPDATE tank.assistant_imports SET state='deleting' WHERE tenant_id=$1 AND id=$2",
                    self.owner.tenant,
                    job,
                )
                parts = await conn.fetch(
                    "SELECT position FROM tank.assistant_import_parts WHERE tenant_id=$1 AND import_id=$2",
                    self.owner.tenant,
                    job,
                )
            for part in parts:
                await self.storage.delete(
                    str(self.owner.tenant), "uploads", part_name(job, part["position"])
                )
            await self.pool.execute(
                "DELETE FROM tank.assistant_imports WHERE tenant_id=$1 AND id=$2 AND user_id=$3 AND issuer=$4",
                self.owner.tenant,
                job,
                self.owner.user,
                self.owner.issuer,
            )
