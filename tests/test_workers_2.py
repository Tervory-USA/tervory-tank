"""WORKERS-2: heartbeat, the workers pause, the /control tile data, and the auto-updater."""

from __future__ import annotations
from trigger_signin_fakes import set_founders

import asyncio
import logging
import importlib
import os
import socket
import sqlite3
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "postgresql://x:y@localhost/z")
os.environ.setdefault("LITELLM_MASTER_KEY", "test")
os.environ.setdefault("TANK_API_KEY", "test")

import controls  # noqa: E402
import workers_status  # noqa: E402
from workers import tank_status, updater  # noqa: E402
from workers.settings import PLATFORM_TENANT, Settings  # noqa: E402

update_pending = importlib.import_module("workers.service").update_pending
ROOT = Path(__file__).resolve().parents[1]
WORKER_KEY = "workers-key-" + "x" * 20
FOUNDER = {"x-tank-key": "offline-workspace-key", "x-tervory-admin": "founder-one"}


class Conn:
    def __init__(self) -> None:
        self.paused = False
        self.beat: dict | None = None
        self.writes: list[tuple[str, tuple]] = []
        self.fail = False
        self.reads: list[tuple[str, tuple]] = []
        self.pause_control: dict | None = None
        self.pause_change: dict | None = None
        self.build_counts = {"queued": 0, "running": 0, "awaiting_review": 0}
        self.readonly_transactions: list[dict] = []
        self.acquisitions = 0

    def acquire(self, **options):
        self.acquisitions += 1
        if options:
            self.readonly_transactions.append(options)
        return self

    def transaction(self, **options):
        # Like tank.tenant_db.TenantPool: every checkout is already inside a read-committed
        # transaction, so asyncpg rejects a nested transaction with other isolation/readonly.
        if options.get("isolation") not in (None, "read_committed") or options.get("readonly"):
            raise RuntimeError("nested transaction has a different isolation level")
        return self

    async def __aenter__(self):
        if self.fail:
            raise RuntimeError("database unavailable")
        return self

    async def __aexit__(self, *_):
        return False

    async def fetchval(self, sql, *args):
        self.reads.append((sql, args))
        if "tank.workers_controls" in sql:
            return self.paused
        if "tank.controls" in sql:
            return False
        return None

    async def fetchrow(self, sql, *args):
        self.reads.append((sql, args))
        if "tank.workers_controls" in sql:
            return self.pause_control
        if "tank.control_log" in sql:
            return self.pause_change
        if "tank.command_builds" in sql:
            return self.build_counts
        return self.beat

    async def fetch(self, sql, *args):
        return []

    async def execute(self, sql, *args):
        self.writes.append((sql, args))
        if "INSERT INTO tank.workers_controls" in sql:
            self.paused = args[1]
        if "INSERT INTO tank.workers_heartbeat" in sql:
            self.beat = {
                "worker": args[0], "state": args[1], "issue": args[2], "commit": args[3],
                "last_error": args[4], "seen_at": datetime.now(timezone.utc),
            }


@pytest.fixture
def conn(monkeypatch):
    value = Conn()
    monkeypatch.setattr(controls, "db", lambda: value)
    monkeypatch.setattr(workers_status, "db", lambda: value)
    return value


@pytest.fixture
def client(monkeypatch, conn):
    monkeypatch.setenv("TANK_API_KEY", "offline-workspace-key")
    set_founders(monkeypatch, "founder-one")
    monkeypatch.setenv("TANK_KEY_WORKERS", WORKER_KEY)
    app = FastAPI()
    app.include_router(controls.router)
    app.include_router(workers_status.router)
    app.include_router(workers_status.founder_router)
    return TestClient(app)


# ---------- Tank: heartbeat ----------


def test_heartbeat_needs_the_workers_key(client, conn):
    body = {"state": "running", "commit": "abc1234"}
    for headers in ({}, {"x-tank-key": "wrong"}, {"x-tank-key": "offline-workspace-key"}):
        assert client.post("/v1/workers/heartbeat", json=body, headers=headers).status_code == 401
        assert client.get("/v1/workers/paused", headers=headers).status_code == 401
    assert not conn.writes


