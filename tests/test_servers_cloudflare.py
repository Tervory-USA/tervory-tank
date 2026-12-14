"""Cloudflare Tunnel and Load Balancing plan (ops/servers/cloudflare_setup.py) against a fake API."""
from __future__ import annotations

import importlib.util
import itertools
import re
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


cf_setup = _load("servers_cloudflare", ROOT / "ops/servers/cloudflare_setup.py")
REAL_LAYOUT_SERVERS = cf_setup.layout_servers


@pytest.fixture(autouse=True)
def full_layout(monkeypatch):
    """These tests are about the two-server layout (ops/servers/layout.json may say otherwise)."""
    monkeypatch.setattr(cf_setup, "layout_servers", lambda path=None: ("a", "b"))
DOMAIN = "tervory.com"
TOKEN_ID = "00000000-0000-4000-8000-000000000001"


class FakeCloudflare:
    """Just enough of the Cloudflare API: collections by path, PUT/POST/PATCH recorded."""

    def __init__(self) -> None:
        self.items: dict[str, list[dict]] = {}
        self.configs: dict[str, dict] = {}
        self.writes: list[tuple[str, str]] = []
        self.ids = (f"id{n}" for n in itertools.count(1))

    def call(self, method, path, body=None):
        base, _, query = path.partition("?")
        if method != "GET":
            self.writes.append((method, base))
        if base.endswith("/configurations"):
            tunnel = base.split("/")[-2]
            if method == "PUT":
                self.configs[tunnel] = body
            return self.configs.get(tunnel, {})
        if base.endswith("/token"):
            return "token-" + "x" * 60
        if method == "GET":
            found = self.items.get(base, [])
            if "name=" in query:
                name = dict(p.split("=", 1) for p in query.split("&"))["name"]
                found = [i for i in found if i.get("name") == name]
            return found
        if method == "POST":
            item = {**body, "id": next(self.ids)}
            self.items.setdefault(base, []).append(item)
            return item
        collection, _, item_id = base.rpartition("/")
        for item in self.items.get(collection, []):
            if item["id"] == item_id:
                if method == "DELETE":
                    self.items[collection].remove(item)
                    return {}
                item.update(body)
                return item
        raise AssertionError(f"no item {base}")


def run(fake, *, apply=True, steering="off"):
    return cf_setup.Plan(fake, "acc", "zone", DOMAIN, apply=apply, tank_token_id=TOKEN_ID, steering=steering).run()


def test_worker_is_the_only_app_owner_and_one_token_precedes_api_publication():
    fake = FakeCloudflare()
    balancers = "/zones/zone/load_balancers"
    apps = "/accounts/acc/access/apps"
    policies = "/accounts/acc/access/policies"
    app_host, api_host = f"app.{DOMAIN}", f"tank-api.{DOMAIN}"
    fake.call("POST", balancers, {"name": app_host})
    fake.writes.clear()
    run(fake)
    assert all(lb["name"] != app_host for lb in fake.items[balancers])
    assert api_host in {lb["name"] for lb in fake.items[balancers]}
    for pool in fake.items["/accounts/acc/load_balancers/pools"]:
        for origin in pool["origins"]:
            assert origin["address"] != app_host and app_host not in origin.get("header", {}).get("Host", [])
    for config in fake.configs.values():
        rules = config["config"]["ingress"]
        assert all(rule.get("hostname") != app_host for rule in rules)
        assert any(rule.get("hostname") == api_host and rule["service"] == "http://tank:8000" for rule in rules)
    app, = fake.items[apps]
    policy, = fake.items[policies]
    assert app["domain"] == api_host
    assert app["policies"] == [{"id": policy["id"], "precedence": 1}]
    assert policy["decision"] == "non_identity"
    assert policy["include"] == [{"service_token": {"token_id": TOKEN_ID}}]
    assert fake.writes.index(("POST", apps)) < fake.writes.index(("POST", "/accounts/acc/cfd_tunnel"))
    app["policies"].append({"id": "unexpected-policy", "precedence": 2})
    run(fake)
    assert app["policies"] == [{"id": policy["id"], "precedence": 1}]


