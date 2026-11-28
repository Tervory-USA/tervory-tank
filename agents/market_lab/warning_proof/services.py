"""Real Tank, Market Lab and Tiger processes on a disposable local Postgres."""

from __future__ import annotations

import asyncio
import http.client
import os
import secrets
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "agents/market_lab"), str(ROOT / "agents/_chassis")]
from chassis.roles import apply_roles
from fixture_proof.server import database_url, free_port, wait_ready
from warning_proof.seed import seed


async def proof_logins():
    target = urlsplit(database_url())
    password = secrets.token_hex(32)
    admin_password = secrets.token_hex(32)
    tank_password = secrets.token_hex(32)
    conn = await asyncpg.connect(target.geturl())
    try:
        async with conn.transaction():
            await apply_roles(conn, {"AGENT_DB_PASSWORD_TIGER": password})
        # The pinned migration manages its own transaction.
        migration = ROOT / "db/migrations/tenant_rls/agent_tiger.sql"
        await conn.execute(migration.read_text())
        async with conn.transaction():
            # Enabling room RLS also requires Tank to separate tenant traffic from bootstrap.
            await conn.execute("""DO $$ BEGIN
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'warning_proof_tank') THEN
                    CREATE ROLE warning_proof_tank LOGIN NOBYPASSRLS;
                END IF;
                END $$""")
            for role, secret in (("warning_proof_tank", tank_password), ("agent_tiger_admin", admin_password)):
                statement = await conn.fetchval(
                    "SELECT format('ALTER ROLE %I PASSWORD %L', $1::text, $2::text)", role, secret
                )
                await conn.execute(statement)
            await conn.execute((ROOT / "tank/schema.sql").read_text())
            await conn.execute("""GRANT USAGE ON SCHEMA tank TO warning_proof_tank;
                GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA tank TO warning_proof_tank;
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA tank TO warning_proof_tank""")
            bootstrap_role = await conn.fetchval("SELECT current_user")
            await conn.execute("""DO $$ BEGIN
                EXECUTE format('GRANT CONNECT ON DATABASE %I TO agent_tiger, agent_tiger_admin, warning_proof_tank', current_database());
                END $$""")
    finally:
        await conn.close()
    host = target.netloc.rsplit("@", 1)[-1]
    tank_env = {
        "DATABASE_URL": target._replace(netloc=f"warning_proof_tank:{tank_password}@{host}").geturl(),
        "TANK_ADMIN_DATABASE_URL": target.geturl(),
        "TANK_RLS_ADMIN_ROLE": bootstrap_role,
    }
    return tank_env, {
        "DATABASE_URL": target._replace(netloc=f"agent_tiger:{password}@{host}").geturl(),
        "CHASSIS_RLS_ADMIN_ROLE": "agent_tiger_admin",
        "CHASSIS_ADMIN_DATABASE_URL": target._replace(netloc=f"agent_tiger_admin:{admin_password}@{host}").geturl(),
    }


@contextmanager
def services(*, log=None, api_port=None, seed_data=True):
    database_url()
    if seed_data:
        asyncio.run(seed())
    tank_logins, tiger_env = asyncio.run(proof_logins())
    ports = {"agent-market-lab:8000": free_port(), "agent-tiger:8000": free_port()}
    api_port = api_port or free_port()

    class Corridor(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def forward(self):
            target = urlsplit(self.path)
            if target.scheme != "http" or target.netloc not in ports:
                self.send_error(502, "Only declared local room corridors are available")
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            connection = http.client.HTTPConnection(
                "127.0.0.1", ports[target.netloc], timeout=130
            )
            try:
                connection.request(
                    self.command,
                    target.path + ("?" + target.query if target.query else ""),
                    body,
                    {
                        "content-type": "application/json",
                        "x-tank-key": self.headers.get("x-tank-key", ""),
                    },
                )
                response = connection.getresponse()
                data = response.read()
                self.send_response(response.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            finally:
                connection.close()

        do_POST = forward
        do_GET = forward

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Corridor)
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            [
                str(ROOT / "tank"),
                str(ROOT / "agents/market_lab"),
                str(ROOT / "agents/_chassis"),
                # Tiger's alert_email imports agents.rig.rigbox.reserve (#365); its image
                # copies that file to /app/agents/rig/rigbox/, so the repo root plays /app.
                str(ROOT),
            ]
        ),
        "TANK_API_KEY": secrets.token_hex(32),
        "TANK_KEY_MARKET_LAB": secrets.token_hex(32),
        "LITELLM_MASTER_KEY": secrets.token_hex(32),
        "REDIS_URL": "redis://127.0.0.1:1/0",
        "TANK_URL": f"http://127.0.0.1:{api_port}",
        "NEXT_TELEMETRY_DISABLED": "1",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "TANK_REGION": "us-east",
    }
    for key in list(env):
        if key.startswith(("TRIGGER_SIGNIN_", "TRIGGER_SIGNIN_")) or key in {
            "FRED_API_KEY",
            "CENSUS_API_KEY",
            "LEGISCAN_API_KEY",
            "EIA_API_KEY",
            "NOAA_TOKEN",
            "FEEDS_FIXTURES",
        }:
            env.pop(key)
    children = []
    try:
        for name, port in ports.items():
            room = "market_lab" if name.startswith("agent-market") else "tiger"
            cmd = [
                sys.executable,
                "-m",
                "uvicorn",
                "app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
            ]
            if room == "market_lab":
                cmd += ["--lifespan", "off"]
            room_key = env["TANK_KEY_MARKET_LAB"] if room == "market_lab" else secrets.token_hex(32)
            if room == "tiger":
                env["TANK_KEY_TIGER"] = room_key
            child = subprocess.Popen(
                cmd,
                cwd=ROOT / "agents" / room,
                env={
                    **env,
                    **(tiger_env if room == "tiger" else {}),
                    "AGENT_NAME": room,
                    "TANK_KEY": room_key,
                },
                stdout=log,
                stderr=log,
            )
            children.append(child)
            if room == 'market_lab':
                wait_ready(f"http://127.0.0.1:{port}/market/settings", child, headers={'X-Tank-Key': env['TANK_KEY_MARKET_LAB']})
            else:
                wait_ready(f"http://127.0.0.1:{port}/health", child, headers={"X-Tank-Key": room_key})
        tank_env = {
            **env,
            **tank_logins,
            "HTTP_PROXY": f"http://127.0.0.1:{proxy.server_port}",
            "http_proxy": f"http://127.0.0.1:{proxy.server_port}",
        }
        child = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(api_port),
                "--no-access-log",
            ],
            cwd=ROOT / "tank",
            env=tank_env,
            stdout=log,
            stderr=log,
        )
        children.append(child)
        wait_ready(env["TANK_URL"] + "/health", child)
        yield env
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        proxy.shutdown()
        proxy.server_close()
        thread.join(timeout=2)
