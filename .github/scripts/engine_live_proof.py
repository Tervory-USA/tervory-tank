#!/usr/bin/env python3
"""Run the engine's live proof (or the side-by-side comparison) on the deployed Tank.

Tank runs the 20-run proof itself on its two platform proof tenants (tank/engine_live.py);
this client only starts it with the Workspace service key, waits, writes the job summary
and keeps one incident issue in step with the result. It never sends a tenant or a user,
and it never prints the key or any setting value.

  engine_live_proof.py proof --trigger deploy --commit SHA
  engine_live_proof.py side-by-side --trigger schedule [--product base]

Exit 0 = the proof passed (or the comparison finished). Anything else failed.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

TANK = "https://tank.tervory.com"
SETTING = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
PATHS = {"proof": "/v1/engine/live-proof/runs", "side-by-side": "/v1/engine/side-by-side/runs"}
TITLES = {"proof": "Engine live proof failed", "side-by-side": "Engine side-by-side comparison failed"}
POLL_S = 15
WAIT_S = 40 * 60
SHA = re.compile(r"^[0-9a-f]{40}$")

Fetch = Callable[[str, str, dict | None], tuple[int, object]]


def fetch(key: str, *, credential_header: str = "X-Tank-Key", headers: dict[str, str] | None = None) -> Fetch:
    base = (os.environ.get("TANK_URL") or TANK).rstrip("/")
    if not re.fullmatch(r"https://[a-z0-9.-]+\.tervory\.com", base):
        raise SystemExit("TANK_URL must be an https://*.tervory.com address")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)

    def call(method: str, path: str, body: dict | None) -> tuple[int, object]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(base + path, data=data, method=method, headers={
            # Cloudflare's browser check refuses urllib's default agent (HTTP 403, as in #1574).
            "User-Agent": "tervory-engine-live-proof/1.0",
            **(headers or {}), credential_header: key, "Accept": "application/json",
            **({"Content-Type": "application/json"} if data is not None else {})})
        try:
            with opener.open(request, timeout=30) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    return 0, "response too large"
                return response.status, json.loads(raw or b"null")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read(20_000) or b"null")
            except (ValueError, OSError, http.client.HTTPException):
                return exc.code, None
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            return 0, type(exc).__name__
    return call


def reason_of(body: object) -> str:
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("reason") or "")[:300]
    return str(body or "")[:300]


def run(kind: str, body: dict, call: Fetch, *, sleep=time.sleep, clock=time.monotonic,
        wait_s: int = WAIT_S, poll_s: int = POLL_S) -> dict:
    """Start one run and wait for its result.

    Tank runs one at a time. When another run is already going, wait for it to end, then
    start this one, so the result always describes the engine as it is now.
    """
    path = PATHS[kind]
    for _ in range(2):
        code, started = call("POST", path, body)
        if code != 200 or not isinstance(started, dict) or not started.get("id"):
            return {"state": "error", "detail": {"reason": f"Tank did not start the run (HTTP {code}) {reason_of(started)}".strip()}}
        row = wait(path, str(started["id"]), call, sleep, clock, clock() + wait_s, wait_s, poll_s)
        timed_out = row.get("state") == "error" and "no result" in reason_of(row.get("detail"))
        if not started.get("already_running") or timed_out:
            return row
    return row


def wait(path: str, run_id: str, call: Fetch, sleep, clock, deadline: float, wait_s: int, poll_s: int) -> dict:
    while True:
        code, row = call("GET", f"{path}/{run_id}", None)
        if code == 200 and isinstance(row, dict) and row.get("state") not in (None, "running"):
            return row
        if clock() >= deadline:
            return {"id": run_id, "state": "error",
                    "detail": {"reason": f"no result after {wait_s // 60} minutes (last HTTP {code})"}}
        sleep(poll_s)


def money(value: object) -> str:
    return "-" if value is None else f"${float(value):.6f}"


def summary(kind: str, row: dict) -> str:
    detail = row.get("detail") or {}
    state = row.get("state", "error")
    title = "Engine live proof" if kind == "proof" else "Engine side-by-side comparison"
    lines = [f"## {title}: {state.upper()}", ""]
    if detail.get("reason"):
        lines += [f"Reason: {detail['reason']}", ""]
    if kind == "proof":
        for check in detail.get("checks") or []:
            lines.append(f"- {'PASS' if check['passed'] else 'FAIL'} {check['name']}: {check['detail']}")
        if detail.get("checks"):
            lines.append("")
        if detail.get("runs"):
            lines += ["| Run | Rung | Cache layer | Model | Memory | Cost | Would have cost |",
                      "| ---: | --- | --- | --- | ---: | ---: | ---: |"]
            for r in detail["runs"]:
                lines.append(f"| {r['run']} | {r.get('rung_name') or r['rung']} | {r.get('cache_layer') or '-'} | "
                             f"{r['model']} | {r.get('memory_hits', 0)} | {money(r['cost_usd'])} | {money(r.get('would_have_cost_usd'))} |")
            lines.append("")
        if "cost_usd" in detail:
            lines.append(f"Cost {money(detail['cost_usd'])}, would have cost {money(detail.get('would_have_cost_usd'))}, "
                         f"saved {money(detail.get('saved_usd'))}. Spent today on the proof: {money(detail.get('spent_today_usd'))}.")
        ledger = detail.get("ledger") or {}
        if ledger.get("enabled"):
            lines.append(f"Savings ledger: {ledger.get('rows')} rows, chain {'intact' if ledger.get('intact') else 'BROKEN'}.")
    else:
        lines += ["| Task type | Arm | Samples | Pass rate | Correctness | Faithfulness | Task | Cost | p50 latency |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for task, arms in sorted((detail.get("by_task_type") or {}).items()):
            for arm, m in sorted(arms.items()):
                lines.append(f"| {task} | {arm} | {m['samples']} | {m.get('pass_rate')} | {m.get('correctness')} | "
                             f"{m.get('faithfulness')} | {m.get('task')} | {money(m.get('cost_usd'))} | {m.get('latency_ms_p50')} ms |")
        lines.append("")
        lines.append(f"Model cost {money(detail.get('cost_usd'))}, judge cost {money(detail.get('judge_cost_usd'))}; "
                     f"{len(detail.get('skipped') or [])} prompts skipped.")
    return "\n".join(lines) + "\n"


def passed(kind: str, row: dict) -> bool:
    return row.get("state") == "passed"


def alert(kind: str, row: dict, github, run_url: str) -> str:
    """Open or update the one incident for this check; close it when the check passes again."""
    title = TITLES[kind]
    github.ensure_label()
    opened = github.open_incidents()
    if passed(kind, row):
        if title in opened:
            number = int(opened[title]["number"])
            github.comment(number, f"Passed again. Closing. [Run]({run_url})")
            github.close(number)
            return "closed"
        return "quiet"
    body = f"[Run]({run_url})\n\n" + summary(kind, row)
    if title in opened:
        github.set_body(int(opened[title]["number"]), body)
        return "updated"
    github.open_issue(title, body)
    return "opened"


def service_key(env=os.environ) -> tuple[str, str]:
    """The Workspace key Server A's Tank runs with: SERVER_SETTINGS' TANK_API_KEY (the same .env
    lines server-release writes to the server), else the TANK_API_KEY secret. Returns the key and
    where it came from; never the value in any message."""
    settings: dict[str, str] = {}
    for text in (env.get("SERVER_SETTINGS_EXTRA", ""), env.get("SERVER_SETTINGS", "")):
        for line in text.splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and not name.startswith("#") and SETTING.fullmatch(name.strip()) and value.strip():
                settings[name.strip()] = value.strip()
    secret = env.get("TANK_API_KEY", "")
    if settings.get("TANK_API_KEY"):
        if secret and secret != settings["TANK_API_KEY"]:
            print("::warning title=engine live proof::The TANK_API_KEY secret is not the key in SERVER_SETTINGS; "
                  "using SERVER_SETTINGS, which is what the servers run with")
        return settings["TANK_API_KEY"], "SERVER_SETTINGS"
    return secret, "TANK_API_KEY secret"


PROVIDER_KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "XAI_API_KEY", "DEEPSEEK_API_KEY",
                 "MOONSHOT_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY", "HF_INFERENCE_TOKEN")


def provider_keys(env=os.environ) -> list[str]:
    """Which model provider keys the servers get (SERVER_SETTINGS or their own secret): names only."""
    present = set()
    for text in (env.get("SERVER_SETTINGS_EXTRA", ""), env.get("SERVER_SETTINGS", "")):
        for line in text.splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and value.strip():
                present.add(name.strip())
    return [name for name in PROVIDER_KEYS if name in present or env.get(name)]


def main(argv: list[str] | None = None, call: Fetch | None = None, github=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=sorted(PATHS))
    parser.add_argument("--trigger", required=True, choices=("deploy", "nightly", "rollout", "manual", "schedule"))
    parser.add_argument("--commit", default="")
    parser.add_argument("--product", default="")
    parser.add_argument("--output", default="")
    args = parser.parse_args(argv)
    body: dict = {"trigger": args.trigger}
    if args.kind == "proof" and args.commit:
        if not SHA.fullmatch(args.commit):
            raise SystemExit("--commit must be a full commit SHA")
        body["commit"] = args.commit
    if args.kind == "side-by-side" and args.product:
        body["product"] = args.product
    if call is None:
        key = service_key()[0]
        found = provider_keys()
        print("Model provider keys in SERVER_SETTINGS: " + (", ".join(found) or "none")
              + "; not there: " + (", ".join(n for n in PROVIDER_KEYS if n not in found) or "none"))
        if not key:
            print("::error title=engine live proof::No TANK_API_KEY in SERVER_SETTINGS or the secret")
            return 2
        call = fetch(key)
    row = run(args.kind, body, call)
    text = summary(args.kind, row)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(text)
    if args.output:
        Path(args.output).write_text(json.dumps(row, indent=2, sort_keys=True))
    run_url = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', '')}"
               f"/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}")
    if github is None and os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from watchdog import GitHub
        github = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    if github is not None:
        print("incident: " + alert(args.kind, row, github, run_url))
    ok = passed(args.kind, row)
    if not ok:
        print(f"::error title={TITLES[args.kind]}::{row.get('state')}: {reason_of(row.get('detail'))}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
