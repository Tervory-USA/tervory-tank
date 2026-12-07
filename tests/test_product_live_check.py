"""Tiger and Market Lab live checks: offline, against a fake Tank."""
import importlib
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "scripts"))
live = importlib.import_module("product_live_check")

TENANT = "11111111-1111-1111-1111-111111111111"
URL = "https://customnation.co.za/products/example"
START = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def tank(watches, reads, *, created=None):
    calls = []

    def call(method, path, body):
        calls.append((method, path, body))
        if method == "GET" and path.startswith("/v1/tiger/watchlist"):
            return 200, {"watches": watches}
        if method == "POST" and path == "/v1/tiger/watchlist":
            return 201, created or {**body, "id": "w"}
        if method == "GET" and path.startswith("/v1/tiger/observations"):
            return 200, {"observations": reads.pop(0) if len(reads) > 1 else reads[0]}
        raise AssertionError(path)
    return call, calls


def good(ts):
    return {"ts": ts.isoformat(), "method": "jsonld", "product_name": "Item", "price": "199.00",
            "currency": "ZAR", "availability": "InStock"}


def test_tiger_adds_a_watch_once_and_passes_on_a_fresh_complete_read():
    clock = Clock()
    call, calls = tank([], [[], [good(START + timedelta(minutes=5))]])
    result = live.tiger(call, TENANT, URL, clock=clock, sleep=clock.sleep, now=lambda: START)
    assert result["passed"] and result["currency"] == "ZAR"
    created = [body for method, path, body in calls if method == "POST"]
    assert len(created) == 1 and created[0]["every"] == "15m" and created[0]["alert_market_gap"] is True
    assert all("tenant_id=" + TENANT in path for method, path, _ in calls if method == "GET")


def test_tiger_ignores_old_reads_and_names_what_is_missing():
    clock = Clock()
    stale = good(START - timedelta(hours=1))
    broken = {**good(START + timedelta(minutes=1)), "price": None, "method": "unread"}
    call, calls = tank([{"url": URL, "enabled": True}], [[stale, broken]])
    result = live.tiger(call, TENANT, URL, clock=clock, sleep=clock.sleep, now=lambda: START, wait_s=120)
    assert not result["passed"]
    assert "page not read" in result["reason"] and "no price" in result["reason"]
    assert not [c for c in calls if c[0] == "POST"]


def test_tiger_refuses_a_switched_off_watch():
    call, _ = tank([{"url": URL, "enabled": False}], [[]])
    assert live.tiger(call, TENANT, URL, now=lambda: START)["reason"].endswith("switched off")


def market(states, feeds):
    calls = []

    def call(method, path, body):
        calls.append(path)
        assert body == {"tenant_id": TENANT}
        if path == "/v1/market-lab/refresh":
            return 200, {"status": "queued"}
        state = states.pop(0) if len(states) > 1 else states[0]
        return 200, {"refresh_status": state, "feeds": feeds}
    return call, calls


def test_market_lab_waits_for_the_refresh_and_requires_named_feeds_on():
    clock = Clock()
    feeds = [{"id": "sec_edgar", "state": "on", "rows": 12}, {"id": "uspto", "state": "off", "rows": 0, "note": "Off, needs key"}]
    call, calls = market(["running", "done"], feeds)
    result = live.market_lab(call, TENANT, ["sec_edgar"], clock=clock, sleep=clock.sleep)
    assert result["passed"] and calls[0] == "/v1/market-lab/refresh" and calls.count("/v1/market-lab/overview") == 2
    call, _ = market(["done"], feeds)
    failed = live.market_lab(call, TENANT, ["sec_edgar", "uspto"], clock=clock, sleep=clock.sleep)
    assert not failed["passed"] and failed["reason"] == "not on: uspto" and failed["notes"]["uspto"] == "Off, needs key"


def test_market_lab_fails_when_nothing_stored_or_refresh_failed():
    clock = Clock()
    call, _ = market(["done"], [{"id": "a", "state": "off", "rows": 0}])
    assert live.market_lab(call, TENANT, [], clock=clock, sleep=clock.sleep)["reason"] == "no feed stored rows"
    call, _ = market(["failed"], [])
    assert live.market_lab(call, TENANT, [], clock=clock, sleep=clock.sleep)["reason"] == "refresh ended failed"


def test_workflow_waits_for_servers_and_passes_settings_as_arguments():
    flow = yaml.safe_load((ROOT / ".github/workflows/tiger-market-lab-live.yml").read_text())
    jobs = flow["jobs"]
    assert jobs["tiger"]["needs"] == jobs["market-lab"]["needs"] == "servers"
    tiger = jobs["tiger"]["steps"][-1]
    assert tiger["env"]["PAGE"] == "${{ vars.TIGER_LIVE_URL }}" and "--url \"$PAGE\"" in tiger["run"]
    assert "vars.MARKET_LAB_LIVE_TENANT" in jobs["market-lab"]["steps"][-1]["env"]["TENANT"]
