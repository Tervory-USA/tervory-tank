"""Crawler egress proxy for the new servers (founder, 25 Nov 2026).

Every crawler (Tiger's browser, the market researcher, the rooms' browser gateways) sits on
an internal network and reaches the public web only through this proxy, so the provider
never sees an unbounded burst from one box (Boston was suspended on 9 Nov after a
deploy/scan storm). Limits, all set by settings with safe defaults:

  EGRESS_RATE_PER_MIN    new connections per destination host per minute (default 60)
  EGRESS_BURST           short burst allowed per host above the steady rate (default 10)
  EGRESS_MAX_TUNNELS     open connections in total (default 64)
  EGRESS_MAX_PER_HOST    open connections to one host (default 6)
  EGRESS_MAX_SECONDS     longest life of one connection (default 300)
  EGRESS_IDLE_SECONDS    a connection with no bytes either way for this long closes (default 60)

Only ports 80 and 443. The name is resolved once and every answer must be a public
address; the proxy connects to that address and never resolves again, so a crawler cannot
use it to reach the servers' own network, the metadata service or another container.
TLS stays end to end: CONNECT tunnels bytes and never reads them. Plain http:// requests
in absolute form are forwarded with the request line rewritten to origin form.
GET /health (origin form) answers 200 for the container health check.
Standard library only.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlsplit

ALLOWED_PORTS = frozenset({80, 443})
MAX_HEADER_BYTES = 16 * 1024


def setting(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    value = int(raw)
    if value <= 0:
        raise ValueError(f"{name} must be a positive whole number")
    return value


@dataclass
class Limits:
    rate_per_min: int = 60
    burst: int = 10
    max_tunnels: int = 64
    max_per_host: int = 6
    max_seconds: int = 300
    idle_seconds: int = 60

    @classmethod
    def from_env(cls) -> "Limits":
        return cls(setting("EGRESS_RATE_PER_MIN", 60), setting("EGRESS_BURST", 10),
                   setting("EGRESS_MAX_TUNNELS", 64), setting("EGRESS_MAX_PER_HOST", 6),
                   setting("EGRESS_MAX_SECONDS", 300), setting("EGRESS_IDLE_SECONDS", 60))


@dataclass
class Bucket:
    tokens: float
    stamp: float


@dataclass
class Gate:
    """Admission: per-host token bucket, per-host and total open-connection caps."""
    limits: Limits
    clock: Callable[[], float] = time.monotonic
    buckets: dict[str, Bucket] = field(default_factory=dict)
    open_per_host: dict[str, int] = field(default_factory=dict)
    open_total: int = 0

    def admit(self, host: str) -> str:
        """'' when admitted (the caller must release(host) later), else the refusal reason."""
        now = self.clock()
        capacity = float(self.limits.burst + self.limits.rate_per_min)
        bucket = self.buckets.get(host)
        if bucket is None:
            bucket = self.buckets[host] = Bucket(capacity, now)
        bucket.tokens = min(capacity, bucket.tokens + (now - bucket.stamp) * self.limits.rate_per_min / 60.0)
        bucket.stamp = now
        if self.open_total >= self.limits.max_tunnels:
            return "too many open connections"
        if self.open_per_host.get(host, 0) >= self.limits.max_per_host:
            return "too many open connections to this host"
        if bucket.tokens < 1.0:
            return "rate limit for this host"
        bucket.tokens -= 1.0
        self.open_total += 1
        self.open_per_host[host] = self.open_per_host.get(host, 0) + 1
        return ""

    def release(self, host: str) -> None:
        self.open_total = max(0, self.open_total - 1)
        left = self.open_per_host.get(host, 1) - 1
        if left > 0:
            self.open_per_host[host] = left
        else:
            self.open_per_host.pop(host, None)
        if len(self.buckets) > 10_000:
            # Forget hosts whose bucket is full again; their next connection starts fresh.
            capacity = float(self.limits.burst + self.limits.rate_per_min)
            now = self.clock()
            for name, item in list(self.buckets.items()):
                refilled = item.tokens + (now - item.stamp) * self.limits.rate_per_min / 60.0
                if refilled >= capacity and name not in self.open_per_host:
                    del self.buckets[name]


def public_address(raw: str) -> bool:
    try:
        address = ipaddress.ip_address(raw.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


def valid_host(host: str) -> bool:
    if not host or len(host) > 253 or host.endswith("."):
        return False
    labels = host.split(".")
    return len(labels) >= 2 and all(
        0 < len(label) <= 63 and label.replace("-", "").isalnum() and not label.startswith("-")
        for label in labels)


def parse_target(method: str, target: str) -> tuple[str, int, str] | None:
    """(host, port, origin-form path) for an allowed request, else None."""
    if method == "CONNECT":
        host, sep, port_text = target.rpartition(":")
        if not sep or not port_text.isdigit():
            return None
        host, port, path = host.strip("[]").lower(), int(port_text), ""
    else:
        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.hostname or parts.username or parts.password:
            return None
        host, port = parts.hostname.lower(), parts.port or 80
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    if port not in ALLOWED_PORTS:
        return None
    try:
        ipaddress.ip_address(host)
        return None  # names only: a literal address skips the public-address rule's intent
    except ValueError:
        pass
    if not valid_host(host):
        return None
    return host, port, path


async def resolve_public(host: str, port: int) -> str:
    """One lookup; every answer must be public. Returns the first address."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [info[4][0] for info in infos]
    if not addresses or not all(public_address(a) for a in addresses):
        raise PermissionError("destination is not a public address")
    return addresses[0]