def test_missing_token_refuses_to_publish_api_but_plan_is_available():
    fake = FakeCloudflare()
    with pytest.raises(SystemExit, match="TANK_ACCESS_SERVICE_TOKEN_ID"):
        cf_setup.Plan(fake, "acc", "zone", DOMAIN, apply=True).run()
    assert not fake.writes
    assert cf_setup.Plan(fake, "acc", "zone", DOMAIN, apply=False).run()
    assert not fake.writes


def test_more_specific_access_app_is_reported_before_any_writes():
    fake = FakeCloudflare()
    fake.call("POST", "/accounts/acc/access/apps", {"domain": f"tank-api.{DOMAIN}/v1"})
    fake.writes.clear()
    with pytest.raises(SystemExit, match="path-specific"):
        run(fake)
    assert not fake.writes


def test_ingress_routes_only_what_the_servers_serve():
    rules = cf_setup.ingress("a", DOMAIN)
    root_redirect = {"hostname": f"auth.{DOMAIN}", "path": "^/$", "service": "http://server-health:8081"}
    assert rules.count(root_redirect) == 1
    rules.remove(root_redirect)
    assert rules[-1] == {"service": "http_status:404"}, "anything else is a 404"
    hosts = [r.get("hostname") for r in rules]
    assert f"health-a.{DOMAIN}" in hosts and f"health-b.{DOMAIN}" not in hosts
    for rule in rules:
        if rule.get("hostname") == f"tank-api.{DOMAIN}" and rule["service"] == "http://tank:8000":
            assert "path" not in rule
        elif rule.get("hostname") == f"tank.{DOMAIN}" and rule["service"] == "http://tank:8000":
            assert rule["path"] == cf_setup.DEVELOPER_PATHS, "only the developer door and Vouch reach Tank on tank."
        elif rule.get("service") in ("http://tank:8000", "http://server-health:8081"):
            assert rule["path"] == "^/health$", "only health is reachable from outside"
    by_host = {r.get("hostname"): r["service"] for r in rules if r.get("path") == "^/health$"}
    assert by_host[f"health-a.{DOMAIN}"] == "http://tank:8000", "the release watches Tank's own release id"
    assert by_host[f"health.{DOMAIN}"] == "http://server-health:8081", \
        "the load balancers fail over when the Workspace, MCP or Rig is down, not only Tank"
    for host in cf_setup.public_hosts(DOMAIN):
        if host == f"auth.{DOMAIN}":
            assert next(r for r in rules if r.get("hostname") == host) == {
                "hostname": host, "service": "http_status:404", "path": "^/debug(/.*)?$"}
            continue
        first = next(i for i, r in enumerate(rules) if r.get("hostname") == host and r["service"] != "http://agent-rig:8000")
        assert rules[first]["service"] == "http_status:404" and rules[first]["path"] == cf_setup.BLOCKED_PATHS, host
    rig = [r for r in rules if r.get("hostname") == f"rig.{DOMAIN}"]
    assert rig[0]["service"] == "http://agent-rig:8000" and rig[-1]["service"] == "http://workspace:3000"
    tank = [r for r in rules if r.get("hostname") == f"tank.{DOMAIN}"]
    assert [r["service"] for r in tank] == ["http_status:404", "http://tank:8000", "http://workspace:3000"]
    import re
    door = re.compile(cf_setup.DEVELOPER_PATHS)
    for path in ("/v1/developer/route", "/v1/developer/receipts", "/v1/vouch/purchases", "/v1/vouch/purchases/x/receipt",
                 "/v1/trigger/shopify/news", "/v1/trigger/shopify/link",
                 "/v1/engine/live-proof/runs", "/v1/engine/side-by-side/runs",
                 "/v1/engine/live-proof/runs/0b6f1c3e-2d4a-4f8e-9a1b-3c5d7e9f1a2b",
                 "/v1/agents/zinzan/grants", "/v1/agents/zinzan/private-playback",
                 "/v1/agents/zinzan/channel", "/v1/agents/zinzan/shopper/verify",
                 "/v1/services/tngo/zinzan/binding", "/v1/services/tngo/zinzan/bind",
                 "/v1/services/tngo/zinzan/unbind", "/v1/services/tngo/zinzan/shopper",
                 "/v1/access/zinzan/channel", "/v1/access/zinzan/channel/link"):
        assert door.search(path), path
    for path in ("/v1/command/tools", "/v1/developers", "/v1/vouchers", "/admin", "/", "/x/v1/developer/route",
                 "/v1/trigger/posts", "/v1/trigger/shopifyx", "/v1/engine/live-proof", "/v1/engine/inventory",
                 "/v1/engine/live-proof/runs/x/../../admin", "/v1/engine/live-proof/runsx",
                 "/v1/agents/zinzan/packages", "/v1/agents/zinzan/grants/x", "/v1/agents/zinzan/grantsx",
                 "/v1/services/tngo/zinzan/shopperx", "/v1/access/zinzan/packages", "/v1/access/zinzan/channel/x"):
        assert not door.search(path), path


