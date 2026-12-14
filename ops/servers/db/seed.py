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
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
from passphrase import db_backup_passphrase
from r2 import from_environment

PORTS = {"main": 55432, "za": 55433}
SIGNIN_PORT = 18080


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
    owner_pw = settings.get(f"{prefix}POSTGRES_PASSWORD", "")
    if not owner_pw:
        raise SeedError(f"SERVER_SETTINGS has no {prefix}POSTGRES_PASSWORD")
    return {"user": settings.get(f"{prefix}POSTGRES_USER") or "tervory", "password": owner_pw,
            "db": settings.get(f"{prefix}POSTGRES_DB") or "tervory"}


def repository(stanza: str, env: dict[str, str], repo_path: str = "") -> dict[str, str]:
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
            "PGBACKREST_REPO1_PATH": repo_path or f"/servers-db/{stanza}",
            "PGBACKREST_REPO1_CIPHER_PASS": db_backup_passphrase(env["BACKUP_AGE_KEY"])}


def run(args: list[str], *, env: dict[str, str] | None = None, what: str, timeout: float = 6 * 3600) -> str:
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            timeout=timeout)
    if result.returncode:
        raise SeedError(f"{what} failed (exit {result.returncode})" + reason(result.stdout))
    return result.stdout


def reason(stdout: str) -> str:
    """restore_target.py ends with one JSON line whose error is safe to show (names only)."""
    for line in reversed(stdout.strip().splitlines()):
        try:
            error = json.loads(line).get("error")
        except (ValueError, AttributeError):
            continue
        return f": {str(error)[:400]}" if error else ""
    return ""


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


def mask(settings: dict[str, str]) -> None:
    """One SERVER_SETTINGS blob is masked by GitHub as a whole, not value by value."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for value in settings.values():
            if len(value) >= 6:
                print(f"::add-mask::{value}", flush=True)


def seed(stanza: str, backup: str, image: str, identity_file: Path, work: Path, *, repo_path: str = "",
         check_only: bool = False, signin_image: str = "") -> dict:
    env = dict(os.environ)
    # The same order the release reads them in (release._environment_values): EXTRA, then SERVER_SETTINGS.
    settings = {k: v for k, v in parse_settings(env.get("SERVER_SETTINGS_EXTRA", "")).items() if v}
    settings.update({k: v for k, v in parse_settings(env.get("SERVER_SETTINGS", "")).items() if v})
    mask(settings)
    db = database(stanza, settings)
    repo = repository(stanza, env, repo_path)
    lease = repo["PGBACKREST_REPO1_PATH"].strip("/") + "-lease.json"
    # 1. Never over the servers' own database.
    bucket = from_environment(repo)
    if not check_only and bucket.get(lease) is not None:
        raise SeedError(f"the servers already hold the {stanza} database (its lease is in R2); nothing was written")
    envs = env_file(work / f"{stanza}.env", {
        **repo, "DB_STANZA": stanza, "POSTGRES_USER": db["user"], "POSTGRES_PASSWORD": db["password"],
        "POSTGRES_DB": db["db"], "PGBACKREST_PG1_PATH": "/var/lib/postgresql/data/pgdata",
        "PGBACKREST_PG1_USER": db["user"], "PGBACKREST_PG1_DATABASE": db["db"]})
    if not check_only and backups(image, envs, stanza):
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
        report = {"stanza": stanza, "restored": True, "repo": repo["PGBACKREST_REPO1_PATH"]}
        if stanza == "main":
            report["identity"] = seed_identity(name, db, settings, env, backup, identity_file, port)
            report["tenants"] = tenant_facts(name, db)
            if signin_image:
                report["signin"] = check_signin(name, db, settings, signin_image, port, work)
        if check_only:
            report["check_only"] = True
            return report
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


def psql(name: str, db: dict[str, str], statement: str, *, what: str = "a database setting",
         database: str = "") -> str:
    """One statement over the container's socket; the statement travels on stdin, never argv."""
    result = subprocess.run(["docker", "exec", "-i", name, "psql", "-XAtq", "-h", "/var/run/postgresql",
                             "-U", db["user"], "-d", database or db["db"], "-v", "ON_ERROR_STOP=1"],
                            input=statement, capture_output=True, text=True)
    if result.returncode:
        raise SeedError(f"{what} failed")
    return result.stdout


