"""The database drill: our own Postgres, its backups, its standby, a takeover and a rejoin, for real.

Runs only with SERVERS_DB_DRILL=1 (.github/workflows/servers-db.yml), with Docker and the image
built from ops/servers/db as tervory-db:drill. Cloudflare R2 is stood in for by an S3 server with
the same rules (versitygw: TLS, path-style, conditional writes answered 412). Nothing here
touches R2, a server or any setting of the production environment.

  1. server a starts on an empty bucket: new database, claims the lease, first full backup
  2. rows written on a reach R2 (WAL) and server b, restored from R2 as the standby, sees them
  3. server a stops: b takes over after the lease expires, has every row, accepts writes
  4. server a starts again: it moves its old copy aside, rejoins from R2 as the standby and
     follows b, including the rows written after the takeover
  5. a third, empty server restored from R2 alone (no lease) has every row: the backups restore
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("SERVERS_DB_DRILL") != "1",
                                reason="the database drill runs in .github/workflows/servers-db.yml")

IMAGE = os.environ.get("SERVERS_DB_IMAGE", "tervory-db:drill")
S3_IMAGE = "versity/versitygw:v1.9.0@sha256:eb7f786fcd91e72194e48fcf1ac16302d686bf8e3a71434bdbc067a6efd3fdc7"
KEY, SECRET, BUCKET = "drill-key", "drill-secret-" + uuid.uuid4().hex, "tervory-uploads"
PASSWORD = "drill-" + uuid.uuid4().hex


def docker(*args: str, check: bool = True, timeout: float = 600) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {result.stderr[-800:]}")
    return result.stdout.strip()


def wait(what: str, test, timeout: float = 300, every: float = 2):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            value = test()
            if value:
                return value
        except RuntimeError as exc:
            last = exc
        time.sleep(every)
    raise AssertionError(f"timed out waiting for {what} ({last})")


class Drill:
    def __init__(self, folder: Path) -> None:
        self.id = uuid.uuid4().hex[:8]
        self.net = f"db-drill-{self.id}"
        self.s3 = f"s3-{self.id}"
        self.folder = folder
        self.names: list[str] = []

    def start_s3(self) -> None:
        certs = self.folder / "certs"
        (self.folder / "data" / BUCKET).mkdir(parents=True)
        certs.mkdir()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", f"/CN={self.s3}", "-addext", f"subjectAltName=DNS:{self.s3}",
                        "-keyout", str(certs / "key.pem"), "-out", str(certs / "cert.pem")],
                       check=True, capture_output=True)
        for f in certs.iterdir():
            f.chmod(0o644)
        (self.folder / "data").chmod(0o777)
        (self.folder / "data" / BUCKET).chmod(0o777)
        docker("network", "create", "--internal", self.net)
        self.names.append(self.s3)
        docker("run", "-d", "--name", self.s3, "--network", self.net,
               "-v", f"{certs}:/certs:ro", "-v", f"{self.folder / 'data'}:/data",
               "-e", f"ROOT_ACCESS_KEY={KEY}", "-e", f"ROOT_SECRET_KEY={SECRET}",
               S3_IMAGE, "--port", ":443", "--cert", "/certs/cert.pem", "--key", "/certs/key.pem",
               "--region", "auto", "posix", "/data")

    def server(self, name: str, role: str, volume: str) -> str:
        container = f"{name}-{self.id}"
        self.names.append(container)
        env = {"SERVER_ROLE": role, "DB_STANZA": "main", "POSTGRES_USER": "tervory", "POSTGRES_DB": "tervory",
               "POSTGRES_PASSWORD": PASSWORD,
               "PGBACKREST_PG1_PATH": "/var/lib/postgresql/data/pgdata", "PGBACKREST_PG1_USER": "tervory",
               "PGBACKREST_PG1_DATABASE": "tervory",
               "PGBACKREST_REPO1_S3_ENDPOINT": self.s3, "PGBACKREST_REPO1_STORAGE_PORT": "443",
               "PGBACKREST_REPO1_STORAGE_CA_FILE": "/certs/cert.pem",
               "PGBACKREST_REPO1_S3_BUCKET": BUCKET, "PGBACKREST_REPO1_S3_KEY": KEY,
               "PGBACKREST_REPO1_S3_KEY_SECRET": SECRET, "PGBACKREST_REPO1_PATH": "/servers-db/main",
               "PGBACKREST_REPO1_CIPHER_PASS": "drill-passphrase-" + self.id,
               # Minutes become seconds so the whole drill fits in a CI job; the order is the same.
               "DB_TICK_S": "2", "DB_LEASE_S": "20", "DB_SKEW_S": "5", "DB_FENCE_S": "8"}
        args = ["run", "-d", "--name", container, "--network", self.net, "--user", "999:999",
                "--shm-size", "256m", "-v", f"{volume}:/var/lib/postgresql/data",
                "-v", f"{self.folder / 'certs'}:/certs:ro"]
        for key, value in env.items():
            args += ["-e", f"{key}={value}"]
        docker(*args, IMAGE)
        return container

    def sql(self, container: str, query: str) -> str:
        return docker("exec", container, "psql", "-XAtq", "-h", "/var/run/postgresql", "-U", "tervory",
                      "-d", "tervory", "-v", "ON_ERROR_STOP=1", "-c", query, timeout=60)

    def role(self, container: str) -> str:
        out = docker("exec", container, "python3", "-c",
                     "import urllib.request,urllib.error,json\n"
                     "try:\n r=urllib.request.urlopen('http://127.0.0.1:8081/role',timeout=3)\n"
                     "except urllib.error.HTTPError as e:\n r=e\n"  # a standby answers 503
                     "except Exception:\n r=None\n"
                     "print(json.load(r)['role'] if r else 'down')", check=False)
        return out

    def logs(self, container: str) -> list[dict]:
        lines = docker("logs", container, check=False) + "\n" + subprocess.run(
            ["docker", "logs", container], capture_output=True, text=True).stderr
        found = []
        for line in lines.splitlines():
            if line.startswith("{"):
                try:
                    found.append(json.loads(line))
                except ValueError:
                    pass
        return found

    def count(self, container: str) -> int:
        return int(self.sql(container, "select count(*) from drill"))

    def cleanup(self) -> None:
        for name in self.names:
            docker("rm", "-fv", name, check=False)
        docker("network", "rm", self.net, check=False)
        for volume in (f"a-{self.id}", f"b-{self.id}", f"c-{self.id}"):
            docker("volume", "rm", "-f", volume, check=False)


@pytest.fixture
def drill(tmp_path):
    box = Drill(tmp_path)
    try:
        box.start_s3()
        yield box
    finally:
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            for name in box.names[1:]:
                state = docker("inspect", "-f", "{{.State.Status}} exit={{.State.ExitCode}}", name, check=False)
                raw = subprocess.run(["docker", "logs", "--tail", "60", name], capture_output=True, text=True)
                print(f"--- {name} ({state})\n{raw.stdout}{raw.stderr}")
        box.cleanup()


def test_backup_standby_takeover_rejoin_and_restore(drill):
    a = drill.server("a", "a", f"a-{drill.id}")
    wait("server a to be primary", lambda: drill.role(a) == "primary", timeout=180)
    wait("server a's first full backup", lambda: any(e.get("kind") == "database-backup" and e.get("ok")
                                                     for e in drill.logs(a)), timeout=300)
    drill.sql(a, "create table drill (id int primary key, note text)")
    drill.sql(a, "insert into drill select g, 'before standby' from generate_series(1, 1000) g")
    drill.sql(a, "select pg_switch_wal()")

    b = drill.server("b", "b", f"b-{drill.id}")
    wait("server b restored as standby with a's rows",
         lambda: drill.sql(b, "select pg_is_in_recovery()") == "t" and drill.count(b) == 1000, timeout=300)
    assert drill.role(b) == "standby"

    drill.sql(a, "insert into drill select g, 'shipped through R2' from generate_series(1001, 1500) g")
    drill.sql(a, "select pg_switch_wal()")
    wait("server b to replay a's newest WAL from R2", lambda: drill.count(b) == 1500, timeout=180)

    # Server a goes away. b waits for the lease to expire (plus skew), then takes over.
    docker("stop", "-t", "5", a)
    wait("server b to take over", lambda: drill.role(b) == "primary", timeout=180)
    assert drill.sql(b, "select pg_is_in_recovery()") == "f"
    assert drill.count(b) == 1500, "nothing archived before the takeover was lost"
    assert any(e.get("kind") == "database-takeover" for e in drill.logs(b))
    drill.sql(b, "insert into drill select g, 'after takeover' from generate_series(1501, 1600) g")
    drill.sql(b, "select pg_switch_wal()")

    # Server a comes back with its old copy: it must not write, and it rejoins behind b.
    docker("start", a)
    wait("server a to rejoin as standby and follow b",
         lambda: drill.sql(a, "select pg_is_in_recovery()") == "t" and drill.count(a) == 1600, timeout=400)
    assert drill.role(a) == "standby" and drill.role(b) == "primary"
    assert any(e.get("event") == "rejoin" for e in drill.logs(a))
    with pytest.raises(RuntimeError):
        drill.sql(a, "insert into drill values (9999, 'must be refused on the standby')")

    # A rebuilt server, from R2 alone: the backups restore.
    c = drill.server("c", "a", f"c-{drill.id}")
    wait("a rebuilt server restored from R2", lambda: drill.sql(c, "select count(*) from drill") == "1600",
         timeout=400)
    assert drill.sql(c, "select pg_is_in_recovery()") == "t", "lease held by b: the rebuilt server is a standby"