def test_apply_builds_two_tunnels_two_pools_and_failover_balancers():
    fake = FakeCloudflare()
    changes = run(fake)
    tunnels = fake.items["/accounts/acc/cfd_tunnel"]
    assert sorted(t["name"] for t in tunnels) == ["tervory-server-a", "tervory-server-b"]
    assert all(t["config_src"] == "cloudflare" for t in tunnels)
    pools = fake.items["/accounts/acc/load_balancers/pools"]
    assert [len(p["origins"]) for p in pools] == [1, 1]
    assert all(p["origins"][0]["address"].endswith(".cfargotunnel.com") for p in pools)
    balancers = fake.items["/zones/zone/load_balancers"]
    assert sorted(b["name"] for b in balancers) == sorted([*cf_setup.public_hosts(DOMAIN), f"tank-api.{DOMAIN}"])
    for balancer in balancers:
        assert balancer["steering_policy"] == "off" and balancer["session_affinity"] == "none"
        assert balancer["default_pools"][0] == next(p["id"] for p in pools if p["name"] == "tervory-server-a")
        assert balancer["proxied"] is True
    monitor = fake.items["/accounts/acc/load_balancers/monitors"][0]
    assert monitor["path"] == "/health" and monitor["header"] == {"Host": [f"health.{DOMAIN}"]}
    dns = fake.items["/zones/zone/dns_records"]
    assert sorted(d["name"] for d in dns) == [f"health-a.{DOMAIN}", f"health-b.{DOMAIN}"]
    assert changes


def test_second_run_changes_nothing():
    fake = FakeCloudflare()
    run(fake)
    fake.writes.clear()
    assert run(fake) == []
    assert fake.writes == []


def test_plan_writes_nothing():
    fake = FakeCloudflare()
    changes = run(fake, apply=False)
    assert fake.writes == [] and any("create tunnel" in c for c in changes)


def test_spreading_traffic_is_an_explicit_choice():
    fake = FakeCloudflare()
    run(fake, steering="random")
    assert {b["steering_policy"] for b in fake.items["/zones/zone/load_balancers"]} == {"random"}
    with pytest.raises(SystemExit):
        run(FakeCloudflare(), steering="geo")


def test_tunnel_token_and_pool_drain():
    fake = FakeCloudflare()
    run(fake)
    assert cf_setup.tunnel_token(fake, "acc", "a").startswith("token-")
    cf_setup.set_pool_enabled(fake, "acc", "b", False)
    pool_b = next(p for p in fake.items["/accounts/acc/load_balancers/pools"] if p["name"] == "tervory-server-b")
    assert pool_b["enabled"] is False
    with pytest.raises(SystemExit):
        cf_setup.tunnel_token(FakeCloudflare(), "acc", "a")


