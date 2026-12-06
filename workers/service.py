"""The worker server: runs window agent jobs in sealed containers and serves a loopback status page.

The old Aider issue and chat-build workers were dropped (founder decision, 1 Dec 2026).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
from pathlib import Path
from typing import Any

import httpx

from workers import status_page
from workers.redact import install as install_redact
from workers.redact import redact
from workers.settings import Settings, SettingsError, from_env
from workers.tank_status import HEARTBEAT_S, LastError, TankControl

log = logging.getLogger("workers")


def update_pending(settings: Settings) -> bool:
    """workers/updater.py leaves UPDATE_PENDING next to the code while it waits for a task."""
    return (Path(settings.code_dir).parent / "UPDATE_PENDING").exists()


def split(result: tuple[Any, ...]) -> tuple[int, str, str]:
    """(code, stdout, stderr) from a runner. Older runners return (code, output)."""
    if len(result) == 3:
        return int(result[0]), str(result[1] or ""), str(result[2] or "")
    return int(result[0]), str(result[1] or ""), ""


def joined(stdout: str, stderr: str) -> str:
    return "\n".join(part for part in (stdout.rstrip(), stderr.rstrip()) if part)


def scrub(text: str, *secrets_: str) -> str:
    for value in secrets_:
        if value and len(value) >= 8:
            text = text.replace(value, "[redacted]")
    return text


def podman_tail(output: str | None, lines: int = 20) -> str:
    """The last lines of podman's output, redacted, for the log."""
    tail = (output or "").rstrip().splitlines()[-lines:]
    return redact("\n".join(tail)) or "(no output)"


def tank_hosts(settings: Settings) -> list[tuple[str, str]]:
    """Give the task container the Tank address the service can already reach."""
    host = settings.tank_host
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, settings.tank_port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise RuntimeError("Tank did not resolve on the private link") from exc
        address = infos[0][4][0]
        ipaddress.ip_address(address)
        return [(host, address)]
    return []


class Runner:
    async def __call__(
        self,
        argv: list[str],
        *,
        timeout_s: int,
        kill: list[str] | None = None,
    ) -> tuple[int, str, str]:
        """Returns (exit code, stdout, stderr). stdout carries WORKER_RESULT; stderr is kept for failures."""
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            raw, err = await asyncio.wait_for(process.communicate(), timeout=timeout_s)
        except asyncio.TimeoutError:
            if kill:
                killer = await asyncio.create_subprocess_exec(*kill, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await killer.wait()
            process.kill()
            await process.communicate()
            raise RuntimeError("task timed out") from None
        return (
            process.returncode or 0,
            raw.decode("utf-8", errors="replace"),
            (err or b"").decode("utf-8", errors="replace"),
        )


async def serve(settings: Settings) -> None:
    install_redact()
    records: list[dict[str, Any]] = []
    window_service: Any = None
    last_error = LastError()
    log.addHandler(last_error)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError):
            writer.close()
            return
        line = request.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        parts = line.split(" ")
        method, path = (parts[0], parts[1]) if len(parts) >= 2 else ("", "/")
        path = path.split("?", 1)[0]
        if method != "GET":
            body, status, kind = b"Method not allowed\n", "405 Method Not Allowed", "text/plain"
        elif path == "/health":
            body = (json.dumps({"ok": True, "busy": bool(window_service and window_service.busy)}) + "\n").encode()
            status, kind = "200 OK", "application/json"
        elif path == "/workers":
            body = status_page.render(records).encode()
            status, kind = "200 OK", "text/html; charset=utf-8"
        elif path == "/workers.json":
            body = json.dumps(records).encode()
            status, kind = "200 OK", "application/json"
        else:
            body, status, kind = b"Not found\n", "404 Not Found", "text/plain"
        header = (
            f"HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
        ).encode()
        writer.write(header + body)
        await writer.drain()
        writer.close()

    # Loopback only. On the Boston host nothing else should reach the status page.
    server = await asyncio.start_server(handle, "127.0.0.1", settings.service_port)
    log.info("workers listening on 127.0.0.1:%s", settings.service_port)
    async with httpx.AsyncClient(timeout=60) as client:
        control = TankControl(settings, client)
        from workers.window_agent.service import WindowJobs
        window_service = WindowJobs(settings, control, client)
        window_jobs = asyncio.create_task(window_service.serve())
        window_jobs.add_done_callback(lambda task: log.warning("Window job poller stopped") if not task.cancelled() and task.exception() else None)

        async def beat() -> None:
            while True:
                await control.paused()
                await control.heartbeat(issue=None, last_error=last_error.line)
                await asyncio.sleep(HEARTBEAT_S)

        asyncio.create_task(beat())
        async with server:
            await server.serve_forever()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    install_redact()
    try:
        settings = from_env()
    except SettingsError as exc:
        raise SystemExit(str(exc)) from None
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