def test_heartbeat_upserts_and_redacts(client, conn):
    secret = "ghs_" + "A" * 30
    body = {"state": "running", "issue": 211, "commit": "C379A45", "last_error": f"task 211 failed: token {secret}"}
    resp = client.post("/v1/workers/heartbeat", json=body, headers={"x-tank-key": WORKER_KEY})
    assert resp.status_code == 200
    assert conn.beat and conn.beat["commit"] == "c379a45" and conn.beat["issue"] == 211
    assert secret not in (conn.beat["last_error"] or "") and "[redacted]" in conn.beat["last_error"]
    for bad in ({"state": "dead", "commit": "abc1234"}, {"state": "running", "commit": "not a sha"},
                {"state": "running", "commit": "abc1234", "worker": "Boston Host"}, {"state": "running", "extra": 1}):
        assert client.post("/v1/workers/heartbeat", json=bad, headers={"x-tank-key": WORKER_KEY}).status_code == 422


def test_scrub_catches_tokens_and_keys():
    text = "a ghp_" + "b" * 20 + " Bearer zzz x-tank-key: kkk sk-" + "c" * 20 + " -----BEGIN " + "RSA PRIVATE KEY----- MII"
    out = workers_status.scrub(text) or ""
    for leaked in ("ghp_", "zzz", "kkk", "sk-c", "MII"):
        assert leaked not in out
    assert len(workers_status.scrub("x" * 5000) or "") == workers_status.MAX_ERROR


# ---------- Tank: the workers pause ----------


def test_workers_pause_is_founder_only_and_logged_like_the_paid_pause(client, conn):
    for headers in ({}, {**FOUNDER, "x-tervory-admin": "other"}, {"x-tank-key": WORKER_KEY}):
        assert client.put("/v1/controls/workers-paused", headers=headers, json={"paused": True}).status_code == 404
        assert client.get("/v1/controls/workers", headers=headers).status_code == 404
    assert not conn.writes
    for value in (True, False, False):
        assert client.put("/v1/controls/workers-paused", headers=FOUNDER, json={"paused": value}).json() == {"workers_paused": value}
    audit = [args for sql, args in conn.writes if "INSERT INTO tank.control_log" in sql]
    assert [args[2:] for args in audit] == [(False, True), (True, False), (False, False)]
    assert all(args[:2] == (controls.PLATFORM, "founder-one") for args in audit)
    sql = [sql for sql, _ in conn.writes if "INSERT INTO tank.control_log" in sql][0]
    assert "'workers_paused'" in sql and "(tenant_id,name,by_user,old_value,new_value)" in sql


def test_worker_reads_the_pause_and_it_fails_closed(client, conn):
    conn.paused = True
    assert client.get("/v1/workers/paused", headers={"x-tank-key": WORKER_KEY}).json() == {"paused": True}
    conn.paused = False
    assert client.get("/v1/workers/paused", headers={"x-tank-key": WORKER_KEY}).json() == {"paused": False}
    conn.fail = True
    assert client.get("/v1/workers/paused", headers={"x-tank-key": WORKER_KEY}).status_code == 503


def test_founder_tile_shows_stale_after_three_minutes(client, conn):
    assert client.get("/v1/controls/workers", headers=FOUNDER).json()["worker"] is None
    client.post("/v1/workers/heartbeat", json={"state": "paused", "commit": "abc1234"}, headers={"x-tank-key": WORKER_KEY})
    tile = client.get("/v1/controls/workers", headers=FOUNDER).json()
    assert tile["worker"]["checking_in"] is True and tile["worker"]["state"] == "paused"
    assert tile["stale_after_s"] == 180
    old = {**conn.beat, "seen_at": datetime.now(timezone.utc) - timedelta(minutes=4)}
    assert workers_status.view(old)["checking_in"] is False


