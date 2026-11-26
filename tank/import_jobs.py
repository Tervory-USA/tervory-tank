"""Publish a confirmed import in restartable batches; schema and content stay in the tenant's region."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import gettempdir
from uuid import UUID, uuid5

import asyncpg
import embedding_cache
from import_archive import BLOCK_BYTES, ImportFormatError, open_archive
from import_engine import encode, stage
from import_sources import adapter_for
from import_upload import Owner, Uploads
from semantic_encoder import DIMENSIONS, EMBED_MODEL_ID
from storage import StorageError
from tenant_db import tenant_scope

KINDS = ("conversations", "files", "projects", "instructions", "memories")
ITEM_SQL = """INSERT INTO tank.assistant_import_items
(tenant_id,import_id,kind,scope,source_id,thread_id,position,text_value,data)
VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb)
ON CONFLICT (tenant_id,import_id,kind,scope,source_id) DO NOTHING"""
BATCH = 512


def unpack(value):
    return json.loads(value) if isinstance(value, str) else value


def identity(job):
    return Owner(job["tenant_id"], job["user_id"], job["issuer"])


def selected(selection, kind, item):
    ids = selection.get(kind)
    return kind in selection and (ids is None or item in ids)


def scan(path, dbpath, source):
    if source in {"auto", "copilot"} and not zipfile.is_zipfile(path):
        # The Microsoft privacy dashboard also delivers the CSV directly.
        with path.open("rb") as raw:
            header = raw.readline(4096)
        try:
            columns = set(next(csv.reader([header.decode("utf-8-sig").rstrip()])))
        except (UnicodeError, csv.Error, StopIteration):
            columns = set()
        layouts = [
            (
                {"Conversation", "Time", "Author", "Message"},
                "copilot-activity-history.csv",
            ),
            (
                {"CreatedAt", "MessageContent", "Author", "ChatName"},
                "copilot-chat-activity.csv",
            ),
            (
                {"Timestamp", "ClientApp", "Prompt"},
                "windows-apps-copilot-activity-history.csv",
            ),
        ]
        member = next((name for fields, name in layouts if fields <= columns), None)
        if member is None:
            raise ImportFormatError("Unrecognized export file")
        wrapped = dbpath.with_suffix(".zip")
        with zipfile.ZipFile(
            wrapped, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as archive:
            archive.write(path, member)
        path = wrapped
    with path.open("rb") as stream:
        with open_archive(stream) as archive:
            adapter = adapter_for(archive, source)
        summary = stage(stream, dbpath, adapter)
    prepare_branches(dbpath)
    summary["source"] = adapter.SOURCE
    return summary


def active_positions(db):
    # Only a finite rooted tree can be assigned path depths. Reject broken links
    # before walking backwards from the selected leaf.
    db.executescript("""
        CREATE TEMP TABLE depth AS WITH RECURSIVE tree(slot,id,level) AS (
            SELECT slot,id,0 FROM node WHERE parent IS NULL
            UNION ALL SELECT n.slot,n.id,t.level+1 FROM tree t JOIN node n ON n.slot=t.slot AND n.parent=t.id
        ) SELECT * FROM tree;
        CREATE UNIQUE INDEX depth_node ON depth(slot,id);
    """)
    if (
        db.execute("SELECT count(*) FROM depth").fetchone()
        != db.execute("SELECT count(*) FROM node").fetchone()
    ):
        raise ImportFormatError(
            "A message tree contains an unreachable parent or cycle"
        )
    if db.execute("""SELECT 1 FROM conversation c WHERE current_node IS NOT NULL AND NOT EXISTS
                  (SELECT 1 FROM node WHERE slot=c.slot AND id=c.current_node) LIMIT 1""").fetchone():
        raise ImportFormatError("The selected branch is missing from a conversation")
    db.executescript("""
        CREATE TEMP TABLE active AS WITH RECURSIVE chain(slot,id,parent) AS (
            SELECT n.slot,n.id,n.parent FROM conversation c JOIN node n ON n.slot=c.slot AND n.id=c.current_node
            UNION ALL SELECT n.slot,n.id,n.parent FROM chain c JOIN node n ON n.slot=c.slot AND n.id=c.parent
        ) SELECT c.slot,c.id,d.level FROM chain c JOIN depth d USING(slot,id);
        CREATE UNIQUE INDEX active_node ON active(slot,id);
    """)


async def publish(pool, storage, job, dbpath, archive_path):
    owner, jid = identity(job), job["id"]
    choice = unpack(job["selection"])
    with closing(sqlite3.connect(dbpath)) as db:
        db.row_factory = sqlite3.Row
        # Reuse one ZIP directory for all member reads, including ZIP64 exports.
        path = (
            dbpath.with_suffix(".zip")
            if dbpath.with_suffix(".zip").exists()
            else archive_path
        )
        with path.open("rb") as source, open_archive(source) as archive:
            for entry in db.execute(
                "SELECT file.*,filename.label FROM file LEFT JOIN filename ON file.name=filename.key"
            ):
                if selected(choice, "files", entry["name"]):
                    await publish_file(pool, storage, job, entry, archive)
        for kind, identifier, text, data in metadata_items(db):
            if selected(choice, kind, identifier):
                if kind in {"instructions", "memories"}:
                    data["memory_id"] = "a:" + str(uuid5(jid, kind + "/" + identifier))
                await pool.execute(
                    ITEM_SQL,
                    owner.tenant,
                    jid,
                    kind,
                    "",
                    identifier,
                    None,
                    None,
                    text,
                    encode(data),
                )
        for conv in db.execute("SELECT * FROM conversation ORDER BY slot"):
            if not selected(choice, "conversations", conv["source_id"]):
                continue
            await publish_thread(pool, job, db, conv)


def prepare_branches(dbpath):
    with closing(sqlite3.connect(dbpath)) as db:
        active_positions(db)
        db.execute("CREATE TABLE branch AS SELECT * FROM active")
        db.execute("CREATE UNIQUE INDEX branch_node ON branch(slot,id)")
        db.commit()


async def save_choices(pool, job, dbpath):
    """Persist selectable IDs for the preview without exposing staged messages."""
    query = """
        SELECT 'conversations',source_id,coalesce(title,source_id) FROM conversation
        UNION ALL SELECT 'files',file.name,coalesce(filename.label,file.name) FROM file
            LEFT JOIN filename ON filename.key=file.name
        UNION ALL SELECT 'projects',id,coalesce(name,id) FROM project
        UNION ALL SELECT CASE WHEN kind='instruction' THEN 'instructions' ELSE 'memories' END,id,
            substr(text,1,240) FROM note
    """
    with closing(sqlite3.connect(dbpath)) as db:
        choices = db.execute(query)
        async with pool.acquire() as conn, conn.transaction():
            while rows := choices.fetchmany(BATCH):
                await conn.executemany(
                    ITEM_SQL,
                    [
                        (
                            job["tenant_id"],
                            job["id"],
                            "choice",
                            kind,
                            key,
                            None,
                            None,
                            label,
                            "{}",
                        )
                        for kind, key, label in rows
                    ],
                )


def metadata_items(db):
    for row in db.execute("SELECT * FROM project"):
        yield "projects", row["id"], row["name"] or row["id"], dict(row)
    for row in db.execute("SELECT * FROM note"):
        yield (
            ("instructions" if row["kind"] == "instruction" else "memories"),
            row["id"],
            row["text"],
            {"review": "pending"},
        )


def file_part(job_id, file_id, offset):
    return f"imports/{job_id}/files/{file_id}/{offset}"


async def publish_file(pool, storage, job, entry, archive):
    tenant, jid = job["tenant_id"], job["id"]
    fid = str(uuid5(jid, "file/" + entry["name"]))
    data = {
        "name": entry["label"] or entry["name"],
        "id": fid,
        "bytes": entry["size"],
        "sha256": entry["hash"],
    }
    # Commit the manifest before the first external write. A stopped worker can
    # rewrite the same keys, and a deletion can enumerate every possible part.
    await pool.execute(
        ITEM_SQL,
        tenant,
        jid,
        "files",
        "",
        entry["name"],
        None,
        None,
        data["name"],
        encode(data),
    )
    digest = hashlib.sha256()
    with archive.open(entry["name"]) as member:
        for offset in range(0, entry["size"], BLOCK_BYTES):
            chunk = member.read(BLOCK_BYTES)
            digest.update(chunk)
            await storage.put(
                str(tenant), "uploads", file_part(jid, fid, offset), chunk
            )
    if digest.hexdigest() != entry["hash"]:
        raise ImportFormatError("File checksum mismatch")


async def publish_thread(pool, job, db, conv):
    tenant, jid, cid = job["tenant_id"], job["id"], conv["source_id"]
    thread = uuid5(jid, "thread/" + cid)
    # Checkpoint belongs to this thread. Loading resumes at the first unfinished row.
    cursor = (
        await pool.fetchval(
            """SELECT max((data->>'row')::bigint) FROM tank.assistant_import_items
        WHERE tenant_id=$1 AND import_id=$2 AND kind='node' AND scope=$3""",
            tenant,
            jid,
            cid,
        )
        or 0
    )
    nodes = db.execute(
        """SELECT n.rowid AS number,n.*,b.level FROM node n LEFT JOIN branch b
        ON b.slot=n.slot AND b.id=n.id WHERE n.slot=? AND n.rowid>? ORDER BY n.rowid""",
        (conv["slot"], cursor),
    )
    while rows := nodes.fetchmany(BATCH):
        batch = []
        for node in rows:
            message = unpack(node["message"]) or {}
            data = {"row": node["number"], "parent": node["parent"], "message": message}
            batch.append(
                (
                    tenant,
                    jid,
                    "node",
                    cid,
                    node["id"],
                    thread,
                    node["level"],
                    message.get("text", ""),
                    encode(data),
                )
            )
        async with pool.acquire() as conn, conn.transaction():
            await conn.executemany(ITEM_SQL, batch)
            cached = await asyncio.to_thread(
                embedding_cache.lookup,
                EMBED_MODEL_ID,
                [item[7] for item in batch if item[7]],
                DIMENSIONS,
            )
            if cached:
                await conn.executemany(
                    """UPDATE tank.assistant_import_items SET embedding=$6
                    WHERE tenant_id=$1 AND import_id=$2 AND kind=$3 AND scope=$4 AND source_id=$5""",
                    [
                        (*item[:5], cached[item[7]])
                        for item in batch
                        if item[7] in cached
                    ],
                )
            await conn.execute(
                "UPDATE tank.assistant_imports SET processed=processed+$3 WHERE tenant_id=$1 AND id=$2",
                tenant,
                jid,
                len(rows),
            )
    state = {
        "messages": [],
        "steps": {},
        "cards": {},
        "receipts": [],
        "active_turn": None,
        "import_id": str(jid),
    }
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            ITEM_SQL,
            tenant,
            jid,
            "conversations",
            "",
            cid,
            thread,
            None,
            conv["title"] or "",
            encode(dict(conv)),
        )
        await conn.execute(
            """INSERT INTO tank.command_threads(thread_id,tenant_id,user_id,trigger_signin_issuer,title,state,created_at,updated_at)
            VALUES($1,$2,$3,$4,$5,$6::jsonb,coalesce(to_timestamp($7),now()),coalesce(to_timestamp($8),to_timestamp($7),now()))
            ON CONFLICT (thread_id) DO NOTHING""",
            thread,
            tenant,
            job["user_id"],
            job["issuer"],
            conv["title"] or "",
            encode(state),
            conv["created"],
            conv["updated"],
        )


async def remove(pool, storage, job):
    tenant, jid = job["tenant_id"], job["id"]
    for row in await pool.fetch(
        "SELECT data FROM tank.assistant_import_items WHERE tenant_id=$1 AND import_id=$2 AND kind='files'",
        tenant,
        jid,
    ):
        file = unpack(row["data"])
        for offset in range(0, file["bytes"], BLOCK_BYTES):
            await storage.delete(
                str(tenant), "uploads", file_part(jid, file["id"], offset)
            )
    async with pool.acquire() as conn, conn.transaction():
        # Preserve user-authored turns and their attached command records.
        await conn.execute(
            """DELETE FROM tank.command_threads WHERE tenant_id=$1 AND state->>'import_id'=$2
            AND seq=0 AND state->'messages'='[]'::jsonb""",
            tenant,
            str(jid),
        )
        await conn.execute(
            """UPDATE tank.command_threads t
               SET state=t.state-'import_id',
                   title=CASE WHEN t.title=i.text_value THEN
                       coalesce(nullif(left(t.state->'messages'->0->>'content',80),''),'New chat')
                       ELSE t.title END,
                   created_at=t.updated_at
               FROM tank.assistant_import_items i
               WHERE t.tenant_id=$1 AND t.state->>'import_id'=$2 AND i.tenant_id=t.tenant_id
                   AND i.import_id=$3 AND i.thread_id=t.thread_id AND i.kind='conversations'""",
            tenant,
            str(jid),
            jid,
        )
    await Uploads(pool, storage, identity(job)).delete_archive(jid)


def staging_path(jid):
    root = Path(gettempdir()) / f"tank-assistant-imports-{os.getuid()}"
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise OSError("Unsafe import staging directory")
    return root / str(UUID(str(jid)))


@contextmanager
def stage_directory(path):
    path.mkdir(mode=0o700)
    try:
        yield path
    finally:
        shutil.rmtree(path)


async def run_one(pool, storage, tenant, jid):
    with tenant_scope(tenant):
        async with pool.acquire() as lease, lease.transaction():
            if not await lease.fetchval(
                "SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))", str(jid)
            ):
                return
            job = await pool.fetchrow(
                "SELECT * FROM tank.assistant_imports WHERE tenant_id=$1 AND id=$2",
                tenant,
                jid,
            )
            if not job or job["state"] not in {"uploaded", "confirmed", "deleting"}:
                return
            directory = staging_path(jid)
            # The advisory lock is released on process death. Discard its private scratch data.
            if directory.exists():
                shutil.rmtree(directory)
            if job["state"] == "deleting":
                return await remove(pool, storage, job)
            try:
                with stage_directory(directory):
                    path = directory / "archive.zip"
                    staged = directory / "preview.sqlite"
                    with path.open("w+b") as target:
                        await Uploads(pool, storage, identity(job)).copy_archive(
                            jid, target
                        )
                    summary = await asyncio.to_thread(scan, path, staged, job["source"])
                    if job["state"] == "confirmed":
                        await publish(pool, storage, job, staged, path)
                    else:
                        await save_choices(pool, job, staged)
                async with pool.acquire() as conn, conn.transaction():
                    if job["state"] == "confirmed":
                        await conn.execute(
                            """DELETE FROM tank.assistant_import_items WHERE tenant_id=$1 AND
                            import_id=$2 AND kind='choice'""",
                            tenant,
                            jid,
                        )
                    await conn.execute(
                        """UPDATE tank.assistant_imports SET state=$3,preview=$4::jsonb,reason=NULL
                        WHERE tenant_id=$1 AND id=$2 AND state=$5""",
                        tenant,
                        jid,
                        "preview" if job["state"] == "uploaded" else "complete",
                        encode(summary),
                        job["state"],
                    )
            except ImportFormatError as error:
                await pool.execute(
                    """UPDATE tank.assistant_imports SET state='failed',reason=$3
                    WHERE tenant_id=$1 AND id=$2 AND state=$4""",
                    tenant,
                    jid,
                    str(error),
                    job["state"],
                )


async def loop(runtime):
    import storage

    while True:
        try:
            with tenant_scope(None, administrative=True):
                directory = runtime._admin_pool or runtime.pool()
                jobs = await directory.fetch("""SELECT id,tenant_id FROM tank.assistant_imports
                    WHERE state IN ('uploaded','confirmed','deleting') ORDER BY created_at""")
            if jobs:
                store = storage.uploads()
                try:
                    for job in jobs:
                        try:
                            await run_one(
                                runtime.pool(), store, job["tenant_id"], job["id"]
                            )
                        except (
                            OSError,
                            RuntimeError,
                            asyncpg.PostgresError,
                            StorageError,
                            sqlite3.Error,
                        ) as error:
                            logging.getLogger(__name__).warning(
                                "Import worker retry: %s", type(error).__name__
                            )
                finally:
                    await store.close()
        except (
            OSError,
            RuntimeError,
            asyncpg.PostgresError,
            StorageError,
            sqlite3.Error,
        ) as error:
            logging.getLogger(__name__).warning(
                "Import queue unavailable: %s", type(error).__name__
            )
        await asyncio.sleep(2)
