"""Postgres relay for the new servers (founder, 25 Nov 2026).

Postgres is managed (Neon). The rooms keep their sealed corridors with no internet, and
they reach the database at postgres:5432 exactly as before; this relay is the only thing
on those corridors that can leave the server, and it can reach one place only: the
managed database named by PG_RELAY_TARGET (host:port). Bytes are relayed untouched, so
TLS runs end to end between each client and Neon (the client's sslmode decides).

  PG_RELAY_TARGET        host:port of the managed database (required)
  PG_RELAY_MAX_CLIENTS   open client connections in total (default 200)

GET /health on port 8081 answers 200 while the relay accepts connections. It never dials
the database, so health checks do not keep a scale-to-zero compute awake.
Standard library only.
"""
from __future__ import annotations

import asyncio
import os


def target() -> tuple[str, int]:
    raw = os.environ.get("PG_RELAY_TARGET", "").strip()
    host, sep, port = raw.rpartition(":")
    if not sep or not host or not port.isdigit() or "/" in host or "@" in host:
        raise SystemExit("PG_RELAY_TARGET must be host:port of the managed Postgres")
    return host, int(port)


class Relay:
    def __init__(self, upstream: tuple[str, int], max_clients: int, *, opener=asyncio.open_connection) -> None:
        self.upstream = upstream
        self.max_clients = max_clients
        self.open = 0
        self.opener = opener

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.open >= self.max_clients:
            writer.close()
            return
        self.open += 1
        try:
            try:
                up_reader, up_writer = await asyncio.wait_for(self.opener(*self.upstream), timeout=15)
            except (OSError, asyncio.TimeoutError):
                writer.close()
                return
            await relay(reader, writer, up_reader, up_writer)
        finally:
            self.open -= 1


async def relay(reader, writer, up_reader, up_writer) -> None:
    async def pump(source, sink) -> None:
        while data := await source.read(65536):
            sink.write(data)
            await sink.drain()

    tasks = [asyncio.ensure_future(pump(reader, up_writer)), asyncio.ensure_future(pump(up_reader, writer))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        up_writer.close()
        writer.close()


async def health(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        line = await asyncio.wait_for(reader.readline(), timeout=5)
    except (asyncio.TimeoutError, ConnectionError):
        writer.close()
        return
    ok = line.startswith(b"GET /health ")
    status = b"200 OK" if ok else b"404 Not Found"
    writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    try:
        await writer.drain()
    except ConnectionError:
        pass
    writer.close()


async def main() -> None:
    relay_server = Relay(target(), int(os.environ.get("PG_RELAY_MAX_CLIENTS", "200")))
    pg = await asyncio.start_server(relay_server.handle, host="0.0.0.0", port=5432)
    probe = await asyncio.start_server(health, host="0.0.0.0", port=8081)
    async with pg, probe:
        await asyncio.gather(pg.serve_forever(), probe.serve_forever())


if __name__ == "__main__":
    asyncio.run(main())
