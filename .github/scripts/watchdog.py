from __future__ import annotations

import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

# The site root returns 404 to a signed-out caller (Trigger sign-in protects it).
# /api/health is the public probe and returns 200 when the app is up.
SITES = (
    ("app.tervory.com", "https://app.tervory.com/api/health"),
    ("rig.tervory.com", "https://rig.tervory.com/health"),
    ("tervory.com", "https://tervory.com"),
)

WARN_DAYS = 14
FAIL_DAYS = 7
USER_AGENT = "tervory-watchdog"

@dataclass
class Result:
    thing: str
    state: str  # ok, down, warn, gap, skip, gone
    detail: str


def redact(text: str) -> str:
    cleaned = text.replace("\n", " ").replace("\r", " ")
    secret = os.environ.get("GITHUB_TOKEN")
    if secret:
        cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned[:300]


def say(result: Result) -> None:
    detail = redact(result.detail)
    thing = redact(result.thing)
    if result.state == "down":
        print(f"::error title={thing}::{detail}", flush=True)
    elif result.state in ("warn", "gap"):
        print(f"::warning title={thing}::{detail}", flush=True)
    else:
        print(f"{result.state} {thing} {detail}", flush=True)


def dns_state(host: str) -> str:
    """skip = the name is not live yet. down = lookup itself failed."""
    transient = {getattr(socket, "EAI_AGAIN", None), getattr(socket, "EAI_MEMORY", None)}
    last = "down"
    for attempt in range(2):
        try:
            socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            return "ok"
        except socket.gaierror as exc:
            if exc.errno not in transient:
                return "skip"
            last = "down"
            if attempt == 0:
                time.sleep(2)
    return last


def days_left(cert: dict) -> int:
    expires = ssl.cert_time_to_seconds(cert["notAfter"])
    return int((expires - time.time()) // 86400)


def handshake(host: str) -> tuple[str, int | None]:
    """ok + days left, skip when no real certificate exists yet, or down."""
    context = ssl.create_default_context()
    try:
        with socket.create_connection((host, 443), timeout=20) as sock:
            with context.wrap_socket(sock, server_hostname=host) as secure:
                cert = secure.getpeercert()
                if not cert:
                    return "down", None
                return "ok", days_left(cert)
    except ssl.SSLCertVerificationError as exc:
        text = str(exc).lower()
        if "expired" in text:
            return "expired", None
        # Placeholder certificate (Traefik's default) or a name that is not on the cert yet.
        if "self-signed" in text or "hostname mismatch" in text or "not valid for" in text:
            return "skip", None
        return "down", None
    except (TimeoutError, ConnectionRefusedError, OSError):
        return "down", None


def http_status(url: str) -> int:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read(64)
            return int(response.status)
    except urllib.error.HTTPError as exc:
        exc.read(64)
        return int(exc.code)


def connection_word(exc: BaseException) -> str:
    reason = getattr(exc, "reason", exc)
    if isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError):
        return "timed out"
    if isinstance(exc, ConnectionRefusedError) or isinstance(reason, ConnectionRefusedError):
        return "connection refused"
    return "connection failed"


def check_site(thing: str, url: str) -> list[Result]:
    host = thing
    looked = dns_state(host)
    if looked == "skip":
        return [Result(thing, "skip", "not live yet")]
    if looked == "down":
        return [Result(thing, "down", "DNS lookup failed")]

    tls_state, days = "down", None
    for attempt in range(2):
        tls_state, days = handshake(host)
        if tls_state != "down" or attempt == 1:
            break
        time.sleep(2)
    if tls_state == "skip":
        return [Result(thing, "skip", "not live yet")]
    if tls_state == "expired":
        return [Result(f"certificate {thing}", "down", "expired")]
    if tls_state == "down":
        return [Result(thing, "down", "TLS connection failed")]

    results: list[Result] = []
    if days is None:
        results.append(Result(f"certificate {thing}", "down", "expiry unreadable"))
    elif days <= FAIL_DAYS:
        word = "expired" if days < 0 else f"expires in {days} days"
        results.append(Result(f"certificate {thing}", "down", word))
    elif days <= WARN_DAYS:
        results.append(Result(f"certificate {thing}", "warn", f"expires in {days} days"))
    else:
        results.append(Result(f"certificate {thing}", "ok", f"{days} days left"))

    code: int | None = None
    last = "connection failed"
    for attempt in range(2):
        try:
            code = http_status(url)
            break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(reason, ssl.SSLCertVerificationError):
                last = "TLS connection failed"
                break
            last = connection_word(exc)
            if attempt == 0:
                time.sleep(2)
    if code == 200:
        results.append(Result(thing, "ok", "HTTP 200"))
    elif code is None:
        results.append(Result(thing, "down", last))
    else:
        results.append(Result(thing, "down", f"HTTP {code}"))
    return results


