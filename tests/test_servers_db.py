"""Tervory's own Postgres on servers a and b (ops/servers/db): the lease, takeover and fencing.

No database, no network: an in-memory bucket with R2's conditional-write rules (412 on a failed
If-Match / If-None-Match) and a fake Postgres. The real thing (pgBackRest against a local S3,
two Postgres containers, a takeover and a rejoin) runs in .github/workflows/servers-db.yml.
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "ops/servers/db"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(DB))
r2 = _load("r2", DB / "r2.py")
guard_mod = _load("db_guard", DB / "db_guard.py")
Lease, LeaseStore, Guard = guard_mod.Lease, guard_mod.LeaseStore, guard_mod.Guard


class FakeBucket:
    """R2's rules for one object: ETags change on every write; conditions fail with 412."""
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.down = False
        self._etags = itertools.count(1)

    def get(self, key):
        if self.down:
            raise r2.R2Error("unreachable")
        found = self.objects.get(key)
        return None if found is None else r2.Response(200, found[0], found[1])

    def put(self, key, body, *, if_match="", if_none_match=False):
        if self.down:
            raise r2.R2Error("unreachable")
        current = self.objects.get(key)
        if if_none_match and current is not None:
            raise r2.PreconditionFailed(key)
        if if_match and (current is None or current[1] != if_match):
            raise r2.PreconditionFailed(key)
        etag = f'"{next(self._etags)}"'
        self.objects[key] = (body, etag)
        return etag


class FakeDb:
    def __init__(self, recovering: bool, standby: bool | None = None) -> None:
        self.recovering, self.standby = recovering, recovering if standby is None else standby
        self.running, self.ro = True, False
        self.promoted = self.stopped = 0
        self.fulls: list[float] = []
        self.stanza = False

    def up(self): return self.running
    def in_recovery(self): return self.recovering
    def standby_mode(self): return self.standby
    def lsn(self): return "0/3000000"
    def replay_lag_bytes(self, lsn): return 0
    def read_only(self): return self.ro
    def set_read_only(self, on): self.ro = on
    def ensure_stanza(self): self.stanza = True
    def newest_full(self): return max(self.fulls) if self.fulls else None
    def full_backup(self): self.fulls.append(0.0)

    def promote(self):
        self.promoted += 1
        self.recovering = self.standby = False

    def stop(self):
        self.stopped += 1
        self.running = False


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(guard_mod, "log", lambda *a, **k: None)
    bucket, clock = FakeBucket(), Clock()

    def make(role: str, db: FakeDb) -> Guard:
        return Guard(LeaseStore(bucket, "servers-db/main-lease.json", role, clock), db, clock)
    return bucket, clock, make


def lease_of(bucket) -> dict:
    return json.loads(bucket.objects["servers-db/main-lease.json"][0])


def test_server_a_claims_the_first_lease_and_b_waits_as_standby(world):
    bucket, clock, make = world
    b = make("b", FakeDb(recovering=True))
    b.tick()
    assert "servers-db/main-lease.json" not in bucket.objects, "b never writes a lease nobody holds"
    a = make("a", FakeDb(recovering=False))
    a.tick()
    assert lease_of(bucket)["owner"] == "a" and lease_of(bucket)["epoch"] == 1
    assert a.primary and a.db.stanza and a.db.fulls, "a new primary takes its first full backup at once"
    b.tick()
    assert not b.primary and b.db.promoted == 0


def test_the_primary_renews_and_the_standby_does_not_take_a_live_lease(world):
    bucket, clock, make = world
    a, b = make("a", FakeDb(False)), make("b", FakeDb(True))
    for _ in range(40):
        a.tick()
        b.tick()
        clock.now += 15
    assert lease_of(bucket)["owner"] == "a" and b.db.promoted == 0


def test_takeover_only_after_expiry_plus_skew_and_the_old_primary_fenced_first(world):
    bucket, clock, make = world
    a, b = make("a", FakeDb(False)), make("b", FakeDb(True))
    a.tick()
    b.tick()
    # Server a loses R2 (or dies): it renews no more.
    bucket_down_for_a = True
    real_put, real_get = bucket.put, bucket.get

    def a_cannot_reach(*args, **kwargs):
        raise r2.R2Error("unreachable")

    a.store.bucket = type("Down", (), {"get": a_cannot_reach, "put": a_cannot_reach})()
    fenced_at = takeover_at = None
    for _ in range(60):
        clock.now += 15
        a.tick()
        b.tick()
        if a.fenced and fenced_at is None:
            fenced_at = clock.now
        if b.db.promoted and takeover_at is None:
            takeover_at = clock.now
    assert bucket_down_for_a and fenced_at and takeover_at
    assert a.db.ro, "the cut-off primary turned read-only"
    assert takeover_at - fenced_at >= 180, "three minutes between fencing and the other side's promotion"
    assert lease_of(bucket)["owner"] == "b" and lease_of(bucket)["epoch"] == 2
    assert not a.primary and b.primary