def test_founder_worker_diagnostics_are_metadata_only_and_readonly(client, conn):
    at = datetime(2026, 10, 30, 18, 30, tzinfo=timezone.utc)
    conn.pause_control = {"value": True, "updated_by": "founder-one", "updated_at": at,
                          "tenant_id": "private-tenant", "private": "must-not-leak"}
    conn.pause_change = {"by_user": "founder-one", "old_value": False, "new_value": True, "at": at,
                         "task": "private-task", "path": "private-path"}
    conn.build_counts = {"queued": 2, "running": 1, "awaiting_review": 3}
    response = client.get("/v1/controls/workers", headers=FOUNDER)
    assert response.status_code == 200
    assert response.json() == {
        "workers_paused": True, "worker": None, "stale_after_s": 180,
        "pause_control": {"updated_by": "founder-one", "updated_at": at.isoformat()},
        "last_pause_change": {"by_user": "founder-one", "old_value": False, "new_value": True,
                              "at": at.isoformat()},
        "build_counts": {"queued": 2, "running": 1, "awaiting_review": 3},
    }
    assert not conn.writes
    assert conn.readonly_transactions == [{"readonly": True, "isolation": "repeatable_read"}]
    assert len(conn.reads) == 4
    assert all(sql.lstrip().startswith("SELECT") for sql, _ in conn.reads)
    for sql, args in conn.reads:
        assert not any(word in sql.upper() for word in ("UPDATE ", "INSERT ", "DELETE ", "FOR UPDATE", "SKIP LOCKED"))
        if "tank.workers_controls" in sql or "tank.control_log" in sql:
            assert args == (controls.PLATFORM,)
            assert "tenant_id=$1" in sql and "name='workers_paused'" in sql
        if "tank.control_log" in sql:
            assert "ORDER BY at DESC LIMIT 1" in sql
        if "tank.command_builds" in sql:
            assert "t.thread_id=b.thread_id AND t.tenant_id=b.tenant_id" in sql
            assert "b.status IN ('queued','running','awaiting_review')" in sql
            assert not any(field in sql for field in ("brief_markdown", "user_id", "pr_url", "followup_text"))


def test_worker_diagnostics_missing_control_and_history_are_explicit(client, conn):
    response = client.get("/v1/controls/workers", headers=FOUNDER)
    assert response.status_code == 200
    body = response.json()
    assert body["workers_paused"] is False
    assert body["pause_control"] is None and body["last_pause_change"] is None
    assert body["build_counts"] == {"queued": 0, "running": 0, "awaiting_review": 0}
    assert not conn.writes


def test_worker_diagnostics_reject_nonfounders_before_database_reads(client, conn):
    for headers in ({}, {**FOUNDER, "x-tervory-admin": "other"},
                    {"x-tank-key": WORKER_KEY}, {**FOUNDER, "x-tank-key": "wrong"},
                    {"x-tank-key": "offline-workspace-key", "x-tervory-user": "founder-one"}):
        assert client.get("/v1/controls/workers", headers=headers).status_code == 404
    assert conn.acquisitions == 0 and not conn.reads and not conn.writes


def test_worker_key_pause_response_does_not_expose_diagnostics(client, conn):
    conn.paused = True
    assert client.get("/v1/workers/paused", headers={"x-tank-key": WORKER_KEY}).json() == {"paused": True}
    assert not conn.writes


def test_worker_diagnostics_database_failure_is_not_false_or_zero(client, conn):
    conn.fail = True
    response = client.get("/v1/controls/workers", headers=FOUNDER)
    assert response.status_code == 503
    assert response.json() == {"detail": "worker diagnostics unavailable"}
    assert not conn.writes


