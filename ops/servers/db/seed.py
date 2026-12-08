#!/usr/bin/env python3
"""Day-one move: the old encrypted backups into our own Postgres, before server a first starts.

Runs in the restore-to-servers workflow (GitHub Actions, production environment), never on a
server. For one database (main, or za):

  1. refuses if the servers already hold it: a lease in R2, or a pgBackRest backup;
  2. starts the servers' own database image here, in seed mode (no lease, no guard), on
     loopback only, with the production owner password from SERVER_SETTINGS;
  3. restores the newest (or a dated) encrypted dump into it with ops/restore_target.py and all
     of its checks (row counts, Tank's schema twice, row-level security, the tenant tests);
     main also gets the sign-in database (restore-identity) in its own database and role;
  4. takes the first full pgBackRest backup into R2 (encrypted with the passphrase derived from
     BACKUP_AGE_KEY), and checks that R2 lists it.

Server a then finds that backup on its first start, restores it, claims the lease and goes on
from there (db_guard.py); server b restores the same backup as its standby. Qdrant is not
touched here: each server's qdrant-follow fills its Qdrant from the snapshots.

Settings by name only (never printed): SERVER_SETTINGS (POSTGRES_*, ZA_POSTGRES_*,
TRIGGER_SIGNIN_DB_PASSWORD), BACKUP_AGE_KEY, R2_ACCOUNT_ID, R2_ACCESS_KEY_ID_UPLOADS,
R2_SECRET_ACCESS_KEY_UPLOADS (main), R2_ACCESS_KEY_ID_ZENAS, R2_SECRET_ACCESS_KEY_ZENAS (za and
the sign-in backups).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
from passphrase import db_backup_passphrase  # noqa: E402
from r2 import from_environment  # noqa: E402

PORTS = {"main": 55432, "za": 55433}


class SeedError(RuntimeError):
    """Safe to show: names only."""


def parse_settings(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, _, value = line.partition("=")
            values[name.strip()] = value.strip()
    return values


def database(stanza: str, settings: dict[str, str]) -> dict[str, str]:
    prefix = "ZA_" if stanza == "za" else ""
    password = settings.get(f"{prefix}POSTGRES_PASSWORD", "")
    if not password:
        raise SeedError(f"SERVER_SETTINGS has no {prefix}POSTGRES_PASSWORD")
    return {"user": settings.get(f"{prefix}POSTGRES_USER") or "tervory", "password": password,
            "db": settings.get(f"{prefix}POSTGRES_DB") or "tervory"}


def repository(stanza: str, env: dict[str, str]) -> dict[str, str]:
    """The same PGBACKREST_* the servers' compose file gives the database (production)."""
    owner = "ZENAS" if stanza == "za" else "UPLOADS"
    missing = [n for n in ("R2_ACCOUNT_ID", f"R2_ACCESS_KEY_ID_{owner}", f"R2_SECRET_ACCESS_KEY_{owner}",
                           "BACKUP_AGE_KEY") if not env.get(n)]
    if missing:
        raise SeedError("not set: " + ", ".join(missing))
    return {"PGBACKREST_REPO1_S3_ENDPOINT": f"{env['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            "PGBACKREST_REPO1_S3_BUCKET": "tervory-zenas-za" if stanza == "za" else "tervory-uploads",
            "PGBACKREST_REPO1_S3_KEY": env[f"R2_ACCESS_KEY_ID_{owner}"],
            "PGBACKREST_REPO1_S3_KEY_SECRET": env[f"R2_SECRET_ACCESS_KEY_{owner}"],
            "PGBACKREST_REPO1_PATH": f"/servers-db/{stanza}",
            "PGBACKREST_REPO1_CIPHER_PASS": db_backup_passphrase(env["BACKUP_AGE_KEY"])}


def run(args: list[str], *, env: dict[str, str] | None = None, what: str, timeout: float = 6 * 3600) -> str:
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            timeout=timeout)
    if result.returncode:
        raise SeedError(f"{what} failed (exit {result.returncode})")
    return result.stdout


