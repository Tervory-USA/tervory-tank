"""Health of one compute server for the load balancer (health.<domain>/health through its tunnel).

The load balancers send every public host to this server's Workspace, MCP and Rig, not only to
Tank, so the monitor must fail over when any of them is down, not just when Tank is:

  {"ok":true,"checks":{"mcp":true,"rig":true,"tank":true,"workspace":true}}    200
  {"ok":false,"checks":{...,"workspace":false}}                                503

Tank counts only when its /health says "ok": true (it answers that after a database round
trip); the others count when their own health path answers 2xx. Nothing from a backend's
answer is passed on. The result is kept for a few seconds, so the monitor's probes from many
regions cost each backend one request. GET /live answers 200 for Docker.

The database counts too: its guard answers 2xx only where the writable primary runs, so the
standby server reports unhealthy (by design) until it takes over, and traffic moves with it.

The release still watches Tank itself on health-<role>.<domain> (the release id), so this
service only decides whether the load balancer keeps sending traffic here.

No settings: the backends are the four services on the edge network (CHECKS below).
Standard library only.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

DEFAULT_CHECKS = ("tank=http://tank:8000/health,workspace=http://workspace:3000/api/health,"
                  "mcp=http://mcp:8000/health,rig=http://agent-rig:8000/health,"
                  "signin=http://trigger-signin-api:8080/debug/ready,"
                  "login=http://trigger-signin-login:3000/ui/v2/login/healthy,"
                  # Our own Postgres (ops/servers/db): 2xx only on the server holding the primary,
                  # so the load balancer follows the database after a takeover.
                  "database=http://postgres:8081/role")
# Only names whose answer must say "ok": true; the others need a 2xx.
JSON_OK = frozenset({"tank"})
CACHE_S = 5.0


def parse_checks(text: str) -> dict[str, str]:
    checks: dict[str, str] = {}
    for item in (part.strip() for part in text.split(",")):
        if not item:
            continue
        name, sep, url = item.partition("=")
        name, url = name.strip(), url.strip()
        if not sep or not name.isidentifier() or not url.startswith("http://"):
            raise SystemExit(f"{item!r} is not name=http://host:port/path")
        checks[name] = url
    if not checks:
        raise SystemExit("no backend to check")
    return checks


def probe(name: str, url: str) -> bool:
    """True when the backend answers healthy within 3 seconds. Redirects count as down."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=3) as response:
            if not 200 <= response.status < 300:
                return False
            if name not in JSON_OK:
                return True
            data = json.loads(response.read(65536) or b"{}")
            return isinstance(data, dict) and data.get("ok") is True
    except (OSError, ValueError):
        return False


def report(checks: dict[str, str], check: Callable[[str, str], bool] = probe) -> dict:
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        results = dict(zip(checks, pool.map(lambda item: check(*item), checks.items())))
    return {"ok": all(results.values()), "checks": dict(sorted(results.items()))}


class Cached:
    def __init__(self, checks: dict[str, str], ttl_s: float, *, check: Callable[[str, str], bool] = probe,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.checks, self.ttl_s, self.check, self.clock = checks, ttl_s, check, clock
        self.lock = threading.Lock()
        self.at, self.value = float("-inf"), {}

    def get(self) -> dict:
        with self.lock:
            if self.clock() - self.at >= self.ttl_s:
                self.value, self.at = report(self.checks, self.check), self.clock()
            return self.value


def body(data: dict) -> bytes:
    # Compact, so the monitor's expected body '"ok":true' matches byte for byte.
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def handler(state: Cached):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.partition("?")[0] == "/":
                # Only the auth host's exact root reaches this route through the tunnels.
                self.send_response(302)
                self.send_header("Location", "/ui/v2/login/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path == "/live":
                data, code = {"ok": True}, 200
            elif self.path == "/health":
                data = state.get()
                code = 200 if data["ok"] else 503
            else:
                data, code = {}, 404
            payload = body(data)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args) -> None:
            return

    return Handler


def main() -> None:
    ThreadingHTTPServer(("0.0.0.0", 8081), handler(Cached(parse_checks(DEFAULT_CHECKS), CACHE_S))).serve_forever()


if __name__ == "__main__":
    main()
