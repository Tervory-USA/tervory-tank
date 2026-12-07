"""Tiger and Market Lab live checks: offline, against a fake Tank."""
import importlib
import re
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


# ---------- Base, Radix, Tisan, Trigger, Autumbra ----------

DAY = "2026-12-08"


def base_tank(batches, verified=3, raws=None):
    calls = []

    def call(method, path, body):
        calls.append((method, path, body))
        if path.startswith("/v1/base/records"):
            return 200, [{"raw": row} for row in (raws if raws is not None else [{"lic": "1"}, {"lic": "2"}, {"lic": "3"}])]
        if path == "/v1/base/run":
            return 202, {"task": {}}
        if path.startswith("/v1/base/batches"):
            return 200, batches.pop(0) if len(batches) > 1 else batches[0]
        if path.startswith("/v1/base-product/records"):
            return 200, {"total": verified, "rows": []}
        raise AssertionError(path)
    return call, calls


def row(**values):
    return {"batch": f"Live check {DAY}", "total": 3, "done": 3, "failed": 0, "pending": 0, "with_site": 3, **values}


def test_base_reruns_a_sample_of_the_list_once_a_day_and_requires_verified_records():
    clock = Clock()
    call, calls = base_tank([[], [row(done=1, pending=2)], [row()]])
    result = live.base(call, TENANT, "FFL list", sample=3, engine="ffl", today=lambda: DAY, clock=clock, sleep=clock.sleep)
    assert result["passed"] and result["verified"] == 3 and result["batch"] == f"Live check {DAY}"
    run = next(body for method, path, body in calls if path == "/v1/base/run")
    assert run["records"] == [{"lic": "1"}, {"lic": "2"}, {"lic": "3"}] and run["engine"] == "ffl"
    assert "batch=FFL%20list" in calls[0][1] and "limit=3" in calls[0][1]
    # The same day gives the same request id: a retry returns the same batch, never a second paid run.
    again, again_calls = base_tank([[row()]])
    live.base(again, TENANT, "FFL list", sample=3, today=lambda: DAY, clock=clock, sleep=clock.sleep)
    assert next(b for _, p, b in again_calls if p == "/v1/base/run")["request_id"] == run["request_id"]


def test_base_names_failed_records_an_empty_list_and_nothing_verified():
    clock = Clock()
    call, _ = base_tank([[row(done=2, failed=1)]])
    assert live.base(call, TENANT, "L", today=lambda: DAY, clock=clock, sleep=clock.sleep)["reason"] == "1 of 3 records failed"
    call, calls = base_tank([[row()]], raws=[])
    assert "has no records" in live.base(call, TENANT, "L", today=lambda: DAY)["reason"]
    assert not [c for c in calls if c[1] == "/v1/base/run"]
    call, _ = base_tank([[row()]], verified=0)
    failed = live.base(call, TENANT, "L", today=lambda: DAY, clock=clock, sleep=clock.sleep, wait_s=60)
    assert failed["reason"] == "no record has a verified website, phone or email"


def test_radix_scans_the_site_root_and_names_a_missing_domain_proof():
    seen = []

    def call(method, path, body):
        seen.append(body)
        return 200, {"scan_id": "s", "status": "complete", "completed_at": "2026-12-08T07:00:00+00:00",
                     "findings": [{"id": 1}], "high": 0, "critical": 0, "allowed": True}
    result = live.radix(call, TENANT, "tervory.com")
    assert result["passed"] and result["findings"] == 1
    assert seen[0]["target"] == "https://tervory.com/"
    assert seen[0]["artifact"] == "sha256:" + __import__("hashlib").sha256(b"https://tervory.com/").hexdigest()
    refused = live.radix(lambda *a: (403, {"detail": "domain proof required"}), TENANT, "tervory.com")
    assert "_tervory-verify.tervory.com" in refused["reason"]
    partial = live.radix(lambda *a: (200, {"scan_id": "s", "status": "failed"}), TENANT, "tervory.com")
    assert not partial["passed"]


def tisan_tank(reviewed, made=None):
    calls = []

    def call(method, path, body):
        calls.append((method, path, body))
        if path.startswith("/v1/tisan/handover/history"):
            return 200, {"reviewed": reviewed, "handovers": []}
        if path == "/v1/tisan/handover/create":
            return 200, made
        raise AssertionError(path)
    return call, calls


