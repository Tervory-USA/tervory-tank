#!/usr/bin/env python3
"""Switch the engine settings on in the agreed order, one at a time, proving each step live.

For each step: write the setting's literal "on" value by name in Coolify, redeploy the app,
wait until it is healthy, then run the live proof. A failed deploy, health check or proof
switches that one setting back off ("false"), redeploys, and stops the rollout.

  engine_rollout.py --through ROUTER [--stripe-metering]

Rules: the order is fixed below (tests/test_engine_rollout.py checks it against the engine's
own inventory). A later setting that is already on while an earlier one is off stops the
rollout before anything changes. ENGINE_STRIPE_METERING_ENABLED is switched only when it is
named by --through and --stripe-metering is given. Only ENGINE_*_ENABLED names are ever
written, only with the values true, 1 or false, and no setting value is ever printed.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

COOLIFY = "https://coolify.tervory.com"
MAIN_APP = "xnmc0jkz8j9i5jh1jwanbsfv"
ORDER = tuple("ENGINE_" + name + "_ENABLED" for name in (
    "LEDGER", "STATUS_NUMBERS", "C1", "C4", "C5_ALL_PROVIDERS", "SHARED_WORK", "IDEMPOTENCY",
    "CODE_GATE", "CODE_PROGRESS", "CODE_TOOL_LIMITS", "CODE_PREFLIGHT", "CODE_SPIN",
    "CODE_SLICING", "CODE_OUTPUT_CAPS", "CODE_TENANT_CAPS", "CODE_FIX_MEMORY",
    "CODE_ROLLBACK", "CODE_DIFFS", "CODE_ADMISSION", "ROUTER_LATENCY", "ROUTER",
    "SHADOW_COVERAGE", "LEARNING_REPLAY", "ROLLBACK", "I8", "STRIPE_METERING"))
STRIPE = "ENGINE_STRIPE_METERING_ENABLED"
# These three are read as the older literal '1'; every other switch is the literal 'true'.
ONE = {"ENGINE_C1_ENABLED", "ENGINE_C4_ENABLED", "ENGINE_I8_ENABLED"}
OFF = "false"
DEPLOY_WAIT_S = 1800
HEALTH_WAIT_S = 300
POLL_S = 15

Api = Callable[[str, str, dict | None], tuple[int, object]]


class Stop(RuntimeError):
    pass


def on_value(name: str) -> str:
    return "1" if name in ONE else "true"


def short(name: str) -> str:
    return name.removeprefix("ENGINE_").removesuffix("_ENABLED")


def step_names(through: str, stripe: bool) -> list[str]:
    name = "ENGINE_" + through.upper() + "_ENABLED"
    if name not in ORDER:
        raise Stop(f"unknown step {through}; steps are " + ", ".join(short(n) for n in ORDER))
    if name == STRIPE and not stripe:
        raise Stop("STRIPE_METERING is switched on only with the explicit stripe-metering input")
    return list(ORDER[:ORDER.index(name) + 1])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def coolify(token: str) -> Api:
    opener = urllib.request.build_opener(NoRedirect)

    def call(method: str, path: str, payload: dict | None = None) -> tuple[int, object]:
        request = urllib.request.Request(COOLIFY + "/api/v1" + path, method=method,
                                         data=None if payload is None else json.dumps(payload).encode(),
                                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                                  **({"Content-Type": "application/json"} if payload is not None else {})})
        try:
            with opener.open(request, timeout=30) as response:
                # A setting write may echo values back: its body is never read.
                if method == "PATCH":
                    return response.status, None
                return response.status, json.loads(response.read().decode() or "null")
        except urllib.error.HTTPError as exc:
            return exc.code, None
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            return 0, type(exc).__name__
    return call


def switches(api: Api, app: str) -> dict[str, bool]:
    """Which engine switches are on. Values are compared and dropped; nothing else is kept."""
    code, rows = api("GET", f"/applications/{app}/envs", None)
    if code != 200 or not isinstance(rows, list):
        raise Stop(f"cannot read setting names for {app} (HTTP {code})")
    state = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("is_preview") or row.get("key") not in ORDER:
            continue
        state[row["key"]] = str(row.get("value") or "").strip() == on_value(row["key"])
    return state


def check_order(state: dict[str, bool], wanted: list[str]) -> list[str]:
    """The steps still to switch on; refuses a gap where a later switch is on before an earlier one."""
    first_off = next((i for i, name in enumerate(ORDER) if not state.get(name)), len(ORDER))
    ahead = [name for name in ORDER[first_off + 1:] if state.get(name)]
    if ahead:
        raise Stop(f"{short(ORDER[first_off])} is off but later steps are on: " + ", ".join(short(n) for n in ahead)
                   + ". Fix the order before rolling out.")
    return [name for name in wanted if not state.get(name)]


def write(api: Api, app: str, name: str, value: str) -> None:
    if name not in ORDER or value not in {"true", "1", OFF}:
        raise Stop("refusing to write anything but an engine switch")
    code, _ = api("PATCH", f"/applications/{app}/envs/bulk",
                  {"data": [{"key": name, "value": value, "is_preview": False}]})
    if not 200 <= code < 300:
        raise Stop(f"could not set {short(name)} on {app} (HTTP {code})")


def deploy(api: Api, app: str, *, sleep=time.sleep, clock=time.monotonic) -> bool:
    code, body = api("POST", f"/deploy?uuid={app}&force=false", None)
    rows = body.get("deployments", body) if isinstance(body, dict) else body
    queued = [r.get("deployment_uuid") for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    queued = [q for q in queued if q]
    if not 200 <= code < 300 or not queued:
        print(f"::error title=deploy {app}::Coolify queued no deployment (HTTP {code})")
        return False
    deadline = clock() + DEPLOY_WAIT_S
    while True:
        code, row = api("GET", f"/deployments/{queued[0]}", None)
        status = (row.get("status") or "").lower() if code == 200 and isinstance(row, dict) else ""
        if status in ("finished", "success"):
            break
        if status in ("failed", "cancelled-by-user", "error") or clock() >= deadline:
            print(f"::error title=deploy {app}::deployment ended {status or 'without a status'}")
            return False
        sleep(POLL_S)
    deadline = clock() + HEALTH_WAIT_S
    while True:
        code, row = api("GET", f"/applications/{app}", None)
        status = (row.get("status") or "").lower() if code == 200 and isinstance(row, dict) else ""
        if status.startswith("running:healthy"):
            return True
        if clock() >= deadline:
            print(f"::error title=health {app}::{status or 'unknown'} after the deploy")
            return False
        sleep(POLL_S)


def rollout(names: list[str], apps: list[str], api: Api, prove: Callable[[str], dict], **wait) -> list[dict]:
    """Switch on each missing step in order; on a failure switch that step back and stop."""
    missing: set[str] = set()
    for app in apps:
        missing.update(check_order(switches(api, app), names))
    todo = [name for name in names if name in missing]
    report = []
    for name in todo:
        print(f"::notice title=engine rollout::switching on {short(name)}")
        for app in apps:
            write(api, app, name, on_value(name))
        healthy = all(deploy(api, app, **wait) for app in apps)
        result = prove(name) if healthy else {"state": "error", "detail": {"reason": "deploy or health check failed"}}
        entry = {"step": short(name), "deployed": healthy, "proof": result.get("state"),
                 "reason": (result.get("detail") or {}).get("reason")}
        if healthy and result.get("state") == "passed":
            report.append({**entry, "kept": True})
            continue
        for app in apps:
            write(api, app, name, OFF)
        restored = all(deploy(api, app, **wait) for app in apps)
        report.append({**entry, "kept": False, "switched_back": True, "redeployed": restored})
        print(f"::error title=engine rollout::{short(name)} failed ({entry['proof']}); switched back off and stopped")
        raise RolloutFailed(report)
    return report


class RolloutFailed(RuntimeError):
    def __init__(self, report: list[dict]):
        super().__init__("rollout stopped")
        self.report = report


def _live_proof():
    """The sibling live-proof client in this folder."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import engine_live_proof
    return engine_live_proof


