"""The crawler egress proxy, the Postgres relay and the server health (ops/servers/edge).

Tiger's browser proxy option (tiger/pool.py launch_proxy) is tested in tervory-tiger
(tests/test_tiger_egress_proxy.py), where the browser moved.

The proxy is exercised over real local sockets: a fake resolver and opener stand in for DNS
and the internet, so the test sees admissions, refusals and the bytes that pass.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


egress = _load("servers_egress", ROOT / "ops/servers/edge/egress_proxy.py")
relay = _load("servers_pg_relay", ROOT / "ops/servers/edge/pg_relay.py")
server_health = _load("servers_server_health", ROOT / "ops/servers/edge/server_health.py")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_rate_limit_is_per_destination_host_and_refills():
    clock = Clock()
    gate = egress.Gate(egress.Limits(rate_per_min=60, burst=0, max_tunnels=1000, max_per_host=1000), clock=clock)
    admitted = [gate.admit("example.com") for _ in range(61)]
    assert admitted[:60] == [""] * 60 and admitted[60] == "rate limit for this host"
    assert gate.admit("example.org") == "", "another host has its own budget"
    clock.now += 1.0
    assert gate.admit("example.com") == "", "one more connection a second at 60 a minute"
    assert gate.admit("example.com") == "rate limit for this host"


def test_open_connection_caps_per_host_and_in_total():
    gate = egress.Gate(egress.Limits(rate_per_min=1000, burst=0, max_tunnels=3, max_per_host=2), clock=Clock())
    assert gate.admit("a.example") == "" and gate.admit("a.example") == ""
    assert gate.admit("a.example") == "too many open connections to this host"
    assert gate.admit("b.example") == ""
    assert gate.admit("c.example") == "too many open connections"
    gate.release("a.example")
    assert gate.admit("c.example") == ""


@pytest.mark.parametrize("method,target,expected", [
    ("CONNECT", "example.com:443", ("example.com", 443, "")),
    ("GET", "http://example.com/a?b=1", ("example.com", 80, "/a?b=1")),
    ("CONNECT", "example.com:22", None),
    ("CONNECT", "10.0.0.5:443", None),
    ("CONNECT", "[::1]:443", None),
    ("CONNECT", "169.254.169.254:80", None),
    ("GET", "http://user:pw@example.com/", None),
    ("GET", "https://example.com/", None),
    ("CONNECT", "localhost:443", None),
    ("CONNECT", "postgres:443", None),
    ("CONNECT", "-bad-.example.com:443", None),
])
def test_only_named_public_hosts_on_web_ports(method, target, expected):
    assert egress.parse_target(method, target) == expected


@pytest.mark.parametrize("address,public", [
    ("93.184.216.34", True), ("10.1.2.3", False), ("172.18.0.2", False), ("192.168.1.1", False),
    ("127.0.0.1", False), ("169.254.169.254", False), ("100.64.0.1", False), ("::1", False),
    ("::ffff:10.0.0.1", False), ("2606:4700::1111", True), ("fd00::1", False), ("224.0.0.1", False),
])
def test_resolved_addresses_must_be_public(address, public):
    assert egress.public_address(address) is public


def test_a_name_that_resolves_to_a_private_address_is_refused():
    async def scenario():
        with pytest.raises(PermissionError):
            await egress.resolve_public("localhost", 443)
    asyncio.run(scenario())


async def _request(port: int, head: bytes, then: bytes = b"") -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(head)
    await writer.drain()
    reply = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
    if then:
        writer.write(then)
        await writer.drain()
        reply += await asyncio.wait_for(reader.read(100), timeout=5)
    writer.close()
    return reply


def test_connect_tunnel_carries_bytes_and_refusals_are_answered():
    async def scenario():
        async def echo(reader, writer):
            data = await reader.read(100)
            writer.write(b"echo:" + data)
            await writer.drain()
            writer.close()
        upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
        upstream_port = upstream.sockets[0].getsockname()[1]
        dialled = []

        async def resolver(host, port):
            return "93.184.216.34"

        async def opener(address, port):
            dialled.append((address, port))
            return await asyncio.open_connection("127.0.0.1", upstream_port)

        proxy = egress.Proxy(egress.Limits(rate_per_min=1, burst=0), resolver=resolver, opener=opener)
        server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with upstream, server:
            ok = await _request(port, b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n", b"hello")
            assert ok.startswith(b"HTTP/1.1 200") and ok.endswith(b"echo:hello")
            assert dialled == [("93.184.216.34", 443)], "connects to the one address it resolved"
            limited = await _request(port, b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
            assert limited.startswith(b"HTTP/1.1 429")
            blocked = await _request(port, b"CONNECT 10.0.0.1:443 HTTP/1.1\r\n\r\n")
            assert blocked.startswith(b"HTTP/1.1 403")
            health = await _request(port, b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
            assert health.startswith(b"HTTP/1.1 200")
            assert proxy.gate.open_total == 0, "every admitted connection is released"
    asyncio.run(scenario())


def test_plain_http_is_forwarded_in_origin_form_without_proxy_headers():
    sent = egress.Proxy.origin_form("GET", "/a", version="HTTP/1.1",
                                    headers=["Host: example.com", "Proxy-Authorization: x", "Connection: keep-alive", ""])
    assert sent.startswith(b"GET /a HTTP/1.1\r\nHost: example.com\r\n")
    assert b"Proxy-Authorization" not in sent and sent.endswith(b"Connection: close\r\n\r\n")


def test_limits_come_from_settings(monkeypatch):
    monkeypatch.setenv("EGRESS_RATE_PER_MIN", "30")
    assert egress.Limits.from_env().rate_per_min == 30
    monkeypatch.setenv("EGRESS_RATE_PER_MIN", "0")
    with pytest.raises(ValueError):
        egress.Limits.from_env()


def test_pg_relay_passes_bytes_to_its_one_target_and_answers_health(monkeypatch):
    async def scenario():
        async def database(reader, writer):
            writer.write(b"db:" + await reader.read(100))
            await writer.drain()
            writer.close()
        upstream = await asyncio.start_server(database, "127.0.0.1", 0)
        target = ("127.0.0.1", upstream.sockets[0].getsockname()[1])
        server = relay.Relay(target, max_clients=1)
        listener = await asyncio.start_server(server.handle, "127.0.0.1", 0)
        probe = await asyncio.start_server(relay.health, "127.0.0.1", 0)
        async with upstream, listener, probe:
            reader, writer = await asyncio.open_connection("127.0.0.1", listener.sockets[0].getsockname()[1])
            writer.write(b"startup")
            await writer.drain()
            assert await asyncio.wait_for(reader.read(100), timeout=5) == b"db:startup"
            writer.close()
            r, w = await asyncio.open_connection("127.0.0.1", probe.sockets[0].getsockname()[1])
            w.write(b"GET /health HTTP/1.1\r\n\r\n")
            await w.drain()
            assert (await r.read(100)).startswith(b"HTTP/1.1 200")
            w.close()
    asyncio.run(scenario())
    monkeypatch.setenv("PG_RELAY_TARGET", "ep-example.neon.tech:5432")
    assert relay.target() == ("ep-example.neon.tech", 5432)
    monkeypatch.setenv("PG_RELAY_TARGET", "postgresql://user@host/db")
    with pytest.raises(SystemExit):
        relay.target()


def _backends(answers: dict[str, tuple[int, bytes]]):
    """Local HTTP backends: name -> (status, body). Returns name -> url and the servers to close."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    urls, servers = {}, []
    for name, (status, payload) in answers.items():
        class Backend(BaseHTTPRequestHandler):
            code, data = status, payload

            def do_GET(self):
                self.send_response(self.code)
                if 300 <= self.code < 400:
                    self.send_header("Location", "http://127.0.0.1:9/elsewhere")
                self.send_header("Content-Length", str(len(self.data)))
                self.end_headers()
                self.wfile.write(self.data)

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        urls[name] = f"http://127.0.0.1:{server.server_address[1]}/health"
    return urls, servers


