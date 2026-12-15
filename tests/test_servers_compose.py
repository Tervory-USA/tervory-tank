"""The production compose for the new servers (ops/servers/docker-compose.production.yml).

Renders the file with `docker compose config` (every setting name given a placeholder value,
the way a server renders it with real values) and checks the rules the founder set on 25 Nov:
no build on a server, every service capped, health-checked and restarted, no published port,
no host path but the read-only config files of the release, Postgres through the relay, and the
crawlers on a network whose only way out is the egress proxy. One named exception for monitoring:
alloy reads the host journal and the folder tervory-metrics writes, read-only, and nothing else
(HOST_READS below; no Docker socket, /proc, /sys or Docker data folder anywhere).
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION = ROOT / "ops/servers/docker-compose.production.yml"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


release = _load("servers_release", ROOT / "ops/servers/release.py")

# Services that may sit on a network with a route out of the server.
ROUTE_OUT = {"cloudflared", "crawler-egress", "postgres", "za-postgres", "r2-backup", "qdrant-follow",
             "za-r2-backup", "za-qdrant-follow", "tank", "litellm", "hermes", "workspace", "mcp",
             "Ferry", "searxng", "agent-roles", "radix-egress-proxy", "passive-egress", "figma-egress-proxy",
             "rig-forge-egress",
             # Monitoring: ships to Grafana Cloud (dials out only).
             "alloy",
             # The forge (15 Dec 2026): git imports, R2 storage, CI package downloads. Own network.
             "forgejo", "forge-runner", "forge-buildkit"}
# The only host folders any service may read, and only read-only: monitoring's journal and the
# numbers the host's metrics writer leaves (ops/servers/monitoring/host_metrics.py).
HOST_READS = {"alloy": {"/var/log/journal": "/var/log/journal",
                        "/var/lib/tervory-metrics": "/host/tervory-metrics"}}
ROOMS = {"base", "tiger", "rig", "market_lab", "tisan", "trigger", "zenas", "ghost"}
CRAWLERS_SEALED = {"tiger", "market-research"}
CRAWLERS_WITH_PROXY = {"tiger", "market-research", "base-browser-gateway", "ghost-browser",
                       "rig-browser-gateway", "tiger-browser-gateway", "market-lab-browser-gateway",
                       "radix-browser-gateway", "tisan-browser-gateway"}
# Each product's brain (founder plan, Gate 3): room -> (brain switch, its own browser gateway or None).
BRAINS = {"base": (None, "base-browser-gateway"),
          "market_lab": ("MARKET_LAB_BRAIN_ENABLED", "market-lab-browser-gateway"),
          "radix": ("RADIX_BRAIN_ENABLED", "radix-browser-gateway"),
          "tiger": ("TIGER_BRAIN_ENABLED", "tiger-browser-gateway"),
          "tisan": ("TISAN_BRAIN_ENABLED", "tisan-browser-gateway"),
          "ghost": ("GHOST_BRAIN_ENABLED", None),
          # Rig's brain has its own image; the room reads RIG_BRAIN_ENABLED before asking it.
          "rig": (None, "rig-browser-gateway")}


@pytest.fixture(scope="module")
def rendered(tmp_path_factory) -> dict:
    names, _, _ = release.setting_names()
    env = tmp_path_factory.mktemp("settings") / "names.env"
    env.write_text("".join(f"{name}=placeholder-{name.lower()}\n" for name in sorted(names)))
    # The full two-server layout (profile "full"); the slim zinzan layout is checked on its own below.
    result = subprocess.run(["docker", "compose", "--env-file", str(env), "--file", str(PRODUCTION),
                             "--profile", "full", "--profile", "forge", "config", "--format", "json"],
                            capture_output=True, text=True, cwd=PRODUCTION.parent)
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def raw() -> dict:
    return release.load_yaml(PRODUCTION.read_text())


def test_compose_config_validates(rendered):
    assert rendered["name"] == "tervory"
    assert len(rendered["services"]) >= 30


def test_no_service_builds_and_every_image_comes_from_the_release(rendered, raw):
    for name, service in rendered["services"].items():
        assert "build" not in service, f"{name} would build on the server"
    for name, service in raw["services"].items():
        image = str(service.get("image", ""))
        if image:
            assert image.startswith("${IMAGE_") and ":?" in image, f"{name}: image must come from the release"
        else:
            # Only a third-party image pinned by digest in its own file may be inherited (a service of
            # a profile that is off, za, is not rendered: release.needs refuses it unpinned).
            if name in rendered["services"]:
                assert "@sha256:" in rendered["services"][name]["image"], f"{name}: inherited image is not digest-pinned"


def test_every_service_has_a_cpu_and_memory_cap(rendered):
    for name, service in rendered["services"].items():
        memory = int(service.get("mem_limit") or 0)
        cpus = float(service.get("cpus") or 0)
        assert 0 < memory <= 16 * 1024 ** 3, f"{name}: memory cap {memory}"
        assert 0 < cpus <= 8, f"{name}: CPU cap {cpus}"


def test_restart_policy_and_health_check(rendered):
    for name, service in rendered["services"].items():
        if (service.get("labels") or {}).get("tervory.oneshot") == "true":
            assert service.get("restart") == "no", f"{name}: a one-shot job must not restart"
            continue
        assert service.get("restart") in {"unless-stopped", "always"}, f"{name}: restart {service.get('restart')}"
        check = service.get("healthcheck") or {}
        assert check.get("test") and not check.get("disable"), f"{name}: no health check"


def test_nothing_is_published_or_privileged(rendered):
    for name, service in rendered["services"].items():
        assert not service.get("ports"), f"{name} publishes a port"
        assert not service.get("privileged"), name
        assert service.get("network_mode") in (None, ""), f"{name} uses network_mode"
        assert not service.get("cap_add"), f"{name} adds capabilities"
        for volume in service.get("volumes") or []:
            assert "docker.sock" not in str(volume.get("source")), name


def test_volumes_are_caches_or_listed_room_files(rendered, raw):
    categories = raw["x-tervory-volumes"]
    listed = set(categories["cache"]) | set(categories["room-local"]) | set(categories["stores"])
    assert not set(categories["cache"]) & set(categories["room-local"])
    assert not set(categories["stores"]) & (set(categories["cache"]) | set(categories["room-local"]))
    # Volumes only a profile's services use (za) are not in the default rendering.
    declared = set(raw.get("volumes") or {})
    assert listed == declared, "every volume is listed once, and only those"
    assert set(rendered.get("volumes") or {}) <= declared
    bundle = {str(ROOT / rel) for rel in release.bundle_files()}
    for name, service in rendered["services"].items():
        for volume in service.get("volumes") or []:
            if volume["type"] == "volume":
                assert volume["source"] in listed, f"{name}: unlisted volume {volume['source']}"
            elif volume["type"] == "bind" and volume["source"] in HOST_READS.get(name, {}):
                assert volume.get("read_only"), f"{name}: {volume['source']} must be read-only"
                assert HOST_READS[name][volume["source"]] == volume["target"], f"{name}: {volume['source']} target"
            elif volume["type"] == "bind":
                # Only a config file shipped in the signed release, read-only.
                assert volume["source"] in bundle and volume.get("read_only"), f"{name}: host path {volume['source']}"
            else:
                assert volume["type"] == "tmpfs", f"{name}: {volume['type']}"


def test_only_listed_services_have_a_route_out(rendered):
    networks = rendered["networks"]
    for name, service in rendered["services"].items():
        open_nets = [n for n in (service.get("networks") or {}) if not networks[n].get("internal")]
        if open_nets:
            assert name in ROUTE_OUT, f"{name} can reach the internet through {open_nets}"


def test_crawlers_leave_only_through_the_egress_proxy(rendered):
    networks, services = rendered["networks"], rendered["services"]
    assert networks["crawl"].get("internal") is True
    assert set(services["crawler-egress"]["networks"]) == {"crawl", "default", "tervory-gw-zenas-za",
                                                         *(f"tervory-gw-{room}" for room in ROOMS)}
    for room in ROOMS:
        corridor = f"tervory-gw-{room}"
        assert networks[corridor]["internal"] is True
        names = ["agent-" + room.replace("_", "-")]
        if room in BRAINS:
            names.append(room.replace("_", "-") + "-brain")
        for name in names:
            room_service = services[name]
            assert corridor in room_service["networks"]
            assert all(networks[net].get("internal") for net in room_service["networks"])
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                assert room_service["environment"][key] == "http://crawler-egress:3128"
    for name in CRAWLERS_SEALED:
        assert all(networks[n].get("internal") for n in services[name]["networks"]), f"{name} has a route out"
        assert "crawl" in services[name]["networks"]
    for name in CRAWLERS_WITH_PROXY:
        env = services[name].get("environment") or {}
        proxy = env.get("TIGER_EGRESS_PROXY") or env.get("HTTPS_PROXY")
        assert proxy == "http://crawler-egress:3128", f"{name}: no egress proxy"
        assert "crawl" in services[name]["networks"], name


def test_each_brain_runs_beside_its_room_behind_its_switch(rendered, raw):
    networks, services = rendered["networks"], rendered["services"]
    no_proxy = set(services["base-brain"]["environment"]["NO_PROXY"].split(","))
    for room, (switch, gateway) in BRAINS.items():
        prefix = room.replace("_", "-")
        brain, sandbox = services[f"{prefix}-brain"], services[f"{prefix}-sandbox"]
        # The brain service runs on every server of the full layout: only the layout's own profile
        # ("full", off in the slim zinzan layout) can keep it out; Rig's runs in both layouts.
        assert set(brain.get("profiles") or []) <= {"full"} and set(sandbox.get("profiles") or []) <= {"full"}, prefix
        if switch:
            # Off unless the setting says so: the brain code reads the switch, the layout passes it.
            assert brain["environment"][switch] == f"placeholder-{switch.lower()}", prefix
            # Same image as the room: the brain is the room image with the brain command.
            assert raw["services"][f"{prefix}-brain"]["x-product"] == raw["services"][f"agent-{prefix}"]["x-product"]
        assert raw["services"][f"{prefix}-sandbox"]["x-product"] == "base-sandbox"
        # The sandbox shares only a private network with its brain, and has no route out.
        (sandbox_net,) = sandbox["networks"]
        assert networks[sandbox_net].get("internal") is True
        # Rig's brain also reaches its Forge (3D) on the Forge's private control network.
        extra = {"rig-forge-control"} if room == "rig" else set()
        assert set(brain["networks"]) == {f"tervory-gw-{room}", sandbox_net} | extra
        users = {name for name, s in services.items() if sandbox_net in (s.get("networks") or {})}
        assert users == {f"{prefix}-brain", f"{prefix}-sandbox"}, users
        # Every internal name the brain dials skips the egress proxy.
        dialled = {f"agent-{prefix}", f"{prefix}-sandbox"} | ({gateway} if gateway else set())
        assert dialled <= no_proxy, dialled - no_proxy
        if gateway:
            assert gateway in services and f"tervory-gw-{room}" in services[gateway]["networks"]


def test_stores_run_on_the_servers_and_postgres_backs_up_to_r2(rendered):
    """Founder, 8 Dec 2026: our own Postgres, Redis and Qdrant; no managed database accounts."""
    services = rendered["services"]
    db = services["postgres"]
    assert db["image"] == "placeholder-image_servers_db" and db["user"] == "999:999"
    env = db["environment"]
    assert env["DB_STANZA"] == "main" and env["SERVER_ROLE"] == "placeholder-server_role"
    assert env["PGBACKREST_REPO1_S3_ENDPOINT"] == "placeholder-r2_account_id.r2.cloudflarestorage.com"
    assert env["PGBACKREST_REPO1_S3_BUCKET"] == "tervory-uploads" and env["PGBACKREST_REPO1_PATH"] == "/servers-db/main"
    assert env["PGBACKREST_REPO1_CIPHER_PASS"] == "placeholder-db_backup_passphrase"
    assert any(v["source"] == "pgdata" for v in db["volumes"])
    assert "db-health" in services["server-health"]["networks"] and "db-health" in db["networks"]
    for name in ("redis", "qdrant"):
        assert "@sha256:" in services[name]["image"], name
        assert set(services[name]["networks"]) == {"stores"}, name
    assert rendered["networks"]["stores"]["internal"]
    tank = services["tank"]["environment"]
    assert tank["REDIS_URL"] == "redis://redis:6379/0" and tank["QDRANT_URL"] == "http://qdrant:6333"
    assert services["hermes"]["environment"]["QDRANT_URL"] == "http://qdrant:6333"
    assert "--primary-only" in services["r2-backup"]["command"]
    assert services["qdrant-follow"]["environment"]["BACKUP_AGE_KEY"] == "placeholder-backup_age_key"
    for name, service in services.items():
        url = (service.get("environment") or {}).get("DATABASE_URL")
        if url:
            assert "@postgres:5432/" in url and ("?" not in url or url.endswith("?sslmode=disable")), f"{name}: {url}"
    names = release.setting_names()[0]
    for gone in ("MANAGED_POSTGRES_HOSTPORT", "PG_URL_OPTIONS", "REDIS_URL", "QDRANT_URL", "TRIGGER_SIGNIN_DB_HOST",
                 "ZA_MANAGED_POSTGRES_HOSTPORT", "ZA_REDIS_URL", "ZA_QDRANT_URL"):
        assert gone not in names, f"{gone} is a managed-database setting"


def test_tank_health_reports_the_release_and_only_the_tunnel_reaches_in(rendered):
    services = rendered["services"]
    assert services["tank"]["environment"]["SOURCE_COMMIT"] == "placeholder-release_sha"
    assert services["cloudflared"]["environment"]["TUNNEL_TOKEN"] == "placeholder-cloudflare_tunnel_token"
    edge = {name for name, s in services.items() if "edge" in (s.get("networks") or {})}
    assert edge == {"cloudflared", "workspace", "mcp", "tank", "agent-rig", "server-health"}
    # The load balancers' health sees every backend a public host reaches, and nothing else.
    assert set(services["server-health"]["networks"]) == {"edge", "signin", "db-health"}
    assert services["server-health"]["command"] == ["python", "server_health.py"]


def test_room_names_the_rooms_dial_still_resolve(rendered):
    radix_proxy = rendered["services"]["radix-egress-proxy"]["networks"]["radix-proxy-link"]
    assert "egress-proxy" in radix_proxy["aliases"]
    assert radix_proxy["interface_name"] == "radix-link"


@pytest.mark.parametrize("repository, expected_registry", [
    ("Tervory-USA/tervory-tank", "ghcr.io/tervory-usa/tervory-tank"),
    (None, "ghcr.io/tervory-ai/tervory-tank"),
])
def test_release_image_settings_match_the_registry_names(monkeypatch, repository, expected_registry):
    if repository is None:
        monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    else:
        monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    # Registry constants are set at import time; restore cached modules after each case.
    for name in ("servers_release_registry_contract", "deploy_images", "servers_db_passphrase"):
        monkeypatch.setitem(sys.modules, name, sys.modules.get(name))
    registry_release = _load("servers_release_registry_contract", ROOT / "ops/servers/release.py")
    assert registry_release.REGISTRY == expected_registry
    assert registry_release.EDGE_REPO == expected_registry + "/servers-edge"
    assert registry_release.DB_REPO == expected_registry + "/servers-db"
    assert registry_release.RELEASE_REPO == expected_registry + "/servers-release"
    wanted = registry_release.needs()
    assert {n.var for n in wanted} >= {"IMAGE_MAIN_TANK", "IMAGE_MAIN_LITELLM", "IMAGE_MAIN_HERMES",
                                       "IMAGE_PRODUCT_BASE_BROWSER", "IMAGE_CLOUDFLARED", "IMAGE_SERVERS_EDGE"}
    base_images = {need.service: need for need in wanted if need.service in
                   {"base-brain", "base-sandbox", "base-browser", "base-browser-gateway"}}
    assert set(base_images) == {"base-brain", "base-sandbox", "base-browser", "base-browser-gateway"}
    for role, need in base_images.items():
        assert (need.kind, need.source, need.repo) == ("product", role, "ghcr.io/tervory-ai/" + role)
    room = [need for need in wanted if need.service == "agent-base"]
    assert [(n.kind, n.source, n.repo, n.var) for n in room] == [
        ("product", "base", "ghcr.io/tervory-ai/base", "IMAGE_PRODUCT_BASE")]
    apps = [need for need in wanted if need.kind == "app"]
    assert apps, "the app-prefix contract must exercise at least one Tank image"
    for need in apps:
        assert need.repo.startswith(expected_registry + "/")
    for need in wanted:
        if need.kind == "product":
            assert need.repo in ("ghcr.io/tervory-ai/" + need.source, "ghcr.io/tervory-usa/" + need.source)


def test_bundle_ships_every_file_the_compose_reads():
    files = release.bundle_files()
    assert "ops/servers/docker-compose.production.yml" in files
    assert "docker-compose.yml" in files
    assert "agents/trigger/languagetool.properties" in files
    for rel in files:
        assert (ROOT / rel).is_file(), rel


def test_monitoring_reads_only_what_it_needs_and_publishes_nothing(rendered):
    alloy = rendered["services"]["alloy"]
    binds = {v["source"]: v for v in alloy["volumes"] if v["type"] == "bind"}
    assert set(binds) == set(HOST_READS["alloy"]) | {str(ROOT / "ops/servers/monitoring/config.alloy")}
    assert all(v.get("read_only") for v in binds.values()), "every host path alloy sees is read-only"
    for name, service in rendered["services"].items():
        for volume in service.get("volumes") or []:
            source = str(volume.get("source"))
            assert not source.startswith(("/proc", "/sys", "/var/lib/docker", "/var/run", "/run")), f"{name}: {source}"
    assert alloy["read_only"] is True and alloy["cap_drop"] == ["ALL"]
    assert alloy["user"] == "0:0", "root without capabilities: reads only root-owned or world-readable files"
    assert "no-new-privileges:true" in alloy["security_opt"]
    assert set(alloy["networks"]) == {"default"}, "alloy reaches Grafana Cloud and the probed services, nothing else"
    assert "--server.http.listen-addr=127.0.0.1:12345" in alloy["command"], "Alloy's own UI is not reachable"
    env = alloy["environment"]
    assert env["SERVER_ROLE"] == "placeholder-server_role" and env["RELEASE_SHA"] == "placeholder-release_sha"
    for name in ("GRAFANA_CLOUD_PROM_URL", "GRAFANA_CLOUD_PROM_USER", "GRAFANA_CLOUD_LOKI_URL",
                 "GRAFANA_CLOUD_LOKI_USER", "GRAFANA_CLOUD_ALLOY_TOKEN"):
        assert env[name] == f"placeholder-{name.lower()}", f"{name} comes from the server's settings by name"
    assert "ops/servers/monitoring/config.alloy" in release.bundle_files(), "the Alloy config ships in the signed release"


def test_room_cannot_make_a_direct_outside_connection(rendered, tmp_path):
    import uuid

    room_networks = list(rendered["services"]["agent-rig"]["networks"])
    fixture = {
        "services": {"room": {"image": "postgres:16", "networks": room_networks}},
        "networks": {name: {"internal": rendered["networks"][name].get("internal", False)}
                     for name in room_networks},
    }
    file = tmp_path / "compose.json"
    file.write_text(json.dumps(fixture))
    compose = ["docker", "compose", "-p", "room-egress-" + uuid.uuid4().hex, "-f", str(file)]
    try:
        # No default route, and an actual TCP connect to a documentation address fails.
        subprocess.run([*compose, "run", "--rm", "--no-deps", "room", "bash", "-ec",
                        """awk '$2 == "00000000" { found=1 } END { exit found }' /proc/net/route