def test_old_primary_stops_when_it_sees_the_lease_was_taken(world):
    bucket, clock, make = world
    a, b = make("a", FakeDb(False)), make("b", FakeDb(True))
    a.tick()
    held = a.held
    # b took over while a was frozen (paused VM, long GC): a's next renewal must fail.
    clock.now += guard_mod.LEASE_S + guard_mod.SKEW_S + 1
    b.tick()
    assert lease_of(bucket)["owner"] == "b"
    a.held = held
    a.tick()
    assert a.db.stopped == 1 and not a.primary


def test_a_writable_database_without_the_lease_is_stopped(world):
    bucket, clock, make = world
    b = make("b", FakeDb(False))  # came back writable after losing the lease
    a = make("a", FakeDb(False))
    a.tick()
    b.tick()
    assert b.db.stopped == 1


def test_a_restore_still_replaying_is_not_promoted_early(world):
    bucket, clock, make = world
    a = make("a", FakeDb(recovering=True, standby=False))  # restore from R2, recovery.signal
    a.tick()
    assert a.db.promoted == 0 and lease_of(bucket)["owner"] == "a"


def test_the_lease_holder_that_restarted_as_standby_promotes(world):
    bucket, clock, make = world
    b = make("b", FakeDb(True))
    a = make("a", FakeDb(False))
    a.tick()
    clock.now += guard_mod.LEASE_S + guard_mod.SKEW_S + 1
    b.tick()
    b2 = make("b", FakeDb(recovering=True, standby=True))  # crashed between lease and promote
    b2.tick()
    assert b2.db.promoted == 1


def test_fence_lifts_when_r2_answers_again(world):
    bucket, clock, make = world
    a = make("a", FakeDb(False))
    a.tick()
    bucket.down = True
    for _ in range(10):
        clock.now += 15
        a.tick()
    assert a.fenced and a.db.ro
    bucket.down = False
    clock.now += 15
    a.tick()
    assert not a.fenced and not a.db.ro and a.primary


