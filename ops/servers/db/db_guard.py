#!/usr/bin/env python3
"""Tervory's own Postgres on servers a and b (founder, 8 Dec 2026: self-host instead of Neon).

One Postgres per database (stanza main, and za while ZA runs on the servers) on each server.
Exactly one of the two is the primary; the other is a standby that replays the primary's WAL
from Cloudflare R2. There is no network between the servers: R2 is both the backup and the
replication path, so the standby is a restore of the backups that runs all day long.

  backups     pgBackRest, repository in R2, encrypted (aes-256-cbc). WAL is pushed as it is
              written and at least once a minute (archive_timeout); a full backup every night
              at 02:00 UTC, the last 14 kept. Point-in-time restore to any moment since.
  the lease   one small object in R2 (<repo path>-lease.json) says which server is primary.
              The primary renews it every 15 seconds with a conditional write (If-Match).
              Only the holder may write to its database:
                - renewal refused with 412 (the other server took over): Postgres stops at
                  once; on restart this server rejoins as the standby;
                - R2 unreachable for FENCE_S (2 minutes): the database turns read-only until a
                  renewal succeeds again.
  takeover    the standby promotes itself only when the lease has expired (LEASE_S, 5 minutes
              after the primary's last renewal) plus SKEW_S (1 minute) for clocks, and it wins
              the conditional write. The old primary fenced itself 3 minutes earlier, so the
              two can never both accept writes. Data at risk on a takeover: what the primary
              wrote in its last minute (the WAL not yet in R2).
  rejoin      an old primary that lost the lease moves its data folder aside (one copy kept,
              as diverged/) and restores itself from R2 as the new standby. No step by hand.
  health      GET :8081/role answers 200 only on the writable primary; the load balancer's
              health (server_health.py) includes it, so traffic follows the primary.
              GET :8081/live answers 200 while this guard runs.

  db_guard.py start   the container's entrypoint: prepare the data folder for this server's
                      part, start the guard, then exec the official postgres entrypoint
  db_guard.py watch   the guard loop (started by start; runs as the postgres user)
  db_guard.py seed    no lease, no guard: Postgres for the restore workflow's day-one move,
                      which restores the old backups into it, checks them, then takes the
                      first pgBackRest backup into R2 (restore-to-managed, target servers)

Settings (names only; the compose file supplies them): SERVER_ROLE, DB_STANZA, PGDATA,
POSTGRES_USER, POSTGRES_DB, POSTGRES_PASSWORD and pgBackRest's own PGBACKREST_* names (the
lease uses the same bucket and key as the backups).
Logs are one JSON object per line with a "kind" (Grafana alerts read them). Never logged:
passwords, keys, row values.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r2 import Bucket, PreconditionFailed, R2Error, from_environment

ROLES = ("a", "b")
LEASE_S = int(os.environ.get("DB_LEASE_S", "300"))
SKEW_S = int(os.environ.get("DB_SKEW_S", "60"))
FENCE_S = int(os.environ.get("DB_FENCE_S", "120"))
TICK_S = float(os.environ.get("DB_TICK_S", "15"))
BACKUP_HOUR_UTC = int(os.environ.get("DB_BACKUP_HOUR_UTC", "2"))
FULL_EVERY_S = 20 * 3600
REPORT_EVERY_S = 300
SOCKET = "/var/run/postgresql"
HEALTH_PORT = 8081


def log(kind: str, **fields) -> None:
    print(json.dumps({"kind": kind, "stanza": os.environ.get("DB_STANZA", ""),
                      "server": os.environ.get("SERVER_ROLE", ""), **fields}, sort_keys=True), flush=True)


# ---------------------------------------------------------------- the lease (pure, tested)

@dataclass
class Lease:
    owner: str
    epoch: int
    expires_at: float
    lsn: str = ""
    etag: str = ""

    def body(self) -> bytes:
        return json.dumps({"owner": self.owner, "epoch": self.epoch, "expires_at": round(self.expires_at, 3),
                           "lsn": self.lsn}, sort_keys=True).encode()

    @classmethod
    def parse(cls, raw: bytes, etag: str) -> "Lease":
        try:
            data = json.loads(raw)
            owner, epoch, expires = data["owner"], int(data["epoch"]), float(data["expires_at"])
            if owner not in ROLES:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise R2Error("the database lease is unreadable") from None
        return cls(owner, epoch, expires, str(data.get("lsn") or ""), etag)

    def expired(self, now: float) -> bool:
        """True once the other server may take over: its holder fenced itself long before."""
        return now > self.expires_at + SKEW_S


def lease_key(environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    path = env.get("PGBACKREST_REPO1_PATH", "").strip("/")
    if not path:
        raise SystemExit("PGBACKREST_REPO1_PATH is not set")
    return f"{path}-lease.json"


class LeaseStore:
    def __init__(self, bucket: Bucket, key: str, me: str, clock: Callable[[], float] = time.time) -> None:
        if me not in ROLES:
            raise SystemExit("SERVER_ROLE must be a or b")
        self.bucket, self.key, self.me, self.clock = bucket, key, me, clock

    def read(self) -> Lease | None:
        found = self.bucket.get(self.key)
        return None if found is None else Lease.parse(found.body, found.etag)

    def claim_first(self) -> Lease:
        """The very first lease: only server a may write it, and only if none exists."""
        lease = Lease(self.me, 1, self.clock() + LEASE_S)
        lease.etag = self.bucket.put(self.key, lease.body(), if_none_match=True)
        return lease

    def renew(self, held: Lease, lsn: str = "") -> Lease:
        lease = Lease(self.me, held.epoch, self.clock() + LEASE_S, lsn or held.lsn)
        lease.etag = self.bucket.put(self.key, lease.body(), if_match=held.etag)
        return lease

    def take_over(self, seen: Lease) -> Lease:
        if seen.owner == self.me or not seen.expired(self.clock()):
            raise R2Error("the lease is not free to take")
        lease = Lease(self.me, seen.epoch + 1, self.clock() + LEASE_S)
        lease.etag = self.bucket.put(self.key, lease.body(), if_match=seen.etag)
        return lease


# ---------------------------------------------------------------- Postgres and pgBackRest

def pgdata() -> Path:
    return Path(os.environ.get("PGDATA", "/var/lib/postgresql/data/pgdata"))


def stanza() -> str:
    name = os.environ.get("DB_STANZA", "")
    if name not in ("main", "za"):
        raise SystemExit("DB_STANZA must be main or za")
    return name


def run(args: list[str], *, timeout: float = 120, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, text=True)
    if check and result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} {args[1] if len(args) > 1 else ''} failed (exit {result.returncode})")
    return result


def pgbackrest(*args: str, timeout: float = 6 * 3600, check: bool = True) -> subprocess.CompletedProcess:
    return run(["pgbackrest", f"--stanza={stanza()}", *args], timeout=timeout, check=check)


def sql(query: str, *, timeout: float = 30) -> str:
    result = run(["psql", "-XAtq", "-h", SOCKET, "-U", os.environ.get("POSTGRES_USER", "tervory"),
                  "-d", os.environ.get("POSTGRES_DB", "tervory"), "-v", "ON_ERROR_STOP=1", "-c", query],
                 timeout=timeout)
    return result.stdout.strip()


def backups() -> list[dict]:
    """The stanza's backups from pgBackRest's own listing; [] when the repository is empty."""
    result = pgbackrest("info", "--output=json", check=False, timeout=300)
    if result.returncode:
        return []
    try:
        info = json.loads(result.stdout or "[]")
        return list((info[0] if info else {}).get("backup") or [])
    except (ValueError, IndexError, AttributeError):
        return []


@dataclass
class Database:
    """What the guard asks of the local Postgres. Tests replace it."""
    def up(self) -> bool:
        return run(["pg_isready", "-q", "-h", SOCKET, "-U", os.environ.get("POSTGRES_USER", "tervory"),
                    "-d", os.environ.get("POSTGRES_DB", "tervory")], check=False, timeout=10).returncode == 0

    def in_recovery(self) -> bool:
        return sql("select pg_is_in_recovery()") == "t"

    def lsn(self) -> str:
        return sql("select pg_current_wal_lsn()")

    def replay_lag_bytes(self, primary_lsn: str) -> int | None:
        if not primary_lsn or not all(c in "0123456789ABCDEFabcdef/" for c in primary_lsn):
            return None
        value = sql(f"select greatest(0, pg_wal_lsn_diff('{primary_lsn}', coalesce(pg_last_wal_replay_lsn(), '0/0')))::bigint")
        return int(value) if value.isdigit() else None

    def standby_mode(self) -> bool:
        """A standby (standby.signal), not a primary still replaying R2 after a restore."""
        return (pgdata() / "standby.signal").exists()

    def promote(self) -> None:
        sql("select pg_promote(true, 300)", timeout=330)

    def read_only(self) -> bool:
        return sql("show default_transaction_read_only") == "on"

    def set_read_only(self, on: bool) -> None:
        if on:
            sql("alter system set default_transaction_read_only = on")
            sql("select pg_reload_conf()")
            sql("select count(pg_terminate_backend(pid)) from pg_stat_activity "
                "where pid <> pg_backend_pid() and backend_type = 'client backend'")
        else:
            sql("alter system reset default_transaction_read_only")
            sql("select pg_reload_conf()")

    def stop(self) -> None:
        run(["pg_ctl", "-D", str(pgdata()), "stop", "-m", "fast"], check=False, timeout=120)

    def ensure_stanza(self) -> None:
        pgbackrest("stanza-create", timeout=600)

    def newest_full(self) -> float | None:
        stops = [b.get("timestamp", {}).get("stop") for b in backups() if b.get("type") == "full"]
        stops = [s for s in stops if isinstance(s, (int, float))]
        return max(stops) if stops else None

    def full_backup(self) -> None:
        pgbackrest("backup", "--type=full")


# ---------------------------------------------------------------- the guard loop (tested)

@dataclass
class Guard:
    store: LeaseStore
    db: Database
    clock: Callable[[], float] = time.time
    held: Lease | None = None
    last_ok: float = 0.0
    fenced: bool = False
    primary: bool = False
    alive: float = 0.0
    last_report: float = 0.0
    stanza_ready: bool = False
    backup_failed_at: float = 0.0
    notes: list = field(default_factory=list)

    def tick(self) -> None:
        now = self.clock()
        self.alive = now
        if not self.db.up():
            self.primary = False
            return
        try:
            seen = self.store.read()
        except R2Error:
            if self.held is not None or self.primary:
                self._renew_failed(now)
            return
        if seen is None and self.store.me == "a":
            self.held = self.store.claim_first()
            self.last_ok = now
            log("database-lease", event="claimed", epoch=self.held.epoch)
            seen = self.held
        if seen is None:
            self.primary = False
            return
        if seen.owner == self.store.me:
            self._as_primary(seen, now)
        else:
            self.held = None
            self._as_standby(seen, now)

    # -- primary
    def _as_primary(self, seen: Lease, now: float) -> None:
        recovering = self.db.in_recovery()
        try:
            self.held = self.store.renew(self.held if self.held and self.held.etag == seen.etag else seen,
                                         "" if recovering else self.db.lsn())
        except PreconditionFailed:
            self._lost()
            return
        except R2Error:
            self._renew_failed(now)
            return
        self.last_ok = now
        if recovering:
            # A standby that won the lease promotes; a restore still replaying R2 is left to
            # finish (it promotes itself at the end of the WAL; promoting early would drop data).
            if self.db.standby_mode():
                log("database-promote", epoch=self.held.epoch)
                self.db.promote()
            return
        if self.fenced or self.db.read_only():
            self.db.set_read_only(False)
            if self.fenced:
                log("database-fence", event="lifted")
            self.fenced = False
        self.primary = True
        self._backups(now)

    def _renew_failed(self, now: float) -> None:
        if now - self.last_ok >= FENCE_S and not self.fenced:
            self.fenced = True
            self.primary = False
            log("database-fence", event="read-only", reason="the lease could not be renewed for 2 minutes")
            try:
                if self.db.up() and not self.db.in_recovery():
                    self.db.set_read_only(True)
            except RuntimeError:
                self.db.stop()

    def _lost(self) -> None:
        log("database-fence", event="stopped", reason="the other server holds the lease")
        self.primary, self.held = False, None
        self.db.stop()

    def _backups(self, now: float) -> None:
        if not self.stanza_ready:
            self.db.ensure_stanza()
            self.stanza_ready = True
        newest = self.db.newest_full()
        due = newest is None or (time.gmtime(now).tm_hour == BACKUP_HOUR_UTC and now - newest > FULL_EVERY_S)
        if not due or now - self.backup_failed_at < 3600:
            return
        started = self.clock()
        try:
            self.db.full_backup()
        except (RuntimeError, subprocess.TimeoutExpired):
            self.backup_failed_at = now
            log("database-backup", ok=False, type="full")
            return
        log("database-backup", ok=True, type="full", seconds=round(self.clock() - started, 1))

    # -- standby
    def _as_standby(self, seen: Lease, now: float) -> None:
        self.primary = False
        if not self.db.in_recovery():
            # Writable without the lease: the other server took over while this one ran.
            self._lost()
            return
        if seen.expired(now):
            try:
                self.held = self.store.take_over(seen)
            except (PreconditionFailed, R2Error):
                return
            self.last_ok = now
            log("database-takeover", epoch=self.held.epoch, previous=seen.owner)
            self.db.promote()
            return
        if now - self.last_report >= REPORT_EVERY_S:
            self.last_report = now
            log("database-standby", lag_bytes=self.db.replay_lag_bytes(seen.lsn), primary=seen.owner)


# ---------------------------------------------------------------- health

def serve_health(guard: Guard) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/live":
                ok = guard.clock() - guard.alive < max(60, 4 * TICK_S)
            elif self.path == "/role":
                ok = guard.primary and not guard.fenced
            else:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps({"ok": ok, "role": "primary" if guard.primary else "standby"}).encode()
            self.send_response(200 if ok else 503)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("0.0.0.0", HEALTH_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def watch() -> int:
    store = LeaseStore(from_environment(), lease_key(), os.environ.get("SERVER_ROLE", ""))
    guard = Guard(store, Database())
    serve_health(guard)
    while True:
        try:
            guard.tick()
        except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
            log("database-guard", ok=False, error=type(exc).__name__, detail=str(exc)[:200])
        time.sleep(TICK_S)


# ---------------------------------------------------------------- start (the entrypoint)

def as_postgres(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    """The servers run the container as postgres already; gosu only when started as root."""
    return subprocess.run((["gosu", "postgres"] if os.geteuid() == 0 else []) + args, **kwargs)


def own(path: Path) -> None:
    if os.geteuid() == 0:
        shutil.chown(path, "postgres", "postgres")


def has_backup() -> bool:
    result = as_postgres(["pgbackrest", f"--stanza={stanza()}", "info", "--output=json"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=300)
    try:
        info = json.loads(result.stdout or "[]") if result.returncode == 0 else []
        return bool((info[0] if info else {}).get("backup"))
    except (ValueError, IndexError, AttributeError):
        return False


def prepare(me: str, store: LeaseStore) -> str:
    """Make the data folder fit this server's part. Returns "primary" or "standby"."""
    data = pgdata()
    data.parent.mkdir(parents=True, exist_ok=True)
    own(data.parent)
    while True:
        try:
            lease = store.read()
            break
        except R2Error as exc:
            log("database-start", waiting="R2", detail=str(exc))
            time.sleep(30)
    part = "primary" if (lease.owner == me if lease else me == "a") else "standby"
    if (data / "PG_VERSION").exists():
        if part == "primary" or (data / "standby.signal").exists():
            return part
        # This server was the primary and lost the lease: keep one copy aside, rejoin from R2.
        aside = data.parent / "diverged"
        shutil.rmtree(aside, ignore_errors=True)
        data.rename(aside)
        log("database-start", event="rejoin", kept="diverged")
    while not has_backup():
        if part == "primary":
            # Nothing in R2 yet and this server holds (or will claim) the lease: a new database.
            log("database-start", event="new-database")
            return part
        log("database-start", waiting="the first backup in R2")
        time.sleep(60)
    data.mkdir(parents=True, exist_ok=True)
    own(data)
    data.chmod(0o700)
    # A primary replays every WAL file in R2, then promotes itself (no standby.signal).
    kind = ["--type=standby"] if part == "standby" else []
    log("database-start", event="restore", part=part)
    result = as_postgres(["pgbackrest", f"--stanza={stanza()}", "restore", *kind])
    if result.returncode:
        raise SystemExit("restoring the database from R2 failed")
    return part