SIGNIN_FACTS = {
    # The sign-in keeps every change as an event: these read the same whatever its version.
    "domains": "select string_agg(distinct payload->>'domain', ',') from eventstore.events2"
               " where event_type = 'instance.domain.added'",
    "orgs": "select string_agg(distinct payload->>'name', ',') from eventstore.events2"
            " where event_type in ('org.added', 'org.changed') and payload->>'name' is not null",
    "smtp_sender": "select payload->>'senderAddress' from eventstore.events2 where event_type like 'instance.smtp.config%'"
                   " and payload->>'senderAddress' is not null order by created_at desc limit 1",
    "smtp_host": "select payload->>'host' from eventstore.events2 where event_type like 'instance.smtp.config%'"
                 " and payload->>'host' is not null order by created_at desc limit 1",
    "smtp_events": "select count(*) from eventstore.events2 where event_type like 'instance.smtp.config%'",
    "branding_events": "select count(*) from eventstore.events2 where event_type like '%.policy.label.%'",
    "branding_activated": "select count(*) from eventstore.events2 where event_type like '%.policy.label.activated'",
    "logo_events": "select count(*) from eventstore.events2 where event_type like '%.policy.label.logo.added'",
    "humans": "select count(distinct aggregate_id) from eventstore.events2"
              " where event_type in ('user.human.added', 'user.human.registered')",
    "machines": "select count(distinct aggregate_id) from eventstore.events2 where event_type = 'user.machine.added'",
    "zitadel_named_users": "select count(*) from eventstore.events2 where event_type in"
                           " ('user.human.added', 'user.human.registered', 'user.human.profile.changed')"
                           " and (payload->>'displayName' ilike '%zitadel%' or payload->>'firstName' ilike '%zitadel%')",
    "projects": "select string_agg(distinct payload->>'name', ',') from eventstore.events2"
                " where event_type = 'project.added'",
    "last_event": "select max(created_at)::text from eventstore.events2",
}


def tenant_facts(name: str, db: dict[str, str]) -> dict:
    """Tank's tenants in the clone: ids and regions only (the engine proof needs two)."""
    facts = {}
    for key, statement in {
        "count": "select count(*) from tank.tenants",
        "ids": "select string_agg(tenant_id::text || ':' || home_region || ':' || onboarded_by, ',' order by created_at)"
               " from (select * from tank.tenants order by created_at limit 20) t",
        "case_study_clients": "select count(*) from tank.case_study_clients",
    }.items():
        try:
            facts[key] = psql(name, db, statement, what=f"reading {key}").strip()
        except SeedError:
            facts[key] = "unreadable"
    return facts