def test_tunnels_only_moves_no_public_host_and_a_later_apply_adds_the_balancers():
    fake = FakeCloudflare()
    changes = cf_setup.Plan(fake, "acc", "zone", DOMAIN, apply=True, tank_token_id=TOKEN_ID, balancers=False).run()
    assert sorted(t["name"] for t in fake.items["/accounts/acc/cfd_tunnel"]) == ["tervory-server-a", "tervory-server-b"]
    assert sorted(d["name"] for d in fake.items["/zones/zone/dns_records"]) == [f"health-a.{DOMAIN}", f"health-b.{DOMAIN}"]
    for collection in ("/zones/zone/load_balancers", "/accounts/acc/load_balancers/pools",
                       "/accounts/acc/load_balancers/monitors"):
        assert collection not in fake.items, collection
    assert not any("load balancer" in c or "pool" in c or "monitor" in c for c in changes)
    assert cf_setup.tunnel_token(fake, "acc", "a").startswith("token-"), "the first release can read its token"
    # A release before the hosts move has nothing to drain, and says so instead of failing.
    assert cf_setup.set_pool_enabled(fake, "acc", "a", False, missing_ok=True) is False
    with pytest.raises(SystemExit):
        cf_setup.set_pool_enabled(fake, "acc", "a", False)
    later = run(fake)
    assert sorted(b["name"] for b in fake.items["/zones/zone/load_balancers"]) == sorted([*cf_setup.public_hosts(DOMAIN), f"tank-api.{DOMAIN}"])
    assert not any("create tunnel" in c for c in later), "the tunnels are reused"
    assert cf_setup.set_pool_enabled(fake, "acc", "a", True, missing_ok=True) is True


@pytest.mark.parametrize("role", ["a", "b"])
def test_auth_routes_to_the_local_signin_stack(role):
    rules = [r for r in cf_setup.ingress(role, DOMAIN) if r.get("hostname") == f"auth.{DOMAIN}"]
    assert rules[-1]["service"] == "http://trigger-signin-api:8080"
    assert any(r.get("path") == "^/ui/v2/login(/.*)?$" and
               r["service"] == "http://trigger-signin-login:3000" for r in rules)
    assert f"auth.{DOMAIN}" in cf_setup.public_hosts(DOMAIN)

    def first_service(path):
        return next(r["service"] for r in rules if re.search(r.get("path", ""), path))

    for path in ("/debug", "/debug/", "/debug/ready", "/debug/nested/path"):
        assert first_service(path) == "http_status:404"
    assert first_service("/") == "http://server-health:8081"
    for path in ("/ui/v2/login", "/ui/v2/login/", "/ui/v2/login/login"):
        assert first_service(path) == "http://trigger-signin-login:3000"
    for path in ("/admin/v1/members/_search", "/internal", "/internal/example",
                 "/ui/console", "/oauth/v2/token", "/debugging"):
        assert first_service(path) == "http://trigger-signin-api:8080"


def test_layout_servers_reads_the_layout_file(tmp_path):
    path = tmp_path / "layout.json"
    assert REAL_LAYOUT_SERVERS(path) == ("a", "b")
    path.write_text('{"layout": "zinzan", "servers": ["a"]}')
    assert REAL_LAYOUT_SERVERS(path) == ("a",)
    path.write_text('{"layout": "zinzan", "servers": ["c"]}')
    with pytest.raises(SystemExit):
        REAL_LAYOUT_SERVERS(path)


def test_zinzan_layout_builds_one_tunnel_and_one_pool_with_no_failover(monkeypatch):
    monkeypatch.setattr(cf_setup, "layout_servers", lambda path=None: ("a",))
    fake = FakeCloudflare()
    run(fake)
    assert [t["name"] for t in fake.items["/accounts/acc/cfd_tunnel"]] == ["tervory-server-a"]
    pools = fake.items["/accounts/acc/load_balancers/pools"]
    assert [p["name"] for p in pools] == ["tervory-server-a"]
    for balancer in fake.items["/zones/zone/load_balancers"]:
        assert balancer["default_pools"] == [pools[0]["id"]] and balancer["fallback_pool"] == pools[0]["id"]
    assert [d["name"] for d in fake.items["/zones/zone/dns_records"]] == [f"health-a.{DOMAIN}"]
