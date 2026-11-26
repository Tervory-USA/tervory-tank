#!/usr/bin/env python3
"""Second half of tests/servers/alloy_e2e.sh: read back what Alloy sent to the local Loki and
Prometheus, and run every dashboard and alert query on them. Standard library only."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LOKI = "http://127.0.0.1:3100"
PROMETHEUS = "http://127.0.0.1:9090"
VARIABLES = {"$server": "a|b", "$service": ".+", "$search": "", "$__auto": "1m"}


def get(base: str, path: str, **params: str) -> dict:
    url = f"{base}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.loads(response.read())


def fill(expr: str) -> str:
    for name, value in VARIABLES.items():
        expr = expr.replace(name, value)
    return expr


def wait_for(what: str, probe, timeout_s: int = 120):
    deadline = time.monotonic() + timeout_s
    while True:
        result = probe()
        if result:
            return result
        if time.monotonic() > deadline:
            raise SystemExit(f"ALLOY E2E FAILED: {what} did not arrive within {timeout_s}s")
        time.sleep(3)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sha", required=True)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--monitoring", required=True)
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("scrub_cases", args.cases)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = module.CASES
    failures: list[str] = []

    def tank_streams():
        now = time.time_ns()
        data = get(LOKI, "/loki/api/v1/query_range", query='{job="tervory/journal", service="tank"}',
                   start=str(now - 3600 * 10**9), end=str(now), limit="5000", direction="forward")
        streams = data["data"]["result"]
        lines = [v[1] for s in streams for v in s["values"]]
        return streams if len(lines) >= len(cases) + 40 else None

    streams = wait_for("tank's log lines in Loki", tank_streams)
    lines = [v[1] for s in streams for v in s["values"]]
    for stream in streams:
        labels = stream["stream"]
        for key, want in (("server", "a"), ("commit", args.sha), ("source", "container"), ("service", "tank")):
            if labels.get(key) != want:
                failures.append(f"stream label {key}={labels.get(key)!r}, wanted {want!r}")
    text = "\n".join(lines)
    for number, case in enumerate(cases):
        leaked = sum(secret in text for secret in case["secrets"])
        if leaked:
            # Never print the value, even a fake one: say which sample leaked.
            failures.append(f"{leaked} secret(s) of scrub_cases.py sample {number} reached Loki")
        for kept in case["keep"]:
            if kept not in text:
                failures.append(f"ordinary text missing in Loki: {kept!r}")
    if "<redacted>" not in text:
        failures.append("no <redacted> marker arrived")

    def tank_healthy():
        data = get(PROMETHEUS, "/api/v1/query", query='tervory_container_healthy{service="tank", server="a"}')
        return data["data"]["result"] or None

    wait_for("tervory_container_healthy from the metrics file", tank_healthy)
    for query in ('tervory_host_cpus{server="a"}', 'probe_success{service="tank", server="a"}',
                  'probe_success{service="litellm", server="a"}', 'tervory_exporter_last_run_timestamp_seconds{server="a"}'):
        result = wait_for(query, lambda q=query: get(PROMETHEUS, "/api/v1/query", query=q)["data"]["result"] or None, 90)
        if not result:
            failures.append(f"no series for {query}")
    wait_for("Alloy's log byte counter", lambda: get(PROMETHEUS, "/api/v1/query", query="loki_write_sent_bytes_total")["data"]["result"] or None, 90)

    monitoring = Path(args.monitoring)
    queries = []
    for board_file in sorted((monitoring / "dashboards").glob("*.json")):
        board = json.loads(board_file.read_text())
        for panel in board["panels"]:
            for target in panel.get("targets") or []:
                queries.append((f"{board_file.stem}: {panel['title']}", target["datasource"]["uid"], target["expr"]))
        for annotation in board["annotations"]["list"]:
            queries.append((f"{board_file.stem}: annotation {annotation['name']}", "${prom}", annotation["expr"]))
    for group in json.loads((monitoring / "alerts.json").read_text()):
        for rule in group["rules"]:
            for d in rule["data"]:
                if d["datasourceUid"] in ("${PROM}", "${LOGS}"):
                    queries.append((f"alert {rule['uid']}", d["datasourceUid"].lower(), d["model"]["expr"]))
    ran = 0
    for where, source, expr in queries:
        expr = fill(expr)
        try:
            if "logs" in source:
                # Range queries: Loki answers log queries (the Logs panel) only as a range.
                now = int(time.time())
                data = get(LOKI, "/loki/api/v1/query_range", query=expr, start=str(now - 3600), end=str(now),
                           step="60", limit="100")
            else:
                data = get(PROMETHEUS, "/api/v1/query", query=expr)
        except urllib.error.HTTPError as error:
            failures.append(f"{where}: HTTP {error.code} {error.read(300).decode(errors='replace')}")
            continue
        if data.get("status") != "success":
            failures.append(f"{where}: {data}")
        ran += 1

    rate = get(LOKI, "/loki/api/v1/query", query=fill(
        'sum by (server) (count_over_time({job="tervory/journal", service=~"tank|litellm", server=~"$server"} != "/health" '
        '|~ "HTTP/[0-9.]+\\" 5[0-9]{2}" [1h])) / sum by (server) (count_over_time({job="tervory/journal", '
        'service=~"tank|litellm", server=~"$server"} != "/health" |~ "HTTP/[0-9.]+\\" [0-9]{3}" [1h]))'))
    values = [float(r["value"][1]) for r in rate["data"]["result"]]
    if not values or not 0.2 < values[0] < 0.3:
        failures.append(f"the error-rate query should see 10 of the 41 requests fail, got {values}")

    if failures:
        print("ALLOY E2E FAILED:\n  " + "\n  ".join(failures), file=sys.stderr)
        return 1
    print(f"{len(lines)} log lines checked, {ran} dashboard and alert queries ran on real Loki and Prometheus")
    return 0


if __name__ == "__main__":
    sys.exit(main())