def test_server_health_is_ok_only_while_every_backend_a_public_host_reaches_is():
    healthy = {"tank": (200, b'{"ok":true,"sha":"x"}'), "workspace": (200, b"fine"),
               "mcp": (200, b"{}"), "rig": (204, b"")}
    urls, servers = _backends(healthy)
    try:
        assert server_health.report(urls) == {"ok": True, "checks": {n: True for n in sorted(healthy)}}
        assert server_health.body(server_health.report(urls)).startswith(b'{"checks":')
        assert b'"ok":true' in server_health.body(server_health.report(urls)), "the monitor's expected body"
    finally:
        for server in servers:
            server.shutdown()
    for name, answer in {"workspace": (503, b""), "tank": (200, b'{"ok":false}'), "tank ": (200, b"not json"),
                         "mcp": (302, b""), "rig": (500, b"")}.items():
        urls, servers = _backends({**healthy, name.strip(): answer})
        try:
            result = server_health.report(urls)
        finally:
            for server in servers:
                server.shutdown()
        assert result["ok"] is False and result["checks"][name.strip()] is False, name
        assert set(result) == {"ok", "checks"}, "nothing from a backend's answer is passed on"
    urls, servers = _backends(healthy)
    for server in servers:
        server.shutdown()
        server.server_close()
    assert server_health.report(urls)["ok"] is False, "a backend that does not answer is down"


def test_server_health_defaults_cache_and_refuses_bad_settings():
    checks = server_health.parse_checks(server_health.DEFAULT_CHECKS)
    assert checks == {"signin": "http://trigger-signin-api:8080/debug/ready",
                      "login": "http://trigger-signin-login:3000/ui/v2/login/healthy",
                      "tank": "http://tank:8000/health", "workspace": "http://workspace:3000/api/health",
                      "mcp": "http://mcp:8000/health", "rig": "http://agent-rig:8000/health"}
    for bad in ("", "tank", "tank=https://tank/health", "no name=http://x/health"):
        with pytest.raises(SystemExit):
            server_health.parse_checks(bad)
    calls, clock = [], Clock()
    cached = server_health.Cached({"tank": "u"}, 5, check=lambda n, u: calls.append(n) or True, clock=clock)
    assert cached.get()["ok"] and cached.get()["ok"] and calls == ["tank"]
    clock.now = 5
    cached.get()
    assert calls == ["tank", "tank"], "a result older than the cache is asked again"


def test_auth_root_redirects_to_login_without_probing_backends():
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread

    with ThreadingHTTPServer(("127.0.0.1", 0), server_health.handler(None)) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            client = HTTPConnection(*server.server_address)
            client.request("GET", "/")
            response = client.getresponse()
            assert response.status == 302
            assert response.getheader("Location") == "/ui/v2/login/"
            assert response.read() == b""
            client.close()
        finally:
            server.shutdown()
            thread.join()
