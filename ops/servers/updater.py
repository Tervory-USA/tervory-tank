#!/usr/bin/env python3
"""tervory-updater: pull-based deploys on each server (founder, 25 Nov 2026).

No Coolify and no SSH from GitHub. Every minute (systemd timer) this asks GHCR for the
release this server should run, the tag <RELEASE_REPO>:server-<SERVER_ROLE>. The founder-
approved release workflow moves that tag; nothing else can make a server change, because
every release is signed with a key that lives only in the GitHub production environment.

  check      pull the release tag; apply it when it is new, signed and not known to have failed
  rollback   apply the previous release kept on this server (break-glass, no GitHub needed)
  status     print the state file

Apply, in order (nothing on the server changes until step 4):
  1. extract the release (docker create + docker cp), verify the signature over release.json
     (ssh-keygen -Y verify against /etc/tervory/release-signers) and the sha256 of every file
     it lists, and that every image is a digest-pinned image from an allowed registry;
  2. decrypt this server's settings (age, the identity never leaves the server) into /run;
  3. docker compose config, then pull every image of the release; a failure stops here;
  4. one-shot jobs first, then every service whose rendered definition changed, one at a
     time in dependency order, each with `up -d --no-deps --wait` (waits for healthy);
  5. if any service fails to become healthy, every service already moved goes back to the
     previous release in reverse order, and the release is recorded as failed (not retried);
  6. on success current/previous move on, services the release no longer has are removed.

The release image digest is the unit: a failed digest is never applied again; a new
release (or a rollback tag) is a new digest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

PROJECT = "tervory"
COMPOSE_FILE = "files/ops/servers/docker-compose.production.yml"
# The GPU server (role gpu) runs its own compose file from the same signed release.
COMPOSE_FILES = {"a": COMPOSE_FILE, "b": COMPOSE_FILE, "gpu": "files/ops/servers/docker-compose.gpu.yml"}
SIGNER = "tervory-release"
NAMESPACE = "tervory-release"
IMAGE_RULES = (
    re.compile(r"ghcr\.io/tervory-ai/tervory-tank/[a-z0-9][a-z0-9-]*:[0-9a-f]{40}@sha256:[0-9a-f]{64}"),
    # A product moved to its own repo (release.py, ops/servers/products-lock.json).
    re.compile(r"ghcr\.io/tervory-ai/(?!tervory-tank:)[a-z0-9][a-z0-9-]*:[0-9a-f]{40}@sha256:[0-9a-f]{64}"),
    re.compile(r"docker\.io/cloudflare/cloudflared:[0-9][0-9.]*@sha256:[0-9a-f]{64}"),
    re.compile(r"docker\.io/vllm/vllm-openai:v[0-9][0-9.]*@sha256:[0-9a-f]{64}"),
    re.compile(r"docker\.io/grafana/alloy:v[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}"),
)
SHA = re.compile(r"[0-9a-f]{40}")
ROLE = re.compile(r"[ab]|gpu")
WAIT_S = 300


class ReleaseError(RuntimeError):
    pass


@dataclass
class Paths:
    etc: Path = Path("/etc/tervory")
    state_dir: Path = Path("/var/lib/tervory")
    run_dir: Path = Path("/run/tervory")

    @property
    def releases(self) -> Path:
        return self.state_dir / "releases"

    @property
    def state(self) -> Path:
        return self.state_dir / "state.json"


class Runner:
    """Every external command goes through here (tests replace it with a fake)."""

    def run(self, args: list[str], *, input_bytes: bytes | None = None, check: bool = True,
            capture: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run(args, input=input_bytes, capture_output=capture)
        if check and result.returncode != 0:
            tail = (result.stderr or b"").decode(errors="replace").strip().splitlines()[-3:]
            raise ReleaseError(f"{args[0]} {args[1] if len(args) > 1 else ''} failed: {' | '.join(tail)}")
        return result


def log(message: str) -> None:
    print(message, flush=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


@dataclass
class State:
    current: str = ""          # release directory name (the release image digest, hex)
    previous: str = ""
    failed: list[str] = field(default_factory=list)
    status: str = "new"
    detail: str = ""
    at: float = 0.0
    rollbacks: int = 0         # read by tervory-metrics (monitoring): a rollback alerts the founder
    rolled_back_at: float = 0.0

    @classmethod
    def load(cls, path: Path) -> "State":
        if not path.exists():
            return cls()
        data = json.loads(path.read_text())
        return cls(**{k: data.get(k, getattr(cls(), k)) for k in cls.__dataclass_fields__})

    def save(self, path: Path) -> None:
        self.at = time.time()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.__dict__, indent=2, sort_keys=True))
        tmp.replace(path)


class Updater:
    def __init__(self, paths: Paths, runner: Runner, *, role: str, release_repo: str, wait_s: int = WAIT_S) -> None:
        if not ROLE.fullmatch(role):
            raise ReleaseError("SERVER_ROLE must be a, b or gpu")
        if not re.fullmatch(r"ghcr\.io/tervory-ai/tervory-tank/servers-release", release_repo):
            raise ReleaseError("RELEASE_REPO must be ghcr.io/tervory-ai/tervory-tank/servers-release")
        self.paths, self.runner, self.role, self.repo, self.wait_s = paths, runner, role, release_repo, wait_s
        self.compose_file = COMPOSE_FILES[role]

    # ------------------------------------------------------------ fetch and verify
    def fetch(self) -> tuple[str, Path]:
        """Pull the tag for this server; return (digest hex, extracted release dir)."""
        ref = f"{self.repo}:server-{self.role}"
        self.runner.run(["docker", "pull", "--quiet", ref])
        out = self.runner.run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", ref])
        digests = [d for d in json.loads(out.stdout or b"[]") if d.startswith(self.repo + "@sha256:")]
        if not digests:
            raise ReleaseError("the release image has no registry digest")
        digest = digests[0].rsplit("@sha256:", 1)[1]
        target = self.paths.releases / digest
        if not (target / "release.json").exists():
            staging = self.paths.releases / f".{digest}.partial"
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True)
            container = self.runner.run(["docker", "create", f"{self.repo}@sha256:{digest}", "/none"]).stdout.decode().strip()
            try:
                self.runner.run(["docker", "cp", f"{container}:/release/.", str(staging)])
            finally:
                self.runner.run(["docker", "rm", "-f", container], check=False)
            staging.replace(target)
        return digest, target

    def verify(self, release: Path) -> dict:
        manifest_path, signature = release / "release.json", release / "release.json.sig"
        if not signature.exists():
            raise ReleaseError("release is not signed")
        signers = self.paths.etc / "release-signers"
        self.runner.run(["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", SIGNER, "-n", NAMESPACE,
                         "-s", str(signature)], input_bytes=manifest_path.read_bytes())
        manifest = json.loads(manifest_path.read_text())
        if manifest.get("schema") != 1 or not SHA.fullmatch(str(manifest.get("sha", ""))):
            raise ReleaseError("release manifest has the wrong shape")
        listed = manifest.get("files") or {}
        for rel, digest in listed.items():
            path = (release / rel).resolve()
            if release.resolve() not in path.parents or not path.is_file() or sha256(path) != digest:
                raise ReleaseError(f"release file does not match its signed hash: {rel}")
        present = {str(p.relative_to(release)) for p in release.rglob("*") if p.is_file()}
        extra = present - set(listed) - {"release.json", "release.json.sig"}
        if extra:
            raise ReleaseError(f"release has unsigned files: {', '.join(sorted(extra))}")
        images = manifest.get("images") or {}
        for name, ref in images.items():
            if not re.fullmatch(r"IMAGE_[A-Z0-9_]+", name) or not any(r.fullmatch(ref) for r in IMAGE_RULES):
                raise ReleaseError(f"release image {name} is not a digest-pinned allowed image")
        if f"settings.{self.role}.age" not in listed:
            raise ReleaseError(f"release has no settings for server {self.role}")
        if self.compose_file not in listed:
            raise ReleaseError(f"release has no compose file for server {self.role}")
        return manifest

    # ------------------------------------------------------------ compose helpers
    def env_file(self, release: Path, manifest: dict) -> Path:
        self.paths.run_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.paths.run_dir, 0o700)
        target = self.paths.run_dir / f"{release.name}.env"
        settings = self.runner.run(["age", "--decrypt", "-i", str(self.paths.etc / "age.key"),
                                    str(release / f"settings.{self.role}.age")]).stdout
        extra = {**manifest["images"], "RELEASE_SHA": manifest["sha"], "SERVER_ROLE": self.role,
                 "COMPOSE_PROFILES": ",".join((manifest.get("profiles") or {}).get(self.role, []))}
        body = settings.rstrip(b"\n") + b"\n" + "".join(f"{k}={v}\n" for k, v in sorted(extra.items())).encode()
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
        return target

    def compose(self, release: Path, env: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return self.runner.run(["docker", "compose", "--project-name", PROJECT, "--env-file", str(env),
                                "--file", str(release / self.compose_file), *args], check=check)

    def services(self, release: Path, env: Path) -> dict[str, dict]:
        rendered = self.compose(release, env, "config", "--format", "json").stdout
        return json.loads(rendered)["services"]

    @staticmethod
    def order(services: dict[str, dict]) -> list[str]:
        """Dependencies first; names break ties so the order is stable."""
        done: list[str] = []
        visiting: set[str] = set()

        def visit(name: str) -> None:
            if name in done or name not in services:
                return
            if name in visiting:
                raise ReleaseError(f"dependency loop at {name}")
            visiting.add(name)
            for dep in sorted(services[name].get("depends_on") or {}):
                visit(dep)
            visiting.discard(name)
            done.append(name)

        for name in sorted(services):
            visit(name)
        return done

    @staticmethod
    def oneshot(definition: dict) -> bool:
        return (definition.get("labels") or {}).get("tervory.oneshot") == "true"

    def bring_up(self, release: Path, env: Path, name: str, definition: dict) -> None:
        if self.oneshot(definition):
            self.compose(release, env, "run", "--rm", "--no-deps", "-T", name)
        else:
            self.compose(release, env, "up", "--detach", "--no-deps", "--wait", "--wait-timeout",
                         str(self.wait_s), name)

    # ------------------------------------------------------------ apply
    def apply(self, digest: str, release: Path, state: State) -> bool:
        manifest = self.verify(release)
        env = self.env_file(release, manifest)
        new = self.services(release, env)
        old: dict[str, dict] = {}
        old_release = self.paths.releases / state.current if state.current else None
        old_env = None
        if old_release and (old_release / "release.json").exists():
            old_manifest = self.verify(old_release)
            old_env = self.env_file(old_release, old_manifest)
            old = self.services(old_release, old_env)
        self.compose(release, env, "pull", "--quiet")
        changed = [n for n in self.order(new) if old.get(n) != new[n] or not self.running(n, new[n])]
        changed.sort(key=lambda n: not self.oneshot(new[n]))  # one-shot jobs first, order kept otherwise
        moved: list[str] = []
        for name in changed:
            log(f"release {manifest['sha'][:12]}: {name}")
            moved.append(name)
            try:
                self.bring_up(release, env, name, new[name])
            except ReleaseError as error:
                log(f"release {manifest['sha'][:12]}: {name} did not become healthy ({error}); rolling back")
                self.restore(moved, old_release, old_env, old)
                state.rollbacks, state.rolled_back_at = state.rollbacks + 1, time.time()
                state.failed = (state.failed + [digest])[-20:]
                state.status, state.detail = "failed", f"{name}: {error}"
                return False
        self.compose(release, env, "up", "--detach", "--remove-orphans", "--no-recreate", "--wait",
                     "--wait-timeout", str(self.wait_s))
        if state.current != digest:
            state.previous, state.current = state.current, digest
        state.status, state.detail = "applied", manifest["sha"]
        self.prune(state)
        return True

    def running(self, name: str, definition: dict) -> bool:
        if self.oneshot(definition):
            return True
        out = self.runner.run(["docker", "ps", "--quiet", "--filter", f"label=com.docker.compose.project={PROJECT}",
                               "--filter", f"label=com.docker.compose.service={name}"], check=False)
        return bool((out.stdout or b"").strip())

    def restore(self, moved: list[str], old_release: Path | None, old_env: Path | None, old: dict) -> None:
        for name in reversed(moved):
            if old_release is None or old_env is None or name not in old:
                if old_release is not None:
                    self.runner.run(["docker", "compose", "--project-name", PROJECT, "rm", "--force", "--stop", name],
                                    check=False)
                continue
            try:
                self.bring_up(old_release, old_env, name, old[name])
            except ReleaseError as error:
                log(f"rollback of {name} also failed: {error}")

    def prune(self, state: State) -> None:
        keep = {state.current, state.previous} - {""}
        for entry in self.paths.releases.iterdir():
            if entry.is_dir() and not entry.name.startswith(".") and entry.name not in keep and entry.name not in state.failed:
                shutil.rmtree(entry, ignore_errors=True)
        for stale in self.paths.run_dir.glob("*.env"):
            if stale.stem not in keep:
                stale.unlink(missing_ok=True)
        self.runner.run(["docker", "image", "prune", "--force"], check=False)

    # ------------------------------------------------------------ commands
    def check(self) -> int:
        state = State.load(self.paths.state)
        try:
            digest, release = self.fetch()
        except ReleaseError as error:
            log(f"no release fetched: {error}")
            return 0 if state.current else 1
        if digest == state.current:
            return 0
        if digest in state.failed:
            return 0
        try:
            ok = self.apply(digest, release, state)
        except ReleaseError as error:
            log(f"release refused: {error}")
            state.failed = (state.failed + [digest])[-20:]
            state.status, state.detail = "refused", str(error)
            ok = False
        state.save(self.paths.state)
        return 0 if ok else 1

    def rollback(self) -> int:
        state = State.load(self.paths.state)
        if not state.previous:
            log("no previous release on this server")
            return 1
        release = self.paths.releases / state.previous
        target = state.previous
        try:
            ok = self.apply(target, release, state)
        except ReleaseError as error:
            log(f"rollback refused: {error}")
            ok = False
        if ok:
            state.rollbacks, state.rolled_back_at = state.rollbacks + 1, time.time()
        state.save(self.paths.state)
        return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["check", "rollback", "status"])
    args = parser.parse_args(argv)
    paths = Paths()
    if args.command == "status":
        print(paths.state.read_text() if paths.state.exists() else "{}")
        return 0
    server = read_env(paths.etc / "server.env")
    updater = Updater(paths, Runner(), role=server.get("SERVER_ROLE", ""),
                      release_repo=server.get("RELEASE_REPO", "ghcr.io/tervory-ai/tervory-tank/servers-release"))
    return updater.check() if args.command == "check" else updater.rollback()


if __name__ == "__main__":
    sys.exit(main())