def env_file(path: Path, values: dict[str, str]) -> Path:
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    path.chmod(0o600)
    return path


def backups(image: str, envs: Path, stanza: str) -> list:
    out = subprocess.run(["docker", "run", "--rm", "--env-file", str(envs), "--entrypoint", "pgbackrest", image,
                          f"--stanza={stanza}", "info", "--output=json"], capture_output=True, text=True, timeout=300)
    try:
        info = json.loads(out.stdout or "[]")
        return list((info[0] if info else {}).get("backup") or [])
    except (ValueError, IndexError, AttributeError):
        return []


def seed(stanza: str, backup: str, image: str, identity_file: Path, work: Path) -> dict:
    env = dict(os.environ)
    settings = parse_settings(env.get("SERVER_SETTINGS", ""))
    db = database(stanza, settings)
    repo = repository(stanza, env)
    # 1. Never over the servers' own database.
    bucket = from_environment(repo)
    if bucket.get(f"servers-db/{stanza}-lease.json") is not None:
        raise SeedError(f"the servers already hold the {stanza} database (its lease is in R2); nothing was written")
    envs = env_file(work / f"{stanza}.env", {
        **repo, "DB_STANZA": stanza, "POSTGRES_USER": db["user"], "POSTGRES_PASSWORD": db["password"],
        "POSTGRES_DB": db["db"], "PGBACKREST_PG1_PATH": "/var/lib/postgresql/data/pgdata",
        "PGBACKREST_PG1_USER": db["user"], "PGBACKREST_PG1_DATABASE": db["db"]})
    if backups(image, envs, stanza):
        raise SeedError(f"R2 already holds a backup of the {stanza} database; nothing was written")
    # 2. The servers' own image, seed mode, loopback only.
    name = f"seed-{stanza}-{secrets.token_hex(4)}"
    port = PORTS[stanza]
    run(["docker", "run", "-d", "--name", name, "--user", "999:999", "--shm-size", "1g", "--env-file", str(envs),
         "-p", f"127.0.0.1:{port}:5432", image, "seed"], what="starting the database")
    try:
        for _ in range(120):
            if subprocess.run(["docker", "exec", name, "pg_isready", "-q", "-h", "/var/run/postgresql"]).returncode == 0:
                break
            time.sleep(2)
        else:
            raise SeedError("the database did not start")
        time.sleep(3)  # the official entrypoint restarts Postgres once after initdb
        url = f"postgresql://{quote(db['user'], safe='')}:{quote(db['password'], safe='')}@127.0.0.1:{port}/{quote(db['db'], safe='')}"
        restore_env = {**env, "TARGET_DATABASE_URL": url, "TANK_REGION": "za" if stanza == "za" else "us-east"}
        if stanza == "za":
            restore_env["R2_BUCKET_ZENAS_ZA"] = "tervory-zenas-za"
            restore_env["AGENT_NAME"] = "zenas"
            for n in ("R2_ACCESS_KEY_ID_UPLOADS", "R2_SECRET_ACCESS_KEY_UPLOADS"):
                restore_env.pop(n, None)
        else:
            for n in ("R2_ACCESS_KEY_ID_ZENAS", "R2_SECRET_ACCESS_KEY_ZENAS"):
                restore_env.pop(n, None)
        # 3. The proven restore, with every check.
        run([sys.executable, str(ROOT / "ops/restore_target.py"), "restore", "--backup", backup,
             "--target-name", f"servers-{stanza}", "--identity-file", str(identity_file), "--skip-qdrant"],
            env=restore_env, what=f"restoring the {stanza} database")
        report = {"stanza": stanza, "restored": True}
        if stanza == "main":
            report["identity"] = seed_identity(name, db, settings, env, backup, identity_file, port)
        # 4. The first backup into R2: the servers start from it. A stanza left by an earlier
        #    attempt that never finished a backup (checked above) is cleared first.
        psql(name, db, f"alter system set archive_command = 'pgbackrest --stanza={stanza} archive-push %p'")
        psql(name, db, "select pg_reload_conf()")
        for step in (["stop"], ["stanza-delete", "--force"], ["start"]):
            subprocess.run(["docker", "exec", name, "pgbackrest", f"--stanza={stanza}", *step], capture_output=True)
        run(["docker", "exec", name, "pgbackrest", f"--stanza={stanza}", "stanza-create"], what="creating the stanza")
        run(["docker", "exec", name, "pgbackrest", f"--stanza={stanza}", "backup", "--type=full"],
            what="the first full backup")
        listed = backups(image, envs, stanza)
        if not listed:
            raise SeedError("R2 does not list the new backup")
        report["backup"] = listed[-1].get("label")
        return report
    finally:
        subprocess.run(["docker", "rm", "-fv", name], capture_output=True)