def test_tisan_requires_the_preview_up_and_an_intact_handover():
    package = b"\x1f\x8b" + b"site"
    digest = __import__("hashlib").sha256(package).hexdigest()
    call, calls = tisan_tank({"build": 4, "url": "https://site.preview.tervory.com"}, {"sha256": digest, "files": 9})
    result = live.tisan(call, lambda path, extra: (200, package), TENANT, "my-site", visit=lambda url: (200, b"ok"))
    assert result["passed"] and result["build"] == 4 and result["bytes"] == len(package)
    assert calls[1][2] == {"tenant_id": TENANT, "slug": "my-site", "build": 4}
    tampered = live.tisan(call, lambda path, extra: (200, b"\x1f\x8bother"), TENANT, "my-site", visit=lambda url: (200, b""))
    assert tampered["reason"] == "the downloaded package does not match its fingerprint"
    down = live.tisan(call, lambda *a: (200, package), TENANT, "my-site", visit=lambda url: (502, b""))
    assert down["reason"] == "the preview address answered 502"
    call, _ = tisan_tank(None)
    assert "no build has been published" in live.tisan(call, lambda *a: (200, b""), TENANT, "my-site")["reason"]


CHANNELS = {"gbp": {"status": "connected", "location": "locations/1", "location_title": "Shop", "choices": [{"name": "x"}]},
            "facebook": {"status": "connected", "page_id": "9", "page_name": "Page", "choices": [{"id": "9"}]}}


def test_trigger_needs_both_channels_live_and_the_store_widget_on():
    call = lambda method, path, body: (200, CHANNELS)  # noqa: E731
    widget = lambda method, path, body: (200, {"enabled": True, "capture": True, "available": False})  # noqa: E731
    assert live.trigger(call, widget)["passed"]
    off = {"gbp": {"status": "disconnected"}, "facebook": {**CHANNELS["facebook"], "choices": []}}
    failed = live.trigger(lambda *a: (200, off), lambda *a: (403, None))
    assert failed["reason"] == ("Google profile not connected to a location; Meta did not answer for the connected page; "
                                "store widget refused (403)")
    quiet = live.trigger(call, lambda *a: (200, {"enabled": False, "capture": False}))
    assert quiet["reason"] == "store widget switched off; store widget has no privacy notice"


def autumbra_tank(rooms, monitor, zone="tervory.com"):
    def call(method, path, body):
        if path.startswith("/v1/vaults/ghost.vault/plugins"):
            return 200, {"secrets": [{"purpose": "Autumbra Cloudflare edge", "zone_name": zone}]}
        if path == "/v1/ghost/autumbra/enforce/list":
            return 200, rooms
        if path == "/v1/ghost/incidents":
            return 200, {"incidents": [], "monitor": monitor}
        raise AssertionError(path)
    return call


def test_autumbra_needs_the_edge_the_enforce_room_and_a_healthy_watch():
    good_rooms = {"rooms": [{"tenant_id": TENANT, "state": "created"}]}
    healthy = {"running": True, "unavailable_checks": 0}
    assert live.autumbra(autumbra_tank(good_rooms, healthy), TENANT, "tervory.com")["passed"]
    failed = live.autumbra(autumbra_tank({"rooms": []}, {"running": True, "unavailable_checks": 2}, zone="other.com"),
                           TENANT, "tervory.com")
    assert failed["reason"] == ("Cloudflare edge for tervory.com not connected (connected: other.com); Enforce room missing; "
                                "watch not healthy (2 checks unavailable)")
    old_path = {"items": [{"summary": TENANT, "status": "running:healthy"}]}
    assert live.autumbra(autumbra_tank(old_path, healthy), TENANT, "tervory.com")["passed"]


def test_new_workflow_waits_for_servers_and_names_missing_variables():
    flow = yaml.safe_load((ROOT / ".github/workflows/product-live-checks.yml").read_text())
    jobs = flow["jobs"]
    assert set(jobs) == {"servers", "base", "radix", "tisan", "trigger", "autumbra"}
    for name in ("base", "radix", "tisan", "trigger", "autumbra"):
        step = jobs[name]["steps"][-1]
        assert jobs[name]["needs"] == "servers" and step["env"]["TANK_API_KEY"] == "${{ secrets.TANK_API_KEY }}"
        assert f"product_live_check.py --output \"$RUNNER_TEMP/{name}-live.json\" {name} " in step["run"]
        for variable in re.findall(r"vars\.([A-Z_]+)", str(step["env"])):
            if variable != "BASE_LIVE_ENGINE":
                assert variable in step["run"], (name, variable)
    assert "--widget-origin \"$WIDGET_ORIGIN\"" in jobs["trigger"]["steps"][-1]["run"]


def test_cli_refuses_bad_arguments_before_calling_tank(monkeypatch):
    import pytest
    monkeypatch.setenv("TANK_API_KEY", "k")
    for argv in (["radix", "--tenant", TENANT, "--founder", "u", "--domain", "not a domain"],
                 ["tisan", "--tenant", TENANT, "--founder", "u", "--site", "Bad/Slug"],
                 ["trigger", "--tenant", TENANT, "--founder", "u", "--widget-key", "secret", "--widget-origin", "https://a.b"],
                 ["trigger", "--tenant", TENANT, "--founder", "u", "--widget-key", "tb1.us-east." + "a" * 32 + ".rk_pub_" + "b" * 48,
                  "--widget-origin", "http://a.b"]):
        with pytest.raises(SystemExit):
            live.main(argv)