def collect() -> list[Result]:
    results: list[Result] = []
    for thing, url in SITES:
        results.extend(check_site(thing, url))
    return results


def apply_force(results: list[Result]) -> str | None:
    name = (os.environ.get("FORCE_FAIL") or "").strip()
    if not name:
        return None
    for result in results:
        if result.thing == name:
            result.state = "down"
            result.detail = "drill: forced failure"
            return None
    known = ", ".join(result.thing for result in results)
    print(f"::error::force_fail did not match a check ({redact(name)})", flush=True)
    print(f"known checks: {redact(known)}", flush=True)
    return "bad-force"


class GitHub:
    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            "https://api.github.com" + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return int(response.status), json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                parsed = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                parsed = None
            return int(exc.code), parsed

    def ensure_label(self) -> None:
        code, _payload = self.request(
            "POST",
            f"/repos/{self.repo}/labels",
            {"name": "incident", "color": "E80008", "description": "Something is down"},
        )
        if code in (201, 422):
            return
        raise RuntimeError(f"label HTTP {code}")

    def open_incidents(self) -> dict[str, dict[str, object]]:
        found: dict[str, dict[str, object]] = {}
        for page in range(1, 11):
            code, payload = self.request(
                "GET",
                f"/repos/{self.repo}/issues?state=open&labels=incident&per_page=100&page={page}",
            )
            if code != 200 or not isinstance(payload, list):
                raise RuntimeError(f"list issues HTTP {code}")
            for item in payload:
                if not isinstance(item, dict) or "pull_request" in item:
                    continue
                title = str(item.get("title") or "")
                found[title] = {"number": item.get("number"), "body": str(item.get("body") or "")}
            if len(payload) < 100:
                break
        return found

    def open_issue(self, title: str, detail: str) -> int:
        code, payload = self.request(
            "POST",
            f"/repos/{self.repo}/issues",
            {"title": title, "body": detail, "labels": ["incident"]},
        )
        if code not in (200, 201) or not isinstance(payload, dict) or not payload.get("number"):
            raise RuntimeError(f"open issue HTTP {code}")
        return int(payload["number"])

    def comment(self, number: int, body: str) -> None:
        code, _payload = self.request(
            "POST",
            f"/repos/{self.repo}/issues/{number}/comments",
            {"body": body},
        )
        if code not in (200, 201):
            raise RuntimeError(f"comment HTTP {code}")

    def close(self, number: int) -> None:
        code, _payload = self.request(
            "PATCH",
            f"/repos/{self.repo}/issues/{number}",
            {"state": "closed", "state_reason": "completed"},
        )
        if code != 200:
            raise RuntimeError(f"close issue HTTP {code}")

    def set_body(self, number: int, body: str) -> None:
        code, _payload = self.request(
            "PATCH",
            f"/repos/{self.repo}/issues/{number}",
            {"body": body},
        )
        if code != 200:
            raise RuntimeError(f"update issue HTTP {code}")


def sync_issues(results: list[Result]) -> None:
    token = os.environ.get("GITHUB_TOKEN") or ""
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    if not token or not repo:
        print("issues: skipped (not running in GitHub Actions)", flush=True)
        return
    github = GitHub(repo, token)
    github.ensure_label()
    open_issues = github.open_incidents()
    for result in results:
        title = f"Down: {result.thing}"
        current = open_issues.get(title)
        if result.state == "down":
            if current is None:
                number = github.open_issue(title, result.detail)
                print(f"opened #{number} {title}", flush=True)
            elif result.detail != str(current.get("body") or ""):
                number = int(current["number"])
                github.comment(number, result.detail)
                github.set_body(number, result.detail)
                print(f"updated #{number} {title}", flush=True)
            else:
                print(f"already open #{current['number']} {title}", flush=True)
        elif result.state in ("ok", "warn") and current is not None:
            number = int(current["number"])
            github.comment(number, "recovered")
            github.close(number)
            print(f"closed #{number} {title}", flush=True)


def main() -> int:
    results = collect()
    forced = apply_force(results)
    for result in results:
        say(result)
    if forced == "bad-force":
        return 2
    try:
        sync_issues(results)
    except RuntimeError as exc:
        print(f"::error::{redact(str(exc))}", flush=True)
        return 1
    if any(result.state == "down" for result in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
