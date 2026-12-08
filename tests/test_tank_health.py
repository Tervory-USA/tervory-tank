"""Tank /health reports the image SHA, and Coolify can check that endpoint.

No database and no network. Coolify marks a compose stack running:unknown when
any running service has no health check, so every long-running service has one.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://x:y@localhost/z")
os.environ.setdefault("LITELLM_MASTER_KEY", "test")
os.environ.setdefault("TANK_API_KEY", "test")

import pytest
import yaml

import main

ROOT = Path(__file__).resolve().parents[1]


class _Conn:
    async def fetchval(self, query: str) -> int:
        assert query == "SELECT 1"
        return 1

    async def __aenter__(self) -> _Conn:
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class _Pool:
    def acquire(self) -> _Conn:
        return _Conn()


QDRANT_IMAGE = "qdrant/qdrant:v1.20.0@sha256:9bfc89f9914fc14876a88c05270685921a55b8877b254a98bcc1cc2f0a424cd2"

def test_health_includes_sha(monkeypatch) -> None:
    monkeypatch.setenv("TANK_GIT_SHA", "abc1234")
    monkeypatch.setattr(main, "pool", lambda: _Pool())
    body = asyncio.run(main.health())
    assert body["ok"] is True
    assert body["region"]
    assert body["sha"] == "abc1234"


def test_health_sha_falls_back_to_coolify_runtime_commit(monkeypatch) -> None:
    sha = "5d954e96dcaf946d16251b102f7e2c9a5222b94c"
    monkeypatch.delenv("TANK_GIT_SHA", raising=False)
    monkeypatch.setenv("SOURCE_COMMIT", sha.upper())
    monkeypatch.setattr(main, "pool", lambda: _Pool())
    assert asyncio.run(main.health())["sha"] == sha


def test_baked_sha_wins_over_runtime_commit(monkeypatch) -> None:
    monkeypatch.setenv("TANK_GIT_SHA", "abc1234")
    monkeypatch.setenv("SOURCE_COMMIT", "5d954e96dcaf946d16251b102f7e2c9a5222b94c")
    assert main.tank_sha() == "abc1234"


@pytest.mark.parametrize("value", ["", "unknown", "HEAD", "not-a-sha", "abc"])
def test_values_that_are_not_commits_read_as_unknown(monkeypatch, value) -> None:
    monkeypatch.setenv("TANK_GIT_SHA", value)
    monkeypatch.setenv("SOURCE_COMMIT", value)
    assert main.tank_sha() == "unknown"


def test_health_sha_is_unknown_when_unset(monkeypatch) -> None:
    monkeypatch.delenv("TANK_GIT_SHA", raising=False)
    monkeypatch.delenv("SOURCE_COMMIT", raising=False)
    monkeypatch.setattr(main, "pool", lambda: _Pool())
    body = asyncio.run(main.health())
    assert body["sha"] == "unknown"


def test_compose_healthcheck_targets_tank_health() -> None:
    dockerfile = (ROOT / "tank" / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG SOURCE_COMMIT=" in dockerfile
    assert "ENV TANK_GIT_SHA=" in dockerfile
    for name in ("docker-compose.yml", "docker-compose.za.yml"):
        compose = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
        services = compose["services"]
        command = " ".join(services["tank"]["healthcheck"]["test"])
        assert "http://127.0.0.1:8000/health" in command
        # Referencing ${SOURCE_COMMIT} makes Coolify create an empty app variable that
        # hides the commit Coolify injects at run time (/health said "unknown", 31 Oct).
        assert "SOURCE_COMMIT" not in services["tank"]["build"]["args"]
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "${SOURCE_COMMIT" not in text and "$SOURCE_COMMIT" not in text
        assert services["tank"]["build"]["args"]["GIT_SHA"] == "${GIT_SHA:-}"
        for service, spec in services.items():
            if spec.get("exclude_from_hc") is True:
                continue
            assert "healthcheck" in spec, f"{name} {service} has no health check"
    boston = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    south_africa = yaml.safe_load((ROOT / "docker-compose.za.yml").read_text(encoding="utf-8"))
    assert boston["services"]["qdrant"]["image"] == QDRANT_IMAGE
    assert south_africa["services"]["qdrant"]["image"] == QDRANT_IMAGE


def test_health_reports_the_server_release_id(monkeypatch) -> None:
    monkeypatch.setattr(main, "pool", lambda: _Pool())
    monkeypatch.setenv("RELEASE_ID", "0123456789ABCDEF")
    assert asyncio.run(main.health())["release"] == "0123456789abcdef"
    for value in ("", "not-a-release", "0123"):
        monkeypatch.setenv("RELEASE_ID", value)
        assert asyncio.run(main.health())["release"] == ""
    monkeypatch.delenv("RELEASE_ID")
    assert asyncio.run(main.health())["release"] == ""


def test_documentation_routes_closed_by_default():
    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
