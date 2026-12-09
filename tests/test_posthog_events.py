"""Offline tests for Tank's PostHog server events middleware (no live PostHog)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tank"))

from posthog_events import PosthogEventsMiddleware, product_for, sender_from_env


class Recorder:
    def __init__(self):
        self.events = []

    def put(self, event):
        self.events.append(event)


def app_with(recorder):
    app = FastAPI()

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/v1/agents/rig/items/{item_id}")
    async def item(item_id: str):
        return {"id": item_id}

    @app.post("/v1/zenas/matters/{matter_id}/notes")
    async def note(matter_id: str):
        return {"ok": True}

    @app.get("/v1/broken")
    async def broken():
        raise RuntimeError("secret customer text must not leave Tank")

    @app.get("/v1/unavailable")
    async def unavailable():
        raise HTTPException(503, "down")

    app.add_middleware(PosthogEventsMiddleware, sender=recorder, region="us-east", environ={})
    return app


def test_off_without_key():
    assert sender_from_env({}) is None
    assert sender_from_env({"POSTHOG_PROJECT_API_KEY": "phc_test"}) is not None


def test_reads_and_health_are_not_sent():
    recorder = Recorder()
    client = TestClient(app_with(recorder))
    assert client.get("/health").status_code == 200
    assert client.get("/v1/agents/rig/items/abc").status_code == 200
    assert recorder.events == []


def test_write_sends_template_not_raw_path_and_opaque_id():
    recorder = Recorder()
    client = TestClient(app_with(recorder))
    response = client.post("/v1/zenas/matters/m-123/notes?q=private",
                           headers={"x-tervory-tenant": "t1", "x-tervory-user": "alice@example.com"})
    assert response.status_code == 200
    (event,) = recorder.events
    assert event["event"] == "tank.api_call"
    props = event["properties"]
    assert props["route"] == "/v1/zenas/matters/{matter_id}/notes"
    assert props["product"] == "zenas" and props["status"] == 200 and props["method"] == "POST"
    text = repr(event)
    assert "m-123" not in text and "private" not in text and "alice" not in text
    assert event["distinct_id"].startswith("ph_")


def test_unhandled_exception_goes_to_error_tracking_without_message():
    recorder = Recorder()
    client = TestClient(app_with(recorder), raise_server_exceptions=False)
    assert client.get("/v1/broken").status_code == 500
    names = [e["event"] for e in recorder.events]
    assert names == ["tank.api_call", "$exception"]
    exc = recorder.events[1]["properties"]["$exception_list"][0]
    assert exc["type"] == "RuntimeError"
    assert "secret" not in repr(recorder.events)
    assert recorder.events[1]["properties"]["$process_person_profile"] is False
    assert all(f["filename"].startswith("tests/") for f in exc["stacktrace"]["frames"])


def test_server_error_status_is_sent_for_reads():
    recorder = Recorder()
    client = TestClient(app_with(recorder))
    assert client.get("/v1/unavailable").status_code == 503
    (event,) = recorder.events
    assert event["properties"]["status"] == 503


@pytest.mark.parametrize("route,product", [
    ("/v1/agents/rig/forge/claim", "rig"),
    ("/v1/access/zinzan/shopify/claim", "zinzan"),
    ("/v1/vaults/{vault}/secrets", "secrets"),
    ("/v1/vaults/ghost.vault/autumbra/alerts", "ghost"),
    ("/v1/developer/route", "developer"),
    ("unmatched", "unmatched"),
])
def test_product_for(route, product):
    assert product_for(route) == product