def psql(name: str, db: dict[str, str], statement: str, *, what: str = "a database setting") -> None:
    """One statement over the container's socket; the statement travels on stdin, never argv."""
    result = subprocess.run(["docker", "exec", "-i", name, "psql", "-XAtq", "-h", "/var/run/postgresql",
                             "-U", db["user"], "-d", db["db"], "-v", "ON_ERROR_STOP=1"],
                            input=statement, capture_output=True, text=True)
    if result.returncode:
        raise SeedError(f"{what} failed")


def seed_identity(name: str, db: dict[str, str], settings: dict[str, str], env: dict[str, str], backup: str,
                  identity_file: Path, port: int) -> bool:
    """The sign-in database: its own database and owner role, as the servers' config names them."""
    password = settings.get("TRIGGER_SIGNIN_DB_PASSWORD", "")
    if not password:
        raise SeedError("SERVER_SETTINGS has no TRIGGER_SIGNIN_DB_PASSWORD")
    database = settings.get("TRIGGER_SIGNIN_DATABASE") or "zitadel"
    user = settings.get("TRIGGER_SIGNIN_DB_USER") or "zitadel"
    if not database.isidentifier() or not user.isidentifier():
        raise SeedError("TRIGGER_SIGNIN_DATABASE and TRIGGER_SIGNIN_DB_USER must be plain names")
    literal = password.replace("'", "''")
    psql(name, db, f"create role {user} login password '{literal}'", what="creating the sign-in role")
    psql(name, db, f"create database {database} owner {user}", what="creating the sign-in database")
    identity_url = f"postgresql://{user}:{quote(password, safe='')}@127.0.0.1:{port}/{database}"
    main_url = f"postgresql://{quote(db['user'], safe='')}:{quote(db['password'], safe='')}@127.0.0.1:{port}/{db['db']}"
    run([sys.executable, str(ROOT / "ops/restore_target.py"), "restore-identity", "--backup", backup,
         "--identity-file", str(identity_file)],
        env={**{k: v for k, v in env.items() if k not in ("R2_ACCESS_KEY_ID_UPLOADS", "R2_SECRET_ACCESS_KEY_UPLOADS")},
             "TANK_REGION": "us-east", "IDENTITY_TARGET_DATABASE_URL": identity_url, "TARGET_DATABASE_URL": main_url},
        what="restoring the sign-in database")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stanza", choices=["main", "za"], required=True)
    parser.add_argument("--backup", default="latest")
    parser.add_argument("--image", required=True)
    parser.add_argument("--identity-file", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = seed(args.stanza, args.backup, args.image, args.identity_file, args.work)
    except Exception as exc:  # names only reach the log
        reason = str(exc) if isinstance(exc, SeedError) else "unexpected " + type(exc).__name__
        print(json.dumps({"stanza": args.stanza, "error": reason}))
        return 1
    print(json.dumps(report))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as out:
            out.write(f"## Day-one move: {args.stanza}\n\nRestored, checked and backed up to R2 "
                      f"(backup {report.get('backup')}). Server a starts from it.\n\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