def test_worker_diagnostics_counts_join_both_thread_and_tenant(client, conn, monkeypatch):
    # Execute the route's real aggregate SQL locally; a mock count cannot catch
    # a missing tenant join or accidentally counting completed/failed builds.
    with sqlite3.connect(":memory:", check_same_thread=False) as memory:
        memory.row_factory = sqlite3.Row
        memory.execute("ATTACH DATABASE ':memory:' AS tank")
        memory.execute("CREATE TABLE tank.command_threads (thread_id text, tenant_id text)")
        memory.execute("CREATE TABLE tank.command_builds (thread_id text, tenant_id text, status text)")
        memory.executemany("INSERT INTO tank.command_threads VALUES (?,?)", [("thread-a", "tenant-a"), ("thread-b", "tenant-b")])
        rows = [("thread-a", "tenant-a", "queued"), ("thread-b", "tenant-b", "queued"),
                ("thread-a", "tenant-b", "queued"), ("missing", "tenant-a", "queued"),
                ("thread-a", "tenant-a", "running"), ("thread-b", "tenant-b", "awaiting_review"),
                ("thread-a", "tenant-a", "done"), ("thread-b", "tenant-b", "failed")]
        memory.executemany("INSERT INTO tank.command_builds VALUES (?,?,?)", rows)
        original = conn.fetchrow

        async def fetchrow(sql, *args):
            if "tank.command_builds" in sql:
                conn.reads.append((sql, args))
                return dict(memory.execute(sql, args).fetchone())
            return await original(sql, *args)

        monkeypatch.setattr(conn, "fetchrow", fetchrow)
        response = client.get("/v1/controls/workers", headers=FOUNDER)
        assert response.status_code == 200
        assert response.json()["build_counts"] == {"queued": 2, "running": 1, "awaiting_review": 1}
        assert [tuple(row) for row in memory.execute("SELECT * FROM tank.command_builds")] == rows
    assert not conn.writes


def test_worker_diagnostics_query_error_has_no_partial_or_private_response(client, conn, monkeypatch):
    original = conn.fetchrow

    async def fetchrow(sql, *args):
        if "tank.command_builds" in sql:
            raise RuntimeError("private database error and query contents")
        return await original(sql, *args)

    monkeypatch.setattr(conn, "fetchrow", fetchrow)
    response = client.get("/v1/controls/workers", headers=FOUNDER)
    assert response.status_code == 503
    assert response.json() == {"detail": "worker diagnostics unavailable"}
    assert not conn.writes


def test_storage_is_additive_and_main_only_registers_routes():
    schema = (ROOT / "tank/schema.sql").read_text()
    # This lane owns its block, not additive migrations appended by other lanes.
    block = schema.split("-- WORKERS-2:", 1)[1].split("-- MOA-1:", 1)[0]
    assert "CREATE TABLE IF NOT EXISTS tank.workers_heartbeat" in block
    assert "CREATE TABLE IF NOT EXISTS tank.workers_controls" in block
    assert "ALTER TABLE" not in block and "DROP" not in block
    assert "CHECK (name = 'paid_paused')" in schema
    main = (ROOT / "tank/main.py").read_text()
    from routes_registry import ROUTES
    assert [entry for entry in ROUTES if entry[1] == 'workers_status'] == [
        ('early', 'workers_status', 'router', None, True),
        ('early', 'workers_status', 'founder_router', None, True),
    ]
    assert main.count(".register_routes(__import__(\"sys\").modules[__name__], 'early')") == 1
    assert 'return await __import__("workers_status").panel()' in main
    assert (ROOT / "tank/workers_status.py").is_file() and "COPY *.py " in (ROOT / "tank/Dockerfile").read_text()


# ---------- worker: heartbeat and pause ----------


def _settings(tmp_path: Path) -> Settings:
    return Settings(link="loopback", tank_url="http://127.0.0.1:8100", tenant_id=PLATFORM_TENANT, code_dir=str(tmp_path))


