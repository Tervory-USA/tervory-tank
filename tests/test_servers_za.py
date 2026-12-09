"""ZA on servers a and b (founder, 7 Dec 2026): za.tervory.com moves off Hostinger on server day.

The ZA stack keeps its own region on the new servers: its own Tank (TANK_REGION za), Hermes,
LiteLLM (config.za.yaml), Zenas room and its own Postgres, Redis and Qdrant on the servers
(founder, 8 Dec 2026: self-host), backed up to ZA's own R2 bucket, on its own networks. Rendered with `docker compose config` (no Docker daemon needed).
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION = ROOT / "ops/servers/docker-compose.production.yml"
ZA = {"za-postgres", "za-redis", "za-qdrant", "za-r2-backup", "za-qdrant-follow", "za-agent-roles", "za-hermes",
      "za-litellm", "za-tank", "agent-zenas-za", "zenas-brain-za"}
VALUES = {"ZA_POSTGRES_PASSWORD": "p", "ZA_QDRANT_API_KEY": "q", "ZA_AGENT_DB_PASSWORD_ZENAS": "z",
          "R2_ACCESS_KEY_ID_ZENAS": "k", "R2_SECRET_ACCESS_KEY_ZENAS": "s"}


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


release = _load("release_za", ROOT / "ops/servers/release.py")
cloudflare_setup = _load("cloudflare_setup_za", ROOT / "ops/servers/cloudflare_setup.py")


@pytest.fixture(autouse=True)
def full_layout(monkeypatch):
    """These tests are about the two-server layout (ops/servers/layout.json may say otherwise)."""
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: {"layout": "full", "servers": ("a", "b")})
    monkeypatch.setattr(cloudflare_setup, "layout_servers", lambda path=None: ("a", "b"))


def render(*profiles: str) -> dict:
    names = release.setting_names()[0]
    env = {name: f"placeholder-{name.lower()}" for name in names} | {"ZA_POSTGRES_USER": "tervory",
                                                                     "ZA_POSTGRES_DB": "tervory"}
    with tempfile.TemporaryDirectory() as folder:
        env_file = Path(folder) / "names.env"
        env_file.write_text("".join(f"{k}={v}\n" for k, v in sorted(env.items())))
        args = ["docker", "compose", "--env-file", str(env_file), "--file", str(PRODUCTION)]
        for profile in profiles:
            args += ["--profile", profile]
        result = subprocess.run([*args, "config", "--format", "json"], capture_output=True, text=True,
                                cwd=PRODUCTION.parent)
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def stacks():
    return render(), render("za")


def test_za_stack_runs_only_under_its_profile(stacks):
    off, on = stacks
    assert not ZA & set(off["services"])
    assert ZA <= set(on["services"])
    assert set(on["services"]) - ZA == set(off["services"]), "the za profile adds only the ZA stack"


def test_za_stack_keeps_its_own_region_stores_and_networks(stacks):
    _, on = stacks
    s = on["services"]
    for name in ("za-tank", "za-hermes", "za-litellm", "agent-zenas-za", "za-agent-roles", "zenas-brain-za"):
        assert s[name]["environment"]["TANK_REGION"] == "za", name
    tank = s["za-tank"]["environment"]
    assert "@za-postgres:5432/" in tank["DATABASE_URL"]
    assert tank["REDIS_URL"] == "redis://za-redis:6379/0" and tank["QDRANT_URL"] == "http://qdrant:6333"
    # ZA's own Qdrant answers as qdrant on ZA's store network only.
    assert s["za-qdrant"]["networks"]["za-stores"]["aliases"] == ["qdrant"]
    # Compared as items: a bare model-route lookup reads as a Tank bypass to test_tank_one_door.
    assert {"LITELLM_URL": "http://za-litellm:4000"}.items() <= tank.items()
    assert tank["ZENAS_AGENT_URL"] == "http://agent-zenas-za:8000"
    # The same release and switches as the main Tank (anchor), and no Coolify routing labels.
    main = s["tank"]["environment"]
    for name in ("SOURCE_COMMIT", "RELEASE_ID", "ENGINE_LEDGER_ENABLED", "ENGINE_STRIPE_METERING_ENABLED"):
        assert tank[name] == main[name], name
    assert not s["za-tank"].get("labels")
    assert s["za-tank"]["image"] == s["tank"]["image"], "one Tank build; the region is a setting"
    assert s["za-litellm"]["command"][:2] == ["--config", "/app/config.za.yaml"]
    assert "@za-postgres:5432/" in s["agent-zenas-za"]["environment"]["DATABASE_URL"]
    assert s["agent-zenas-za"]["environment"]["TANK_URL"] == "http://za-tank:8000"
    db = s["za-postgres"]
    assert db["image"] == s["postgres"]["image"] and db["environment"]["DB_STANZA"] == "za"
    assert db["environment"]["PGBACKREST_REPO1_S3_BUCKET"] == "tervory-zenas-za"
    assert db["environment"]["PGBACKREST_REPO1_PATH"] == "/servers-db/za"
    assert db["environment"]["PGBACKREST_REPO1_S3_KEY"] == "placeholder-r2_access_key_id_zenas"
    assert any(v["source"] == "za_pgdata" for v in db["volumes"])
    assert "--owner" in s["za-r2-backup"]["command"] and "zenas" in s["za-r2-backup"]["command"]
    za_nets = {"za", "za-stores", "tervory-gw-zenas-za"}
    for name in ZA:
        assert set(s[name]["networks"]) <= za_nets, name
    assert set(s["agent-zenas-za"]["networks"]) == {"tervory-gw-zenas-za"}
    # ZA's Tank finds the ZA brain under the same name the main Tank uses, on the ZA corridor only.
    assert set(s["zenas-brain-za"]["networks"]) == {"tervory-gw-zenas-za"}
    assert s["zenas-brain-za"]["networks"]["tervory-gw-zenas-za"]["aliases"] == ["zenas-brain"]
    assert "@za-postgres:5432/" in s["zenas-brain-za"]["environment"]["DATABASE_URL"]
    assert s["zenas-brain-za"]["environment"]["TANK_URL"] == "http://za-tank:8000"
    assert on["networks"]["tervory-gw-zenas-za"].get("internal") is True
    joined = {name for name, svc in s.items() if set(svc.get("networks") or {}) & za_nets} - ZA
    assert joined == {"cloudflared", "crawler-egress"}, "only the tunnel and the egress proxy join ZA's networks"
    for name in ZA:
        for dep in s[name].get("depends_on") or {}:
            assert dep in ZA, (name, dep)


def test_release_puts_za_on_a_and_b_and_refuses_it_half_configured():
    assert release.profiles_for(VALUES, release.ALL_ROLES) == {"a": ["full", "za"], "b": ["full", "za"], "gpu": []}
    both = release.profiles_for({**VALUES, "TERVOR_GPU_SERVING_ENABLED": "true"}, release.ALL_ROLES)
    assert both == {"a": ["tervor-gpu", "full", "za"], "b": ["tervor-gpu", "full", "za"], "gpu": ["tervor-gpu"]}
    assert release.profiles_for({"ZA_ON_SERVERS": "false"}, release.ROLES) == {"a": ["full"], "b": ["full"]}
    with pytest.raises(SystemExit, match="R2_ACCESS_KEY_ID_ZENAS"):
        release.profiles_for({k: v for k, v in VALUES.items() if k != "R2_ACCESS_KEY_ID_ZENAS"}, release.ROLES)
    with pytest.raises(SystemExit, match="true or false"):
        release.profiles_for({**VALUES, "ZA_ON_SERVERS": "yes"}, release.ROLES)


def test_cloudflare_routes_za_to_the_za_tank_only_and_balances_it():
    for role in release.ROLES:
        rules = cloudflare_setup.ingress(role, "tervory.com")
        za = [r for r in rules if r.get("hostname") == "za.tervory.com"]
        assert za == [{"hostname": "za.tervory.com", "path": cloudflare_setup.BLOCKED_PATHS, "service": "http_status:404"},
                      {"hostname": "za.tervory.com", "service": "http://za-tank:8000"}]
    assert "za.tervory.com" in cloudflare_setup.public_hosts("tervory.com")
