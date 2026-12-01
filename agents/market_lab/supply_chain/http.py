"""Bounded public-source requests; credentials never leave GitHub and errors omit bodies."""
from __future__ import annotations

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .sources import SOURCES


class SourceError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


# The nightly job's own timeout is 45 minutes (Tank's supply-chain.yml). Waiting for a busy
# source stops in time to write an incomplete report rather than be killed mid-run.
WAIT_BUDGET_S = 40 * 60
# GitHub's documented wait when a secondary rate limit gives no Retry-After header.
GITHUB_SECONDARY_WAIT_S = 60


def wait_seconds(status: int | None, headers, attempt: int, now: float, *, rate_limited: bool = False) -> float | None:
    """How long to wait before asking a busy source again; None when the failure is final.

    Follows GitHub's documented rate-limit handling: wait Retry-After when given, wait for
    X-RateLimit-Reset when no quota remains, otherwise wait a minute. A 403 counts as a rate
    limit only when GitHub says so (headers or its message). Server errors (500, 502, 503,
    504) and a dropped connection or timeout (status None) back off and retry. Anything else,
    such as 404 or a plain 403, is final.
    """
    headers = {str(key).lower(): value for key, value in (headers or {}).items()}
    limited = status == 429 or (status == 403 and (
        rate_limited or "retry-after" in headers or headers.get("x-ratelimit-remaining") == "0"))
    if limited or status == 503:
        retry_after = str(headers.get("retry-after", "")).strip()
        if retry_after.isdigit():
            return float(retry_after)
    if limited:
        reset = str(headers.get("x-ratelimit-reset", "")).strip()
        if headers.get("x-ratelimit-remaining") == "0" and reset.isdigit():
            return max(float(reset) - now, 0.0) + 1
        return float(GITHUB_SECONDARY_WAIT_S)
    if status is None or status in {500, 502, 503, 504}:
        return float(min(2 ** attempt, GITHUB_SECONDARY_WAIT_S))
    return None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SourceError("Source redirect refused.")


class Client:
    def __init__(self, token: str = "", *, sleep=time.sleep, clock=time.monotonic, wall=time.time,
                 budget_s: float = WAIT_BUDGET_S):
        self.token = token
        self.sleep, self.clock, self.wall = sleep, clock, wall
        # One budget for the whole scan: a busy source is waited out, never skipped.
        self.deadline = clock() + budget_s

    def json(self, url: str, body: dict | None = None, *, method: str = "GET"):
        target = urlsplit(url)
        hosts = {urlsplit(source.url).hostname for source in SOURCES}
        if target.scheme != "https" or target.hostname not in hosts or target.username or target.password or target.port not in (None, 443):
            raise SourceError("Source URL is outside Market Lab's allowlist.")
        if not ((method == "GET" and body is None) or (
            method == "POST" and target.hostname == "api.osv.dev"
            and target.path == "/v1/querybatch" and not target.query and isinstance(body, dict)
        )):
            raise SourceError("Only read-only advisory requests are permitted.")
        headers = {"Accept": "application/json", "User-Agent": "tervory-market-lab-supply-chain"}
        if target.hostname == "api.github.com":
            headers["X-GitHub-Api-Version"] = "2022-11-28"
            if self.token:
                headers["Authorization"] = "Bearer " + self.token
        data = None if body is None else json.dumps(body).encode()
        if data is not None:
            headers["Content-Type"] = "application/json"
        attempt = 0
        while True:
            try:
                return self._once(url, data, headers, method, target.hostname)
            except _Busy as busy:
                wait = wait_seconds(busy.status, busy.headers, attempt, self.wall(), rate_limited=busy.rate_limited)
                if wait is None:
                    raise busy.final from None
                if self.clock() + wait > self.deadline:
                    raise SourceError(f"Source {target.hostname} stayed busy past the scan's time budget.",
                                      status=busy.status) from None
                self.sleep(wait)
                attempt += 1

    def _once(self, url, data, headers, method, host):
        try:
            req = Request(url, data=data, headers=headers, method=method)
            with build_opener(NoRedirect).open(req, timeout=30) as response:
                raw = response.read(25_000_001)
                if len(raw) > 25_000_000:
                    raise SourceError("Source response exceeds limit.")
                return json.loads(raw)
        except HTTPError as error:
            final = SourceError(f"Source {host} returned HTTP {error.code}.", status=error.code)
            try:
                message = error.read(4096).decode("utf-8", "replace").lower()
            except (OSError, ValueError):
                message = ""
            raise _Busy(error.code, dict((error.headers or {}).items()), "rate limit" in message, final) from None
        except (URLError, TimeoutError, OSError):
            raise _Busy(None, {}, False, SourceError(f"Source {host} unavailable or invalid.")) from None
        except ValueError:
            raise SourceError(f"Source {host} unavailable or invalid.") from None


class _Busy(Exception):
    """One failed request, with what is needed to decide whether to ask again."""

    def __init__(self, status, headers, rate_limited, final):
        super().__init__(str(final))
        self.status, self.headers, self.rate_limited, self.final = status, headers, rate_limited, final