if timeout 3 bash -c 'exec 3<>/dev/tcp/192.0.2.1/443'; then exit 1; fi"""], check=True)
    finally:
        subprocess.run([*compose, "down", "--volumes"], check=True)


def test_trigger_signin_on_both_servers_uses_our_postgres(rendered):
    services = rendered["services"]
    for name in ("trigger-signin-api", "trigger-signin-login"):
        service = services[name]
        assert "@sha256:" in service["image"]
        assert service["user"].split(":")[0] not in {"", "0", "root"}
        assert service["cap_drop"] == ["ALL"]
        assert service["healthcheck"]["test"]
        assert "signin" in service["networks"]
        assert not service.get("labels") and not service.get("ports")
    assert set(services["trigger-signin-api"]["depends_on"]) == {"postgres"}
    assert set(services["trigger-signin-login"]["depends_on"]) == {"trigger-signin-api"}
    assert "signin-db" in services["postgres"]["networks"]
    assert rendered["networks"]["signin"]["internal"] and rendered["networks"]["signin-db"]["internal"]


def test_zenas_brain_runs_the_room_image_on_the_room_corridor_only(rendered, raw):
    services = rendered["services"]
    brain = services["zenas-brain"]
    assert raw["services"]["zenas-brain"]["x-product"] == "zenas"
    assert brain["image"] == services["agent-zenas"]["image"]
    assert brain["command"][:2] == ["uvicorn", "agents.zenas.core.brain_service:app"]
    assert "8001" in brain["command"]
    # Tank's task directory reaches zenas-brain:8001 on the Zenas corridor; nothing else, no route out.
    assert set(brain["networks"]) == {"tervory-gw-zenas"}
    assert rendered["networks"]["tervory-gw-zenas"]["internal"] is True
    env = brain["environment"]
    assert env["ZENAS_BRAIN_ENABLED"] == "placeholder-zenas_brain_enabled"
    assert env["TANK_URL"] == "http://tank:8000" and env["TANK_REGION"] == "us-east"
    assert env["TANK_KEY"] == "placeholder-tank_key_zenas"
    assert services["tank"]["environment"]["ZENAS_BRAIN_ENABLED"] == "placeholder-zenas_brain_enabled"


def test_skala_brain_reaches_only_tank_and_tank_reads_every_brain_switch(rendered, raw):
    networks, services = rendered["networks"], rendered["services"]
    brain = services["skala-brain"]
    assert raw["services"]["skala-brain"]["x-product"] == "skala-brain"
    assert set(brain["networks"]) == {"tervory-gw-skala"}
    assert networks["tervory-gw-skala"]["internal"] is True
    users = {name for name, s in services.items() if "tervory-gw-skala" in (s.get("networks") or {})}
    assert users == {"skala-brain", "tank"}, users
    assert brain["read_only"] is True and brain["cap_drop"] == ["ALL"]
    assert brain["environment"]["SKALA_BRAIN_ENABLED"] == "placeholder-skala_brain_enabled"
    assert brain["environment"]["TANK_KEY"] == "placeholder-tank_key_skala"
    tank = services["tank"]["environment"]
    for switch in ("MARKET_LAB", "RADIX", "TIGER", "TISAN", "TRIGGER", "ZENAS", "SKALA", "GHOST", "RIG"):
        assert tank[f"{switch}_BRAIN_ENABLED"] == f"placeholder-{switch.lower()}_brain_enabled", switch
    assert tank["TANK_KEY_SKALA"] == "placeholder-tank_key_skala"


# The slim zinzan layout (founder, 9 Dec 2026): Zin.Zan and all of Rig on one small server, with
# Tank, its stores, sign-in, the Workspace and MCP. Everything else carries the profile "full".
ZINZAN_SERVICES = {
    "cloudflared", "alloy", "server-health", "crawler-egress", "trigger-signin-api", "trigger-signin-login",
    "postgres", "redis", "qdrant", "r2-backup", "qdrant-follow", "agent-roles", "hermes", "litellm",
    "tank", "workspace", "mcp", "local-model", "local-model-large",
    "agent-rig", "rig-browser", "rig-browser-gateway", "rig-forge", "rig-forge-egress", "rig-brain", "rig-sandbox",
}


def test_zinzan_layout_runs_only_zinzan_and_rig_and_what_they_need(tmp_path):
    names, _, _ = release.setting_names()
    env = tmp_path / "names.env"
    env.write_text("".join(f"{name}=placeholder-{name.lower()}\n" for name in sorted(names)))
    result = subprocess.run(["docker", "compose", "--env-file", str(env), "--file", str(PRODUCTION),
                             "config", "--format", "json"], capture_output=True, text=True, cwd=PRODUCTION.parent,
                            env={k: v for k, v in os.environ.items() if k != "COMPOSE_PROFILES"})
    assert result.returncode == 0, result.stderr[-2000:]
    services = json.loads(result.stdout)["services"]
    assert set(services) == ZINZAN_SERVICES
    for name, service in services.items():
        missing = set(service.get("depends_on") or {}) - ZINZAN_SERVICES
        assert not missing, f"{name} depends on {missing}, which the zinzan layout does not run"


def test_every_other_service_is_in_the_full_profile(raw):
    for name, service in raw["services"].items():
        if name in ZINZAN_SERVICES:
            continue
        profiles = set(service.get("profiles") or [])
        assert profiles & {"full", "za", "tervor-gpu", "forge"}, f"{name} would also run in the zinzan layout"


FORGE = {"forgejo", "forge-runner", "forge-buildkit"}


def test_forge_is_capped_below_the_products_and_shares_no_network_with_them(rendered):
    """Founder, 15 Dec 2026: the forge on server a must not slow the live products."""
    services = rendered["services"]
    assert FORGE <= set(services)
    for name in ("forge-runner", "forge-buildkit"):
        assert int(services[name].get("cpu_shares") or 1024) <= 256, f"{name}: CI must yield CPU to the products"
    assert sum(float(services[n]["cpus"]) for n in FORGE) <= 5
    assert sum(int(services[n]["mem_limit"]) for n in FORGE) <= 12 * 1024 ** 3
    for name in FORGE:
        assert set(services[name]["networks"]) == {"forge"}, f"{name} joins a product network"
    for name, service in services.items():
        if name not in FORGE and name != "cloudflared":
            assert "forge" not in (service.get("networks") or {}), f"{name} can reach the forge"


def test_forge_runs_on_server_a_only_when_the_layout_says_so(tmp_path):
    (tmp_path / "ops/servers").mkdir(parents=True)
    layout = tmp_path / release.LAYOUT_FILE
    layout.write_text(json.dumps({"layout": "zinzan", "servers": ["a"], "forge": True}))
    on = release.profiles_for({}, ["a", "b", "gpu"], tmp_path)
    assert "forge" in on["a"] and "forge" not in on["b"] and "forge" not in on["gpu"]
    layout.write_text(json.dumps({"layout": "zinzan", "servers": ["a"]}))
    assert "forge" not in release.profiles_for({}, ["a"], tmp_path)["a"]
