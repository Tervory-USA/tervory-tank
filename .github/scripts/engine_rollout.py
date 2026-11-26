#!/usr/bin/env python3
"""Switch the engine settings on in the agreed order, one step at a time, on the two servers.

No Coolify (founder, 25 Nov 2026). The switches live only in ops/servers/engine-switches.json
(ops/servers/release.py reads it into each server's encrypted settings). For each step this
builds a release of the commit both servers already run with that one more switch on, promotes
it to server a, waits for a to report that exact release healthy, then server b, then runs the
live proof against production. A failed release, health check or proof rolls both servers back
to the release before the step (release.py rollback) and stops.

  engine_rollout.py check  --through ROUTER [--stripe-metering]     refuse early, print the commit
  engine_rollout.py run    --through ROUTER [--stripe-metering] --plan P --root DIR
  engine_rollout.py record --reached STEP                            pull request with the step reached

Rules: the order is release.ENGINE_ORDER (tests check it against the engine's own inventory). A
later switch already on while an earlier one is off stops the rollout before anything changes.
ENGINE_STRIPE_METERING_ENABLED is switched only when --through names it and --stripe-metering is
given. Only switches change between the releases, only to true, 1 or false, and no setting value
is ever printed: secrets stay in the environment of the release.py steps, never on a command line.

The step reached is recorded three ways: each release's release.json (the next run reads it from
the registry), Tank's engine status route (engine_switches, read from Tank's own settings) and
a pull request that writes it into ops/servers/engine-switches.json, so git holds every change.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, NamedTuple, Protocol

ROOT = Path(__file__).resolve().parents[2]
RELEASE_PY = ROOT / "ops" / "servers" / "release.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


release = sys.modules.get("servers_release") or _load("servers_release", RELEASE_PY)

ORDER = release.ENGINE_ORDER
STRIPE = release.ENGINE_STRIPE
ONE = set(release.ENGINE_ONE)
ROLES = release.ROLES
short = release.short
on_value = release.engine_on_value
SWITCHES = release.SWITCHES


class Stop(RuntimeError):
    """Refused before anything changed."""


class ReleaseFailed(RuntimeError):
    """A release could not be built or published (nothing was promoted)."""


class RolloutFailed(RuntimeError):
    def __init__(self, report: list[dict], state: dict[str, bool]):
        super().__init__("rollout stopped")
        self.report, self.state = report, state


def step_names(through: str, stripe: bool) -> list[str]:
    name = "ENGINE_" + through.upper() + "_ENABLED"
    if name not in ORDER:
        raise Stop(f"unknown step {through}; steps are " + ", ".join(short(n) for n in ORDER))
    if name == STRIPE and not stripe:
        raise Stop("STRIPE_METERING is switched on only with the explicit stripe-metering input")
    if stripe and name != STRIPE:
        raise Stop("stripe-metering goes only with through=STRIPE_METERING")
    return list(ORDER[:ORDER.index(name) + 1])


class Release(NamedTuple):
    digest: str
    release_id: str


class Servers(Protocol):
    def manifests(self) -> dict[str, dict | None]: ...
    def health(self, role: str): ...
    def release(self, sha: str, switches: dict[str, bool], label: str) -> Release: ...
    def promote(self, role: str, sha: str, rel: Release) -> bool: ...
    def rollback(self, role: str) -> bool: ...
    def settle(self, role: str, sha: str, release_id: str) -> bool: ...


def starting_state(servers: Servers) -> tuple[str, dict[str, bool], str]:
    """(commit, switches, release id) both servers run now; refuses anything else by name."""
    manifests = servers.manifests()
    seen = {}
    for role in ROLES:
        manifest = manifests.get(role)
        if not manifest:
            raise Stop(f"server {role} has no release yet: deploy with server-release first")
        if not isinstance(manifest.get("engine_switches"), dict) or not manifest.get("release_id"):
            raise Stop(f"server {role} runs a release from before engine switches were recorded: "
                       "deploy main with server-release first")
        seen[role] = manifest
    a, b = seen["a"], seen["b"]
    if a["sha"] != b["sha"] or a["release_id"] != b["release_id"]:
        raise Stop("servers a and b run different releases: deploy or roll back with server-release first")
    for role in ROLES:
        health = servers.health(role)
        if not (health.ok and health.sha == a["sha"] and health.release == a["release_id"]):
            raise Stop(f"server {role} does not report its live release healthy (Tank must report the release id): "
                       "deploy main with server-release first")
    state = {name: bool(a["engine_switches"].get(name)) for name in ORDER}
    problem = release.order_error(state)
    if problem:
        raise Stop(f"{problem}. Fix the order before rolling out.")
    return a["sha"], state, a["release_id"]


def rollout(names: list[str], servers: Servers, prove: Callable[[str, str], dict]) -> tuple[list[dict], dict[str, bool]]:
    """Switch on each missing step in order; on a failure roll both servers back and stop."""
    sha, state, before = starting_state(servers)
    todo = [name for name in names if not state[name]]
    report: list[dict] = []
    for name in todo:
        print(f"::notice title=engine rollout::switching on {short(name)}")
        target = {**state, name: True}
        entry = {"step": short(name), "promoted": [], "proof": "-", "reason": ""}
        try:
            rel = servers.release(sha, target, short(name))
        except ReleaseFailed as failed:
            report.append({**entry, "proof": "not run", "reason": str(failed), "kept": False, "rolled_back": []})
            print(f"::error title=engine rollout::{short(name)}: the release was not built; nothing changed")
            raise RolloutFailed(report, state) from None
        failed_role = ""
        for role in ROLES:
            if not servers.promote(role, sha, rel):
                failed_role = role
                break
            entry["promoted"].append(role)
        if failed_role:
            result = {"state": "error", "detail": {"reason": f"server {failed_role} did not report the release healthy"}}
        else:
            result = prove(name, sha)
        entry["proof"] = str(result.get("state"))
        entry["reason"] = str((result.get("detail") or {}).get("reason") or "")
        if not failed_role and result.get("state") == "passed":
            report.append({**entry, "kept": True})
            state, before = target, rel.release_id
            continue
        # Back to the release before this step: a promoted server swaps back to its previous
        # release; a server whose promote failed already had its tag put back, so wait for it.
        rolled_back, restored = [], True
        for role in ROLES:
            if role in entry["promoted"]:
                ok = servers.rollback(role)
            elif role == failed_role:
                ok = servers.settle(role, sha, before)
            else:
                continue
            rolled_back.append(role)
            restored = restored and ok
        report.append({**entry, "kept": False, "rolled_back": rolled_back, "restored": restored})
        print(f"::error title=engine rollout::{short(name)} failed ({entry['proof']}); "
              f"server {' and '.join(rolled_back) or 'none'} rolled back to the release before the step, stopped")
        raise RolloutFailed(report, state)
    return report, state


def table(report: list[dict], state: dict[str, bool]) -> str:
    lines = ["## Engine rollout", "", "| Step | Promoted | Live proof | Kept | Note |", "| --- | --- | --- | --- | --- |"]
    for row in report:
        note = row.get("reason") or ""
        if row.get("rolled_back"):
            note = (note + "; " if note else "") + "rolled back: " + " and ".join(row["rolled_back"])
            if not row.get("restored", True):
                note += " (NOT healthy on the previous release)"
        lines.append(f"| {row['step']} | {' '.join(row['promoted']) or 'none'} | {row['proof']} | "
                     f"{'yes' if row['kept'] else 'no'} | {note} |")
    if not report:
        lines.append("| - | - | - | - | every requested step was already on |")
    lines += ["", f"Step reached: {release.reached(state) or 'none'}."]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the real servers (CI only)

class ReleaseServers:
    """release.py as subprocesses: every secret stays in the environment, never in argv."""

    def __init__(self, *, root: Path, plan: Path, work: Path, run_id: str,
                 run: Callable = subprocess.run, registry=None, manifest_of=None, probe=None) -> None:
        self.root, self.plan, self.work, self.run_id = root, plan, work, run_id
        self._run = run
        self.registry = registry or release.deploy_images.Registry()
        self.manifest_of = manifest_of or release.release_manifest_of
        domain = os.environ.get("SERVER_DOMAIN") or "tervory.com"
        self.probe = probe or (lambda role: release.fetch_health(release.health_url(role, domain)))
        self.timeout_s = int(os.environ.get("SERVER_WAIT_S") or 1500)

    def _release_py(self, *args: str) -> tuple[int, dict[str, str]]:
        with tempfile.NamedTemporaryFile("r", suffix=".out", dir=self.work, delete=False) as out:
            path = out.name
        env = {**os.environ, "GITHUB_OUTPUT": path}
        done = self._run([sys.executable, str(RELEASE_PY), *args], env=env)
        outputs = {}
        for line in Path(path).read_text().splitlines():
            key, _, value = line.partition("=")
            outputs[key] = value
        Path(path).unlink()
        return done.returncode, outputs

    def manifests(self) -> dict[str, dict | None]:
        out: dict[str, dict | None] = {}
        for role in ROLES:
            digest = self.registry.digest(f"{release.RELEASE_REPO}:server-{role}")
            out[role] = self.manifest_of(f"{release.RELEASE_REPO}@{digest}") if digest else None
        return out

    def health(self, role: str):
        return self.probe(role)

    def release(self, sha: str, switches: dict[str, bool], label: str) -> Release:
        tag = label.lower().replace("_", "-")
        switch_path = self.work / f"engine-switches-{tag}.json"
        switch_path.write_text(release.switch_file(switches))
        code, out = self._release_py("bundle", "--plan", str(self.plan), "--out", str(self.work / f"bundle-{tag}"),
                                     "--switches", str(switch_path), "--rollout", "--root", str(self.root))
        if code != 0 or not release.RELEASE_ID.fullmatch(out.get("release_id", "")):
            raise ReleaseFailed("the release bundle step failed")
        release_id = out["release_id"]
        code, published = self._release_py("publish", "--dir", str(self.work / f"bundle-{tag}"),
                                           "--tag", f"{sha}-e{self.run_id}-{tag}")
        if code != 0 or not published.get("digest", "").startswith("sha256:"):
            raise ReleaseFailed("the release image was not published")
        return Release(published["digest"], release_id)

    def promote(self, role: str, sha: str, rel: Release) -> bool:
        code, _ = self._release_py("promote", "--role", role, "--digest", rel.digest, "--sha", sha,
                                   "--release-id", rel.release_id)
        return code == 0

    def rollback(self, role: str) -> bool:
        code, _ = self._release_py("rollback", "--role", role)
        return code == 0

    def settle(self, role: str, sha: str, release_id: str) -> bool:
        return release.wait_for(role, sha, probe=lambda: self.probe(role), timeout_s=self.timeout_s, release=release_id)


def _live_proof():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import engine_live_proof
    return engine_live_proof


def tank_prove() -> Callable[[str, str], dict] | None:
    key = os.environ.get("TANK_API_KEY", "")
    if not key:
        return None
    live = _live_proof()
    call = live.fetch(key)

    def prove(name: str, sha: str) -> dict:
        row = live.run("proof", {"trigger": "rollout", "commit": sha}, call)
        print(live.summary("proof", row))
        return row
    return prove


# ---------------------------------------------------------------- recording the step in git

def state_through(step: str) -> dict[str, bool]:
    """The switch state of a step reached: every step up to it on (the order allows nothing else)."""
    if step == "none":
        return {name: False for name in ORDER}
    name = "ENGINE_" + step + "_ENABLED"
    if name not in ORDER:
        raise Stop(f"unknown step {step}")
    upto = ORDER.index(name)
    return {n: i <= upto for i, n in enumerate(ORDER)}


def record(step: str, github, *, base: str = "main", run_id: str = "", run_url: str = "") -> str:
    """Open a pull request that writes the step reached into the switch file ('' if it already holds it)."""
    state = state_through(step)
    body_text = release.switch_file(state)
    code, ref = github.request("GET", f"/repos/{github.repo}/git/ref/heads/{base}")
    if code != 200:
        raise Stop(f"cannot read {base} (HTTP {code})")
    head = ref["object"]["sha"]
    code, current = github.request("GET", f"/repos/{github.repo}/contents/{SWITCHES}?ref={head}")
    if code == 200:
        import base64
        if base64.b64decode(current.get("content", "")).decode() == body_text:
            return ""
    code, commit = github.request("GET", f"/repos/{github.repo}/git/commits/{head}")
    if code != 200:
        raise Stop(f"cannot read the {base} commit (HTTP {code})")
    code, tree = github.request("POST", f"/repos/{github.repo}/git/trees", {
        "base_tree": commit["tree"]["sha"],
        "tree": [{"path": SWITCHES, "mode": "100644", "type": "blob", "content": body_text}]})
    if code != 201:
        raise Stop(f"cannot write the switch file (HTTP {code})")
    step = release.reached(state) or "none"
    message = f"Engine switches: on through {step} (engine-rollout run {run_id})"
    code, made = github.request("POST", f"/repos/{github.repo}/git/commits",
                                {"message": message, "tree": tree["sha"], "parents": [head]})
    if code != 201:
        raise Stop(f"cannot make the commit (HTTP {code})")
    branch = f"engine-rollout/{made['sha'][:12]}"
    code, _ = github.request("POST", f"/repos/{github.repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": made["sha"]})
    if code != 201:
        raise Stop(f"cannot push the branch {branch} (HTTP {code})")
    code, pull = github.request("POST", f"/repos/{github.repo}/pulls", {
        "title": message, "head": branch, "base": base,
        "body": (f"The servers run these engine switches since [engine-rollout]({run_url}): every step up to "
                 f"{step} passed the live proof. Until this is merged, server-release refuses a release whose "
                 f"switch file differs (it would undo the rollout).")})
    if code != 201:
        raise Stop(f"branch {branch} holds the step reached, but the pull request was not opened (HTTP {code})")
    return str(pull.get("html_url", ""))


def _github():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from watchdog import GitHub
    return GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])


def _output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(f"{name}={value}\n")


def _summary(text: str) -> None:
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(text)


def main(argv: list[str] | None = None, servers: Servers | None = None,
         prove: Callable[[str, str], dict] | None = None, github=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("check", "run"):
        p = sub.add_parser(command)
        p.add_argument("--through", required=True)
        p.add_argument("--stripe-metering", action="store_true")
        if command == "run":
            p.add_argument("--plan", required=True)
            p.add_argument("--root", required=True)
    p = sub.add_parser("record")
    p.add_argument("--reached", required=True)
    args = parser.parse_args(argv)

    if args.command == "record":
        try:
            url = record(args.reached, github or _github(), run_id=os.environ.get("GITHUB_RUN_ID", ""),
                         run_url=(f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
                                  f"{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"))
        except Stop as stop:
            print(f"::error title=engine rollout::{stop}")
            return 1
        print(f"switch file pull request: {url}" if url else f"{SWITCHES} on main already holds the step reached")
        return 0

    try:
        names = step_names(args.through, args.stripe_metering)
    except Stop as stop:
        print(f"::error title=engine rollout::{stop}")
        return 1
    if servers is None:
        work = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()) / "engine-rollout"
        work.mkdir(parents=True, exist_ok=True)
        servers = ReleaseServers(root=Path(getattr(args, "root", ROOT)), plan=Path(getattr(args, "plan", "")),
                                 work=work, run_id=os.environ.get("GITHUB_RUN_ID", "0"))
    if args.command == "check":
        try:
            sha, state, _ = starting_state(servers)
        except Stop as stop:
            print(f"::error title=engine rollout::{stop}")
            return 1
        todo = [short(n) for n in names if not state[n]]
        _output("sha", sha)
        print(f"both servers run {sha[:12]} with engine switches through {release.reached(state) or 'none'}; "
              f"to switch on: {', '.join(todo) or 'nothing'}")
        return 0

    if prove is None:
        prove = tank_prove()
        if prove is None:
            print("::error title=engine rollout::TANK_API_KEY secret is missing")
            return 2
    code, state = 0, None
    try:
        report, state = rollout(names, servers, prove)
    except RolloutFailed as failed:
        report, state, code = failed.report, failed.state, 1
    except Stop as stop:
        print(f"::error title=engine rollout::{stop}")
        report, code = [], 1
    if state is not None:
        _output("reached", release.reached(state) or "none")
        _summary(table(report, state))
    return code


if __name__ == "__main__":
    sys.exit(main())