def test_worker_pause_check_fails_closed_and_heartbeat_is_redacted(tmp_path, monkeypatch):
    monkeypatch.setenv("TANK_KEY_WORKERS", WORKER_KEY)
    (tmp_path / "COMMIT").write_text("c379a45aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n")
    seen: list[httpx.Request] = []
    mode = {"paused": False, "status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/workers/paused":
            return httpx.Response(mode["status"], json={"paused": mode["paused"]})
        return httpx.Response(200, json={"ok": True})

    async def run() -> list[bool]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            control = tank_status.TankControl(_settings(tmp_path), client)
            results = [await control.paused()]
            mode["paused"] = True
            results.append(await control.paused())
            mode.update(paused=False, status=503)
            results.append(await control.paused())
            assert await control.heartbeat(issue=211, last_error="boom ghs_" + "Z" * 30)
            return results

    assert asyncio.run(run()) == [False, True, True]
    beat = seen[-1]
    assert str(beat.url) == "http://127.0.0.1:8100/v1/workers/heartbeat"
    assert beat.headers["x-tank-key"] == WORKER_KEY
    body = beat.content.decode()
    assert '"state":"paused"' in body.replace(" ", "") and "c379a45" in body and "ghs_Z" not in body


def test_last_error_handler_keeps_one_redacted_line():
    handler = tank_status.LastError()
    logger = logging.getLogger("workers.test-last-error")
    logger.addHandler(handler)
    logger.warning("task %s failed: %s", 211, "token ghs_" + "q" * 20)
    logger.info("ignored")
    logger.removeHandler(handler)
    assert handler.line and "qqqq" not in handler.line and "211" in handler.line


# ---------- auto-update ----------


def test_decide():
    assert updater.decide(deployed_tree="t1", new_tree="t1", has_marker=True).action == "none"
    assert updater.decide(deployed_tree="t1", new_tree="t2", has_marker=True).action == "update"
    assert updater.decide(deployed_tree="", new_tree="t2", has_marker=True).action == "update"
    assert updater.decide(deployed_tree="t1", new_tree="t2", has_marker=False).action == "skip"


def test_git_env_keeps_the_token_out_of_argv_and_urls():
    token = "ghs_" + "T" * 30
    env = updater.git_env(token)
    assert token not in " ".join(env.values())
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    source = (ROOT / "workers/updater.py").read_text()
    assert "x-access-token:{token}@" not in source


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_update_replaces_workers_only_when_main_has_the_host_install(tmp_path, caplog):
    origin = tmp_path / "origin"
    (origin / "workers/host").mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "main", str(origin))
    (origin / "workers/requirements.txt").write_text("httpx\n")
    (origin / "workers/a.py").write_text("A = 1\n")
    (origin / "workers/run.sh").write_text("#!/bin/sh\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "old main without host install")
    srv = tmp_path / "srv"
    (srv / "app/workers").mkdir(parents=True)
    (srv / "app/workers/a.py").write_text("A = 'deployed'\n")
    (srv / "app/COMMIT").write_text("d" * 40 + "\n")
    (srv / "app/WORKERS_TREE").write_text("e" * 40 + "\n")
    (srv / "venv/bin").mkdir(parents=True)
    import hashlib

    (srv / "venv/.requirements.sha256").write_text(hashlib.sha256(b"httpx\n").hexdigest() + "\n")
    settings = Settings(service_port=_free_port())
    cache = tmp_path / "cache"
    with caplog.at_level(logging.INFO, logger="workers.updater"):
        plan = updater.update(settings, "ghs_" + "x" * 30, srv=srv, cache=cache, restart=False, remote=str(origin))
    assert plan.action == "skip"
    assert (srv / "app/workers/a.py").read_text() == "A = 'deployed'\n"
    (origin / "workers/host/tervory-workers.service").write_text("[Service]\n")
    (origin / "workers/a.py").write_text("A = 2\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "main with host install")
    new = _git(origin, "rev-parse", "HEAD")
    with caplog.at_level(logging.INFO, logger="workers.updater"):
        plan = updater.update(settings, "ghs_" + "x" * 30, srv=srv, cache=cache, restart=False, remote=str(origin))
    assert plan.action == "update"
    assert (srv / "app/workers/a.py").read_text() == "A = 2\n"
    assert (srv / "app/COMMIT").read_text().strip() == new
    assert oct((srv / "app/workers/a.py").stat().st_mode & 0o777) == oct(0o644)
    assert oct((srv / "app/workers/run.sh").stat().st_mode & 0o777) == oct(0o755)
    assert f"workers updated: {'d' * 12} -> {new[:12]}" in caplog.text
    assert "ghs_" not in caplog.text
    again = updater.update(settings, "ghs_" + "x" * 30, srv=srv, cache=cache, restart=False, remote=str(origin))
    assert again.action == "none"


def test_timer_units_and_install_script():
    timer = (ROOT / "workers/host/tervory-workers-update.timer").read_text()
    assert "OnUnitActiveSec=5min" in timer and "WantedBy=timers.target" in timer
    unit = (ROOT / "workers/host/tervory-workers-update.service").read_text()
    for line in ("Type=oneshot", "NoNewPrivileges=yes", "UMask=0077", "ExecStart=/srv/tervory-workers/venv/bin/python -m workers.updater",
                 "EnvironmentFile=/etc/tervory-workers/worker.env"):
        assert line in unit.splitlines()
    script = (ROOT / "workers/host/install.sh").read_text()
    assert "tervory-workers-update.timer" in script and "enable --now" in script
    assert "WORKERS_TREE" in script


def test_control_tile_is_wired():
    control = ROOT / "workspace/app/control"
    view = (control / "view.tsx").read_text()
    assert "WorkersTile" in view and "not checking in" in view
    workers = (control / "workers.ts").read_text()
    assert "STALE_AFTER_S = 180" in workers
    assert "/v1/controls/workers-paused" in workers and "/v1/controls/workers" in workers
    assert "workersPauseAction" in (control / "actions.ts").read_text()
    assert uuid.UUID(str(controls.PLATFORM))


# ---------- Claude review on 39b67d0 (same pass) ----------


def _origin_with_host_install(tmp_path: Path) -> tuple[Path, Path, Settings]:
    origin = tmp_path / "origin"
    (origin / "workers/host").mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "main", str(origin))
    (origin / "workers/requirements.txt").write_text("httpx\n")
    (origin / "workers/host/tervory-workers.service").write_text("[Service]\n")
    (origin / "workers/a.py").write_text("A = 1\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "main")
    srv = tmp_path / "srv"
    (srv / "app/workers").mkdir(parents=True)
    (srv / "app/workers/a.py").write_text("A = 'deployed'\n")
    (srv / "app/WORKERS_TREE").write_text("e" * 40 + "\n")
    (srv / "venv/bin").mkdir(parents=True)
    import hashlib

    (srv / "venv/.requirements.sha256").write_text(hashlib.sha256(b"httpx\n").hexdigest() + "\n")
    return origin, srv, Settings(service_port=_free_port())


def test_updater_refuses_a_non_fast_forward_main(tmp_path):
    origin, srv, settings = _origin_with_host_install(tmp_path)
    cache = tmp_path / "cache"
    token = "ghs_" + "x" * 30
    assert updater.update(settings, token, srv=srv, cache=cache, restart=False, remote=str(origin)).action == "update"
    deployed = (srv / "app/workers/a.py").read_text()
    # Someone force-pushes main to an unrelated history.
    _git(origin, "checkout", "-q", "--orphan", "rewrite")
    (origin / "workers/a.py").write_text("A = 'rewritten'\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "rewritten main")
    _git(origin, "branch", "-q", "-M", "rewrite", "main")
    plan = updater.update(settings, token, srv=srv, cache=cache, restart=False, remote=str(origin))
    assert plan == updater.Plan("skip", "main did not fast-forward")
    assert (srv / "app/workers/a.py").read_text() == deployed
    source = (ROOT / "workers/updater.py").read_text()
    assert '"+refs/heads/' not in source and "merge-base" in source


def test_update_pending_stops_new_tasks_until_applied(tmp_path, monkeypatch):
    origin, srv, settings = _origin_with_host_install(tmp_path)
    cache = tmp_path / "cache"
    token = "ghs_" + "x" * 30
    monkeypatch.setattr(updater, "busy", lambda port: True)
    plan = updater.update(settings, token, srv=srv, cache=cache, restart=False, remote=str(origin))
    assert plan == updater.Plan("skip", "task running")
    assert (srv / "UPDATE_PENDING").exists()
    # The worker server, whose code lives in srv/app, takes no new job while the flag is there.
    assert update_pending(_settings(srv / "app"))
    monkeypatch.setattr(updater, "busy", lambda port: False)
    assert updater.update(settings, token, srv=srv, cache=cache, restart=False, remote=str(origin)).action == "update"
    assert not (srv / "UPDATE_PENDING").exists()
    assert not update_pending(_settings(srv / "app"))


def test_fix_modes_skips_symlinks(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("secret\n")
    outside.chmod(0o600)
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "sub/a.py").write_text("A = 1\n")
    (tree / "sub/a.py").chmod(0o600)
    (tree / "link").symlink_to(outside)
    (tree / "dirlink").symlink_to(tmp_path)
    updater.fix_modes(tree)
    assert oct((tree / "sub/a.py").stat().st_mode & 0o777) == oct(0o644)
    assert oct(outside.stat().st_mode & 0o777) == oct(0o600)


# ---------- Claude re-review 5604142464 (same pass B, C) ----------


def test_b_pending_is_written_before_the_busy_check(tmp_path, monkeypatch):
    origin, srv, settings = _origin_with_host_install(tmp_path)
    seen: list[bool] = []

    def busy(port: int) -> bool:
        seen.append((srv / "UPDATE_PENDING").exists())
        return False

    monkeypatch.setattr(updater, "busy", busy)
    plan = updater.update(settings, "ghs_" + "x" * 30, srv=srv, cache=tmp_path / "cache", restart=False, remote=str(origin))
    assert plan.action == "update"
    # Checked twice (before staging and just before the swap), the flag already there both times.
    assert seen == [True, True]
    assert not (srv / "UPDATE_PENDING").exists()


def test_b_busy_is_rechecked_just_before_the_swap(tmp_path, monkeypatch):
    origin, srv, settings = _origin_with_host_install(tmp_path)
    answers = iter([False, True])
    monkeypatch.setattr(updater, "busy", lambda port: next(answers))
    plan = updater.update(settings, "ghs_" + "x" * 30, srv=srv, cache=tmp_path / "cache", restart=False, remote=str(origin))
    assert plan == updater.Plan("skip", "task running")
    assert (srv / "app/workers/a.py").read_text() == "A = 'deployed'\n"
    assert not (srv / "app.new").exists()
    assert (srv / "UPDATE_PENDING").exists()


def test_c_stale_pending_is_cleared_on_a_refused_fast_forward(tmp_path, monkeypatch):
    origin, srv, settings = _origin_with_host_install(tmp_path)
    cache = tmp_path / "cache"
    token = "ghs_" + "x" * 30
    monkeypatch.setattr(updater, "busy", lambda port: False)
    assert updater.update(settings, token, srv=srv, cache=cache, restart=False, remote=str(origin)).action == "update"
    (srv / "UPDATE_PENDING").write_text("stale\n")
    _git(origin, "checkout", "-q", "--orphan", "rewrite")
    (origin / "workers/a.py").write_text("A = 'rewritten'\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "rewritten main")
    _git(origin, "branch", "-q", "-M", "rewrite", "main")
    plan = updater.update(settings, token, srv=srv, cache=cache, restart=False, remote=str(origin))
    assert plan == updater.Plan("skip", "main did not fast-forward")
    assert not (srv / "UPDATE_PENDING").exists()


def test_c_stale_pending_is_cleared_when_the_update_fails(tmp_path, monkeypatch):
    origin, srv, settings = _origin_with_host_install(tmp_path)
    monkeypatch.setattr(updater, "busy", lambda port: False)

    def broken(root):
        raise OSError("disk full")

    monkeypatch.setattr(updater, "fix_modes", broken)
    with pytest.raises(OSError, match="disk full"):
        updater.update(settings, "ghs_" + "x" * 30, srv=srv, cache=tmp_path / "cache", restart=False, remote=str(origin))
    assert not (srv / "UPDATE_PENDING").exists()
    assert (srv / "app/workers/a.py").read_text() == "A = 'deployed'\n"
