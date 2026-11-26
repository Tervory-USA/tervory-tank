"""Health of the GPU server, for the release (health-gpu.<domain>/health through its tunnel).

  {"ok": true, "sha": "<release commit>", "serving": false}   GPU serving is off: the box is up
  {"ok": ..., "sha": ..., "serving": true, "loaded": n}       on: ok only when every pinned
                                                               adapter is loaded on the base

The release waits for ok and this commit before it calls the GPU server done, and the updater
rolls back a release whose services never turn healthy. GET /live answers 200 for Docker.

  RELEASE_SHA                  the commit of this release (set by the release)
  TERVOR_GPU_SERVING_ENABLED   true only when the GPU serves
  GPU_ADAPTERS_STATUS_URL      the adapter manager's status (default http://tervor-adapters:8081/status)
Standard library only.
"""
from __future__ import annotations

import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable


def read_status(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=3) as response:
        return json.loads(response.read(65536))


def report(env=os.environ, status: Callable[[str], dict] = read_status) -> dict:
    sha = env.get("RELEASE_SHA", "")
    if env.get("TERVOR_GPU_SERVING_ENABLED") != "true":
        return {"ok": bool(sha), "sha": sha, "serving": False}
    try:
        found = status(env.get("GPU_ADAPTERS_STATUS_URL") or "http://tervor-adapters:8081/status")
    except (OSError, ValueError):
        return {"ok": False, "sha": sha, "serving": True, "loaded": 0}
    return {"ok": bool(sha) and found.get("ready") is True, "sha": sha, "serving": True,
            "loaded": len(found.get("loaded") or [])}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/live":
            body, code = {"ok": True}, 200
        elif self.path == "/health":
            body = report()
            code = 200 if body["ok"] else 503
        else:
            body, code = {}, 404
        data = json.dumps(body, sort_keys=True).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