def postgres_args() -> list[str]:
    name = stanza()
    return ["postgres",
            "-c", "listen_addresses=*", "-c", "max_connections=400", "-c", "wal_level=replica",
            "-c", "archive_mode=on", "-c", f"archive_command=pgbackrest --stanza={name} archive-push %p",
            "-c", "archive_timeout=60",
            "-c", f"restore_command=pgbackrest --stanza={name} archive-get %f \"%p\"",
            "-c", "hot_standby=on", "-c", "wal_retrieve_retry_interval=5s",
            "-c", "password_encryption=scram-sha-256"]


def start(seed: bool = False) -> int:
    me = os.environ.get("SERVER_ROLE", "")
    if not seed:
        store = LeaseStore(from_environment(), lease_key(), me)
        part = prepare(me, store)
        log("database-start", part=part)
        root = os.geteuid() == 0
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "watch"],
                         user="postgres" if root else None, group="postgres" if root else None,
                         env=os.environ.copy())
    # Seed: archiving starts off (/bin/true) so the long restore does not pile up WAL; seed.py
    # switches archive_command to pgBackRest (a reload) before the stanza and the first backup.
    args = postgres_args() if not seed else ["postgres", "-c", "listen_addresses=*", "-c", "wal_level=replica",
                                             "-c", "archive_mode=on", "-c", "archive_command=/bin/true",
                                             "-c", "password_encryption=scram-sha-256"]
    os.execvp("docker-entrypoint.sh", ["docker-entrypoint.sh", *args])
    return 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "start"
    if command == "watch":
        raise SystemExit(watch())
    if command in ("start", "seed"):
        raise SystemExit(start(seed=command == "seed"))
    raise SystemExit("usage: db_guard.py start | watch | seed")