def test_nightly_full_backup_once_a_day_at_two(world, monkeypatch):
    bucket, clock, make = world
    db = FakeDb(False)
    db.fulls = [clock.now - 3600]
    a = make("a", db)
    a.tick()
    assert len(db.fulls) == 1, "a fresh backup is not repeated"
    import time as _time
    day = 86400
    start = (int(clock.now) // day + 2) * day + 2 * 3600  # 02:00 UTC, over 20 hours later
    clock.now = start
    db.full_backup = lambda: db.fulls.append(clock.now)
    a.tick()
    a.tick()
    assert len(db.fulls) == 2 and _time.gmtime(db.fulls[-1]).tm_hour == 2


def test_lease_key_sits_beside_the_repository():
    assert guard_mod.lease_key({"PGBACKREST_REPO1_PATH": "/servers-db/main"}) == "servers-db/main-lease.json"
    with pytest.raises(SystemExit):
        guard_mod.lease_key({})


def test_r2_signing_is_sigv4_and_sends_the_conditions():
    import datetime as dt
    sent = {}

    def send(method, scheme, path, headers, body):
        sent.update(method=method, path=path, headers=headers, body=body)
        return r2.Response(200, b"", '"e1"')

    bucket = r2.Bucket("https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com", "tervory-uploads",
                       "AKID", "SECRET", send=send,
                       clock=lambda: dt.datetime(2026, 12, 8, 12, 0, tzinfo=dt.timezone.utc))
    assert bucket.put("servers-db/main-lease.json", b"{}", if_match='"e0"') == '"e1"'
    headers = sent["headers"]
    assert sent["path"] == "/tervory-uploads/servers-db/main-lease.json"
    assert headers["if-match"] == '"e0"' and headers["x-amz-date"] == "20261208T120000Z"
    assert headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKID/20261208/auto/s3/aws4_request")
    assert "SECRET" not in json.dumps(headers)
    with pytest.raises(r2.R2Error):
        r2.Bucket("http://example.com", "b", "k", "s")


def test_r2_412_is_precondition_failed():
    bucket = r2.Bucket("https://x.r2.cloudflarestorage.com", "b", "k", "s",
                       send=lambda *a: r2.Response(412, b"", ""))
    with pytest.raises(r2.PreconditionFailed):
        bucket.put("k", b"{}", if_none_match=True)


def test_bucket_comes_from_pgbackrest_settings():
    bucket = r2.from_environment({"PGBACKREST_REPO1_S3_ENDPOINT": "acct.r2.cloudflarestorage.com",
                                  "PGBACKREST_REPO1_S3_BUCKET": "tervory-uploads",
                                  "PGBACKREST_REPO1_S3_KEY": "k", "PGBACKREST_REPO1_S3_KEY_SECRET": "s"})
    assert bucket.host == "acct.r2.cloudflarestorage.com" and bucket.bucket == "tervory-uploads"
    with pytest.raises(r2.R2Error):
        r2.from_environment({})


def test_postgres_archives_to_r2_every_minute_and_standby_reads_it(monkeypatch):
    monkeypatch.setenv("DB_STANZA", "main")
    args = " ".join(guard_mod.postgres_args())
    assert "archive_command=pgbackrest --stanza=main archive-push %p" in args
    assert "archive_timeout=60" in args and "hot_standby=on" in args
    assert 'restore_command=pgbackrest --stanza=main archive-get %f "%p"' in args


# ---------- day-one move (seed.py) ----------

def _seed():
    import importlib.util
    spec = importlib.util.spec_from_file_location("servers_db_seed", ROOT / "ops/servers/db/seed.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seed_uses_the_servers_repository_and_owner_passwords():
    seed = _seed()
    env = {"R2_ACCOUNT_ID": "acct", "R2_ACCESS_KEY_ID_ZENAS": "kz", "R2_SECRET_ACCESS_KEY_ZENAS": "sz",
           "R2_ACCESS_KEY_ID_UPLOADS": "ku", "R2_SECRET_ACCESS_KEY_UPLOADS": "su", "BACKUP_AGE_KEY": "AGE-SECRET-KEY-1X"}
    za = seed.repository("za", env)
    assert za["PGBACKREST_REPO1_S3_BUCKET"] == "tervory-zenas-za" and za["PGBACKREST_REPO1_S3_KEY"] == "kz"
    assert za["PGBACKREST_REPO1_PATH"] == "/servers-db/za"
    main = seed.repository("main", env)
    assert main["PGBACKREST_REPO1_S3_BUCKET"] == "tervory-uploads" and main["PGBACKREST_REPO1_S3_KEY"] == "ku"
    assert main["PGBACKREST_REPO1_S3_ENDPOINT"] == "acct.r2.cloudflarestorage.com"
    assert main["PGBACKREST_REPO1_CIPHER_PASS"] == za["PGBACKREST_REPO1_CIPHER_PASS"] != ""
    settings = seed.parse_settings("POSTGRES_PASSWORD=p1\n# c\nZA_POSTGRES_PASSWORD=p2\n")
    assert seed.database("main", settings)["password"] == "p1"
    assert seed.database("za", settings) == {"user": "tervory", "password": "p2", "db": "tervory"}
    with pytest.raises(seed.SeedError):
        seed.database("za", {})
    with pytest.raises(seed.SeedError, match="BACKUP_AGE_KEY"):
        seed.repository("main", {k: v for k, v in env.items() if k != "BACKUP_AGE_KEY"})


def test_seed_never_writes_over_the_servers_database(monkeypatch, tmp_path):
    seed = _seed()
    monkeypatch.setenv("SERVER_SETTINGS", "POSTGRES_PASSWORD=p1\n")
    for name, value in {"R2_ACCOUNT_ID": "acct", "R2_ACCESS_KEY_ID_UPLOADS": "ku",
                        "R2_SECRET_ACCESS_KEY_UPLOADS": "su", "BACKUP_AGE_KEY": "AGE-SECRET-KEY-1X"}.items():
        monkeypatch.setenv(name, value)
    asked = []

    class Held:
        def get(self, key):
            asked.append(key)
            return object()

    monkeypatch.setattr(seed, "from_environment", lambda env: Held())
    monkeypatch.setattr(seed.subprocess, "run", lambda *a, **k: pytest.fail("nothing may run"))
    with pytest.raises(seed.SeedError, match="already hold"):
        seed.seed("main", "latest", "img", tmp_path / "key", tmp_path)
    assert asked == ["servers-db/main-lease.json"]
