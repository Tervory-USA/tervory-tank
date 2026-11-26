"""Private path from LiteLLM to the GPU server (servers a and b, compose profile tervor-gpu).

LiteLLM calls http://tervor-gpu:8000/v1 on this server. This relay sends the request to the
GPU server's tunnel host over HTTPS with the Cloudflare Access service-token headers; Access
lets nothing else through, and the GPU tunnel routes only these paths to vLLM, which checks its
own bearer key as well. vLLM's admin paths (adapter load and unload) are never relayed.

  GPU_RELAY_HOST            the GPU server's tunnel host (TERVOR_GPU_HOST)
  GPU_RELAY_ACCESS_ID       Access service token client id (TERVOR_GPU_ACCESS_CLIENT_ID)
  GPU_RELAY_ACCESS_SECRET   Access service token secret (TERVOR_GPU_ACCESS_CLIENT_SECRET)

GET /health on port 8081 answers 200 while the relay accepts connections. Standard library only.
"""
from __future__ import annotations

import asyncio
import os
import re
import ssl

ALLOWED = re.compile(rb"(GET /v1/models|POST /v1/chat/completions|POST /v1/completions) HTTP/1\.[01]\Z")
HOP = {b"host", b"connection", b"keep-alive", b"proxy-connection", b"te", b"trailer", b"upgrade",
       b"content-length", b"cf-access-client-id", b"cf-access-client-secret"}
MAX_HEAD = 64 * 1024
MAX_BODY = 32 * 1024 * 1024


def settings(env=os.environ) -> tuple[str, str, str]:
    host = env.get("GPU_RELAY_HOST", "").strip()
    access_id, secret = env.get("GPU_RELAY_ACCESS_ID", "").strip(), env.get("GPU_RELAY_ACCESS_SECRET", "").strip()
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", host):
        raise SystemExit("TERVOR_GPU_HOST must be the GPU server's tunnel host name")
    if not access_id or not secret:
        raise SystemExit("TERVOR_GPU_ACCESS_CLIENT_ID and TERVOR_GPU_ACCESS_CLIENT_SECRET must be set")
    return host, access_id, secret


async def _tls(host: str):
    return await asyncio.open_connection(host, 443, ssl=ssl.create_default_context(), server_hostname=host)


async def _reply(writer, status: bytes) -> None:
    writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    try:
        await writer.drain()
    finally:
        writer.close()


class Relay:
    def __init__(self, host: str, access_id: str, secret: str, *, opener=None) -> None:
        self.host, self.access_id, self.secret = host, access_id, secret
        self.opener = opener or (lambda: _tls(host))

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return
        lines = head[:-4].split(b"\r\n")
        if len(head) > MAX_HEAD or not ALLOWED.fullmatch(lines[0]):
            await _reply(writer, b"404 Not Found")
            return
        headers, length = [], 0
        for line in lines[1:]:
            name, sep, value = line.partition(b":")
            key = name.strip().lower()
            if not sep:
                await _reply(writer, b"400 Bad Request")
                return
            if key == b"transfer-encoding":
                await _reply(writer, b"411 Length Required")
                return
            if key == b"content-length":
                if not value.strip().isdigit():
                    await _reply(writer, b"400 Bad Request")
                    return
                length = int(value.strip())
            elif key not in HOP:
                headers.append(name.strip() + b": " + value.strip())
        if length > MAX_BODY:
            await _reply(writer, b"413 Content Too Large")
            return
        try:
            body = await asyncio.wait_for(reader.readexactly(length), timeout=60) if length else b""
            up_reader, up_writer = await asyncio.wait_for(self.opener(), timeout=15)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, OSError):
            await _reply(writer, b"502 Bad Gateway")
            return
        up_writer.write(b"\r\n".join([
            lines[0], b"Host: " + self.host.encode(), b"CF-Access-Client-Id: " + self.access_id.encode(),
            b"CF-Access-Client-Secret: " + self.secret.encode(), *headers,
            b"Content-Length: " + str(length).encode(), b"Connection: close", b"", b""]) + body)
        try:
            await up_writer.drain()
            # The answer streams back untouched apart from Connection, so LiteLLM never reuses it.
            reply = await asyncio.wait_for(up_reader.readuntil(b"\r\n\r\n"), timeout=900)
            kept = [line for line in reply[:-4].split(b"\r\n")
                    if line.split(b":", 1)[0].strip().lower() not in (b"connection", b"keep-alive")]
            writer.write(b"\r\n".join([*kept, b"Connection: close", b"", b""]))
            while data := await up_reader.read(65536):
                writer.write(data)
                await writer.drain()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            pass
        finally:
            up_writer.close()
            writer.close()


async def health(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        line = await asyncio.wait_for(reader.readline(), timeout=5)
    except (asyncio.TimeoutError, ConnectionError):
        writer.close()
        return
    await _reply(writer, b"200 OK" if line.startswith(b"GET /health ") else b"404 Not Found")


async def main() -> None:
    relay = Relay(*settings())
    servers = [await asyncio.start_server(relay.handle, "0.0.0.0", 8000, limit=MAX_HEAD + 1),
               await asyncio.start_server(health, "0.0.0.0", 8081)]
    print(f"GPU relay on 8000 -> https://{relay.host} (Access service token), health on 8081", flush=True)
    await asyncio.gather(*(server.serve_forever() for server in servers))


if __name__ == "__main__":
    asyncio.run(main())