def table(report: list[dict]) -> str:
    lines = ["## Engine rollout", "", "| Step | Deployed | Live proof | Kept | Note |", "| --- | --- | --- | --- | --- |"]
    for row in report:
        note = row.get("reason") or ("switched back off" if row.get("switched_back") else "")
        lines.append(f"| {row['step']} | {'yes' if row['deployed'] else 'no'} | {row['proof']} | "
                     f"{'yes' if row['kept'] else 'no'} | {note} |")
    if not report:
        lines.append("| - | - | - | - | every requested step was already on |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None, api: Api | None = None, prove: Callable[[str], dict] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--through", required=True)
    parser.add_argument("--stripe-metering", action="store_true")
    args = parser.parse_args(argv)
    apps = [a.strip() for a in (os.environ.get("ENGINE_ROLLOUT_APPS") or MAIN_APP).split(",") if a.strip()]
    if any(not a.replace("-", "").isalnum() for a in apps):
        print("::error title=engine rollout::app ids must be letters, digits and dashes")
        return 2
    if api is None:
        token = os.environ.get("COOLIFY_TOKEN", "")
        if not token:
            print("::error title=engine rollout::COOLIFY_TOKEN secret is missing")
            return 2
        api = coolify(token)
    if prove is None:
        key = os.environ.get("TANK_API_KEY", "")
        if not key:
            print("::error title=engine rollout::TANK_API_KEY secret is missing")
            return 2
        live = _live_proof()
        call = live.fetch(key)

        def prove(name: str) -> dict:
            row = live.run("proof", {"trigger": "rollout"}, call)
            print(live.summary("proof", row))
            return row
    code = 0
    try:
        report = rollout(step_names(args.through, args.stripe_metering), apps, api, prove)
    except RolloutFailed as failed:
        report, code = failed.report, 1
    except Stop as stop:
        print(f"::error title=engine rollout::{stop}")
        report, code = [], 1
    text = table(report)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