class Proxy:
    def __init__(self, limits: Limits, *, resolver=resolve_public, opener=asyncio.open_connection) -> None:
        self.limits = limits
        self.gate = Gate(limits)
        self.resolver = resolver
        self.opener = opener

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3:
            await self.reply(writer, 400, "bad request")
            return
        method, target, _version = parts
        if method == "GET" and target == "/health":
            await self.reply(writer, 200, "ok")
            return
        parsed = parse_target(method, target)
        if parsed is None:
            await self.reply(writer, 403, "destination not allowed")
            return
        host, port, path = parsed
        refusal = self.gate.admit(host)
        if refusal:
            await self.reply(writer, 429, refusal)
            return
        try:
            try:
                address = await asyncio.wait_for(self.resolver(host, port), timeout=10)
                upstream_reader, upstream_writer = await asyncio.wait_for(self.opener(address, port), timeout=15)
            except PermissionError:
                await self.reply(writer, 403, "destination not allowed")
                return
            except (OSError, asyncio.TimeoutError):
                await self.reply(writer, 502, "destination unreachable")
                return
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
            else:
                upstream_writer.write(self.origin_form(method, path, version="HTTP/1.1", headers=lines[1:]))
                await upstream_writer.drain()
            await self.splice(reader, writer, upstream_reader, upstream_writer)
        finally:
            self.gate.release(host)

    @staticmethod
    def origin_form(method: str, path: str, *, version: str, headers: list[str]) -> bytes:
        kept = [h for h in headers if h and not h.lower().startswith(("proxy-", "connection:", "keep-alive:"))]
        return (f"{method} {path} {version}\r\n" + "".join(f"{h}\r\n" for h in kept)
                + "Connection: close\r\n\r\n").encode("latin-1")

    async def splice(self, reader, writer, upstream_reader, upstream_writer) -> None:
        deadline = time.monotonic() + self.limits.max_seconds

        async def pump(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                data = await asyncio.wait_for(source.read(65536), timeout=min(left, self.limits.idle_seconds))
                if not data:
                    return
                sink.write(data)
                await sink.drain()

        tasks = [asyncio.ensure_future(pump(reader, upstream_writer)),
                 asyncio.ensure_future(pump(upstream_reader, writer))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for stream in (upstream_writer, writer):
                stream.close()

    @staticmethod
    async def reply(writer: asyncio.StreamWriter, status: int, text: str) -> None:
        reasons = {200: "OK", 400: "Bad Request", 403: "Forbidden", 429: "Too Many Requests",
                   502: "Bad Gateway"}
        body = text.encode()
        writer.write(f"HTTP/1.1 {status} {reasons[status]}\r\nContent-Type: text/plain\r\n"
                     f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        try:
            await writer.drain()
        except ConnectionError:
            pass
        writer.close()


async def serve(port: int) -> None:
    proxy = Proxy(Limits.from_env())
    server = await asyncio.start_server(proxy.handle, host="0.0.0.0", port=port, limit=MAX_HEADER_BYTES)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve(int(os.environ.get("EGRESS_PORT", "3128"))))