def signin_get(path: str, token: str = "") -> tuple[int, dict]:
    headers = {"Host": "auth.tervory.com", "X-Forwarded-Proto": "https", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"http://127.0.0.1:{SIGNIN_PORT}{path}", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except (urllib.error.URLError, OSError, ValueError):
        return 0, {}


def check_signin(name: str, db: dict[str, str], settings: dict[str, str], signin_image: str, port: int,
                 work: Path) -> dict:
    """The restored sign-in, read and then started here with the servers' own keys (names only)."""
    database = settings.get("TRIGGER_SIGNIN_DATABASE") or "zitadel"
    facts: dict = {}
    for key, statement in SIGNIN_FACTS.items():
        try:
            facts[key] = psql(name, db, statement, what=f"reading {key}", database=database).strip()
        except SeedError:
            facts[key] = "unreadable"
    signin_env = env_file(work / "signin.env", {
        "ZITADEL_MASTERKEY": settings.get("TRIGGER_SIGNIN_MASTERKEY", ""),
        "ZITADEL_EXTERNALDOMAIN": "auth.tervory.com", "ZITADEL_EXTERNALPORT": "443",
        "ZITADEL_EXTERNALSECURE": "true", "ZITADEL_TLS_ENABLED": "false", "ZITADEL_PORT": str(SIGNIN_PORT),
        "ZITADEL_DATABASE_POSTGRES_HOST": "127.0.0.1", "ZITADEL_DATABASE_POSTGRES_PORT": str(port),
        "ZITADEL_DATABASE_POSTGRES_DATABASE": database,
        "ZITADEL_DATABASE_POSTGRES_USER_USERNAME": settings.get("TRIGGER_SIGNIN_DB_USER") or "zitadel",
        "ZITADEL_DATABASE_POSTGRES_USER_PASSWORD": settings.get("TRIGGER_SIGNIN_DB_PASSWORD", ""),
        "ZITADEL_DATABASE_POSTGRES_USER_SSL_MODE": "disable"})
    if not settings.get("TRIGGER_SIGNIN_MASTERKEY"):
        facts["start"] = "no TRIGGER_SIGNIN_MASTERKEY in SERVER_SETTINGS"
        return facts
    # Setup brings an older sign-in database up to this version (the servers then need no setup).
    setup = subprocess.run(["docker", "run", "--rm", "--network", "host", "--env-file", str(signin_env),
                            signin_image, "setup", "--masterkeyFromEnv"], capture_output=True, text=True,
                           timeout=3600)
    facts["setup"] = "ok" if setup.returncode == 0 else f"failed (exit {setup.returncode})"
    if setup.returncode:
        facts["setup_log"] = [line[:300] for line in setup.stderr.splitlines()[-15:]]
        return facts
    started = f"signin-{secrets.token_hex(4)}"
    run(["docker", "run", "-d", "--name", started, "--network", "host", "--env-file", str(signin_env),
         signin_image, "start", "--masterkeyFromEnv"], what="starting the sign-in")
    try:
        status = 0
        for _ in range(90):
            status, _ = signin_get("/.well-known/openid-configuration")
            if status:
                break
            time.sleep(2)
        facts["discovery"] = status
        if not status:
            logs = subprocess.run(["docker", "logs", "--tail", "15", started], capture_output=True, text=True)
            facts["start_log"] = [line[:300] for line in (logs.stderr or logs.stdout).splitlines()]
            return facts
        token = settings.get("TRIGGER_SIGNIN_LOGIN_TOKEN", "")
        status, me = signin_get("/auth/v1/users/me", token) if token else (0, {})
        facts["login_token"] = status
        facts["login_token_user"] = ((me.get("user") or {}).get("userName") or "") if status == 200 else ""
        status, branding = signin_get("/v2/settings/branding", token) if token else (0, {})
        settings_out = branding.get("settings") or {}
        facts["branding_api"] = status
        facts["branding_primary"] = ((settings_out.get("lightTheme") or {}).get("primaryColor") or "")
        facts["branding_logo"] = bool((settings_out.get("lightTheme") or {}).get("logoUrl"))
        facts["branding_hide_suffix"] = bool(settings_out.get("hideLoginNameSuffix"))
        return facts
    finally:
        subprocess.run(["docker", "rm", "-fv", started], capture_output=True)


def seed_identity(name: str, db: dict[str, str], settings: dict[str, str], env: dict[str, str], backup: str,
                  identity_file: Path, port: int) -> bool:
    """The sign-in database: its own database and owner role, as the servers' config names them."""
    signin_pw = settings.get("TRIGGER_SIGNIN_DB_PASSWORD", "")
    if not signin_pw:
        raise SeedError("SERVER_SETTINGS has no TRIGGER_SIGNIN_DB_PASSWORD")
    database = settings.get("TRIGGER_SIGNIN_DATABASE") or "zitadel"
    user = settings.get("TRIGGER_SIGNIN_DB_USER") or "zitadel"
    if not database.isidentifier() or not user.isidentifier():
        raise SeedError("TRIGGER_SIGNIN_DATABASE and TRIGGER_SIGNIN_DB_USER must be plain names")
    literal = signin_pw.replace("'", "''")
    psql(name, db, f"create role {user} login password '{literal}'", what="creating the sign-in role")
    psql(name, db, f"create database {database} owner {user}", what="creating the sign-in database")
    identity_url = f"postgresql://{user}:{quote(signin_pw, safe='')}@127.0.0.1:{port}/{database}"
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
    parser.add_argument("--repo-path", default="", help="pgBackRest path in R2 (default /servers-db/<stanza>)")
    parser.add_argument("--check-only", action="store_true", help="restore and check here; write nothing to R2")
    parser.add_argument("--signin-image", default="", help="also start the restored sign-in with this image")
    args = parser.parse_args(argv)
    try:
        report = seed(args.stanza, args.backup, args.image, args.identity_file, args.work,
                      repo_path=args.repo_path, check_only=args.check_only, signin_image=args.signin_image)
    except Exception as exc:  # names only reach the log
        reason = str(exc) if isinstance(exc, SeedError) else "unexpected " + type(exc).__name__
        print(json.dumps({"stanza": args.stanza, "error": reason}))
        return 1
    print(json.dumps(report, indent=1))
    if args.check_only:
        return 0
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as out:
            out.write(f"## Day-one move: {args.stanza}\n\nRestored, checked and backed up to R2 "
                      f"(backup {report.get('backup')}). Server a starts from it.\n\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
