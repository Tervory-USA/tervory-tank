#!/usr/bin/env python3
"""Server releases without Coolify (founder, 25 Nov 2026). Runs only in CI (server-release.yml).

A release is one small image, ghcr.io/tervory-ai/tervory-tank/servers-release:<sha>-r<run>, that
holds the production compose files, every image pinned by commit tag and digest, and each
server's settings encrypted to that server alone, all listed with their sha256 in release.json
and signed with the release key (an ssh ed25519 key held only in the production environment).
Each server's updater (updater.py) pulls the tag server-<role> and applies a signed release.

  names    --out names.env             every setting name with a placeholder (CI renders the composes)
  plan     --sha S --out plan.json   the image of every production service at commit S: for each
                                     app, the newest commit at or before S whose images exist in
                                     GHCR (deploy-on-merge publishes the server engine matrix); for a
                                     product moved to its own repo (x-product: <name>), the commit
                                     and digest reviewed in ops/servers/products-lock.json
  build-edge --sha S                 build and push servers-edge:S in CI if it is not there yet
  bundle   --plan P --out DIR        files, settings (names from the compose files, values from
                                     the environment's secrets and variables), encryption, signature
                                     a plan also stops, naming them, when a product image was
                                     built against an older Tank than S (check_tank_current)
  servers  --want "a b"              the asked servers the layout has (layout.json), for the workflow
  rebuild-stale --sha S [--dry-run]  ask each product built against an older Tank to rebuild against
                                     S (a tank-updated repository_dispatch, sent with GH_TOKEN)
  check    --plan P                  what a deploy would stop on (missing settings by name, age
                                     public keys, the signing key), with no writes (op=release-plan)
  publish  --dir DIR --tag T         push the release image, print its digest
  The GPU server (role gpu, docker-compose.gpu.yml) is in a release only when the variable
  TERVOR_GPU_SERVER is true; its vLLM image is the official one at VLLM_VERSION, by digest.
  promote  --role R --digest D --sha S   server-R -> D (old one kept as server-R-previous), then
                                     wait until that server's Tank reports S; on timeout the tag
                                     goes back and the job fails, so the next server is never touched
  rollback --role R                  server-R <- server-R-previous (and the reverse), then wait

Engine switches (ENGINE_*_ENABLED) come only from ops/servers/engine-switches.json, never from
SERVER_SETTINGS or a variable: every change is a reviewed commit and reversible by a revert.
A release records its switches in release.json; a normal release never switches one on (that is
engine-rollout's job, one step at a time with the live proof) and never undoes a rollout that is
not in the file yet. Each release also has its own id, which Tank's /health reports, so a deploy
waits for this exact release and not just its commit.

Reuses deploy_images.py (#822): image names, the registry wrapper and tag compensation.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    """The repo's scripts are not a package: load one by path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


deploy_images = _load("deploy_images", ROOT / ".github" / "scripts" / "deploy_images.py")
db_passphrase = _load("servers_db_passphrase", ROOT / "ops" / "servers" / "db" / "passphrase.py")
signin_system_key = _load("servers_signin_system_key", ROOT / "ops" / "servers" / "signin_system_key.py")

PRODUCTION = "ops/servers/docker-compose.production.yml"
# Products moved to their own repos (founder, 25 Nov 2026). Each line names the product repo,
# the commit its image was built from, the image repo ghcr.io/tervory-ai/<product> and the
# digest; every change to a line is a reviewed pull request (product-image.yml opens it).
LOCK = "ops/servers/products-lock.json"
PRODUCT_IMAGE = re.compile(r"ghcr\.io/tervory-(?:ai|usa)/[a-z0-9][a-z0-9-]*")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
MIRROR_TREE_LABEL = "org.tervory.mirror.tree"
# One Tank (founder, 28 Nov 2026): no product repo holds a copy of Tank. A product image is built
# against a Tank commit and says which (product-image.yml); its lock line repeats both values.
TANK_COMMIT_LABEL = "org.tervory.tank.commit"
TANK_PATHS_LABEL = "org.tervory.tank.paths"
TANK_UPDATED_EVENT = "tank-updated"
CURRENT, STALE = "CURRENT", "STALE"
GPU = "ops/servers/docker-compose.gpu.yml"
REGISTRY = deploy_images.SERVER_REGISTRY
RELEASE_REPO = f"{REGISTRY}/servers-release"
EDGE_REPO = f"{REGISTRY}/servers-edge"
# Our own Postgres (ops/servers/db, founder 8 Dec 2026): built in CI with the edge image.
DB_REPO = f"{REGISTRY}/servers-db"
CLOUDFLARED_REPO = "docker.io/cloudflare/cloudflared"
VLLM_REPO = "docker.io/vllm/vllm-openai"
# Grafana Alloy (monitoring, ships to Grafana Cloud). The version lives in the repository so a
# change is reviewed; the release pins the digest that tag has at release time, and the server
# refuses anything else (updater.IMAGE_RULES).
ALLOY_REPO = "docker.io/grafana/alloy"
ALLOY_VERSION = (ROOT / "ops/servers/monitoring/alloy-version").read_text().strip()
# The forge (our own git + CI, 15 Dec 2026): Forgejo and rootless BuildKit, upstream images at the
# versions in ops/forge/*-version, pinned by digest in the release like Alloy.
FORGEJO_REPO = "codeberg.org/forgejo/forgejo"
FORGEJO_VERSION = (ROOT / "ops/forge/forgejo-version").read_text().strip()
BUILDKIT_REPO = "docker.io/moby/buildkit"
BUILDKIT_VERSION = (ROOT / "ops/forge/buildkit-version").read_text().strip()
FORGE_PROFILE = "forge"
ROLES = ("a", "b")              # the load-balanced servers
ALL_ROLES = (*ROLES, "gpu")     # plus the GPU server, which is in no load balancer
GPU_PROFILE = "tervor-gpu"
# South Africa on servers a and b (founder, 7 Dec 2026): za.<domain> moves here on server day.
ZA_PROFILE = "za"
ZA_SWITCH = "ZA_ON_SERVERS"
# Without these the ZA Tank has no database, cache or vector store of its own, so a release
# with ZA on refuses to build rather than start a ZA stack that cannot answer.
# ZA's Postgres, Redis and Qdrant run on the servers (za-postgres, za-redis, za-qdrant); these are
# their passwords and the key of ZA's own backup bucket.
ZA_REQUIRED = ("ZA_POSTGRES_PASSWORD", "ZA_QDRANT_API_KEY", "ZA_AGENT_DB_PASSWORD_ZENAS",
               "R2_ACCESS_KEY_ID_ZENAS", "R2_SECRET_ACCESS_KEY_ZENAS")
# Which services and servers a release runs (founder, 9 Dec 2026): "zinzan" is the slim layout
# for Zin.Zan and Rig side by side, on server a only: Tank and its stores, all of Rig (room,
# browser, forge, brain and sandbox), sign-in, the Workspace and MCP.
# Every service marked with the profile "full" in docker-compose.production.yml (the other
# products, their brains, sandboxes and browsers) and ZA stay off. "full" is the two-server
# layout. Growing is a one-line change here: the database follows through its R2 backups.
LAYOUT_FILE = "ops/servers/layout.json"
# Shared keys the release derives from TRIGGER_SIGNIN_MASTERKEY when SERVER_SETTINGS has none.
DERIVED_SHARED_KEYS = ("TANK_WORKSPACE_ASSERTION_KEY", "CLIENT_SIGNON_RATE_KEY", "CLIENT_SIGNON_INGRESS_KEY",
                       "ZINZAN_TNGO_SERVICE_TOKEN",
                       # Database logins (14 Dec 2026): Tank's tenant login tank_app (tank/db_roles.py)
                       # and Rig's admin login agent_rig_admin (agents/_chassis/chassis/roles.py).
                       "TANK_DB_PASSWORD", "AGENT_DB_ADMIN_PASSWORD_RIG",
                       # The forge (15 Dec 2026): Forgejo's own keys.
                       "FORGE_SECRET_KEY", "FORGE_INTERNAL_TOKEN")
FULL_PROFILE = "full"
LAYOUTS = {"full": (("a", "b"),), "zinzan": (("a",), ("a", "b"))}
# Brains run only in the full layout; a slim release refuses a switch that would call one.
# Rig's brain runs in both layouts (Rig works beside Zin.Zan).
BRAIN_SWITCHES = ("GHOST_BRAIN_ENABLED", "MARKET_LAB_BRAIN_ENABLED",
                  "RADIX_BRAIN_ENABLED", "TIGER_BRAIN_ENABLED", "TISAN_BRAIN_ENABLED",
                  "TRIGGER_BRAIN_ENABLED", "ZENAS_BRAIN_ENABLED", "SKALA_BRAIN_ENABLED")
SHA = deploy_images.SHA
VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:?[?-])?")
RELEASE_PROVIDED = {"RELEASE_SHA", "RELEASE_ID", "SERVER_ROLE", "COMPOSE_PROFILES", "CLOUDFLARE_TUNNEL_TOKEN",
                    # Filled per room by the updater's rooms door (updater.py ROOM_SETTINGS).
                    "RIG_ROOM_TENANT", "RIG_ROOM_NAME", "RIG_ROOM_DATA_VOLUME", "RIG_ROOM_DB_VOLUME",
                    "RIG_ROOM_NETWORK", "RIG_ROOM_DB_PASSWORD",
                    "AUTUMBRA_ROOM_TENANT", "AUTUMBRA_ROOM_NAME", "AUTUMBRA_ROOM_DATA_VOLUME",
                    "AUTUMBRA_ROOM_HEALTH_VOLUME", "AUTUMBRA_ROOM_NETWORK", "AUTUMBRA_ROOM_SITE",
                    "AUTUMBRA_ROOM_EDGE_TOKEN"}
RELEASE_ID = re.compile(r"[0-9a-f]{16}")
# A required setting of a service that does not run on the servers still has to be set,
# because Compose reads every service of a file it extends. It gets this value instead.
NOT_ON_SERVERS = "not-used-on-the-servers"


# ---------------------------------------------------------------- reading the compose files

def load_yaml(text: str) -> dict:
    """YAML with Compose's !reset and !override tags (they keep their value, marked)."""
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def tagged(loader, node):
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node, deep=True)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        return loader.construct_scalar(node)

    Loader.add_constructor("!reset", tagged)
    Loader.add_constructor("!override", tagged)
    return yaml.load(text, Loader=Loader) or {}


@dataclass(frozen=True)
class Need:
    var: str          # IMAGE_* setting in the production file
    service: str      # production service name
    kind: str         # app | edge | cloudflared | alloy | pinned | product
    repo: str = ""
    compose: str = "" # source compose (repo path) for app images
    source: str = ""  # source service name (for a product: the product's name in the lock)


def load_lock(root: Path = ROOT) -> dict[str, dict]:
    """products-lock.json -> {product: entry}. A malformed file stops the release."""
    path = root / LOCK
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if data.get("schema") != 1 or not isinstance(data.get("products"), dict):
        raise ValueError(f"{LOCK}: expected schema 1 with a products map")
    for name, entry in data["products"].items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
            raise ValueError(f"{LOCK}: bad product name {name!r}")
        if not re.fullmatch(r"Tervory-AI/tervory-[a-z0-9-]+", str(entry.get("repo", ""))):
            raise ValueError(f"{LOCK}: {name} must name its Tervory-AI repo")
        if entry.get("image") not in (f"ghcr.io/tervory-ai/{name}", f"ghcr.io/tervory-usa/{name}"):
            raise ValueError(f"{LOCK}: {name} image must be ghcr.io/tervory-ai/{name} or ghcr.io/tervory-usa/{name}")
        commit, digest = entry.get("commit"), entry.get("digest")
        if (commit is None) != (digest is None):
            raise ValueError(f"{LOCK}: {name} needs both a commit and a digest, or neither (not built yet)")
        if commit is not None and not (SHA.fullmatch(str(commit)) and DIGEST.fullmatch(str(digest))):
            raise ValueError(f"{LOCK}: {name} commit must be a full sha and digest sha256:<64 hex>")
    return data["products"]


def compose_of(role: str) -> str:
    return GPU if role == "gpu" else PRODUCTION


def needs(root: Path = ROOT, compose: str = PRODUCTION) -> list[Need]:
    data = load_yaml((root / compose).read_text())
    base = PurePosixPath(compose).parent
    out = []
    for name, service in data["services"].items():
        image = str(service.get("image", ""))
        match = re.fullmatch(r"\$\{(IMAGE_[A-Z0-9_]+):\?[^}]*\}", image)
        if not match:
            # LanguageTool inherits a third-party digest from its source compose.
            ext = service.get("extends") or {}
            inherited = ""
            if ext.get("file") and not image:
                source = load_yaml((root / base / ext["file"]).read_text())["services"][ext["service"]]
                inherited = str(source.get("image", ""))
            if (not re.fullmatch(r"[^@$]+@sha256:[0-9a-f]{64}", inherited)
                    or inherited.startswith(("ghcr.io/tervory-ai/", "ghcr.io/tervory-usa/"))
                    or service.get("x-product")):
                raise ValueError(f"{name}: expected a release image setting or an inherited upstream digest")
            continue
        var = match[1]
        if var == "IMAGE_SERVERS_EDGE":
            out.append(Need(var, name, "edge", EDGE_REPO))
        elif var == "IMAGE_SERVERS_DB":
            out.append(Need(var, name, "edge", DB_REPO))
        elif var == "IMAGE_CLOUDFLARED":
            out.append(Need(var, name, "cloudflared", CLOUDFLARED_REPO))
        elif var == "IMAGE_VLLM":
            out.append(Need(var, name, "vllm", VLLM_REPO))
        elif var == "IMAGE_ALLOY":
            out.append(Need(var, name, "alloy", ALLOY_REPO))
        elif var == "IMAGE_FORGEJO":
            out.append(Need(var, name, "pinned", FORGEJO_REPO, source=FORGEJO_VERSION))
        elif var == "IMAGE_BUILDKIT":
            out.append(Need(var, name, "pinned", BUILDKIT_REPO, source=BUILDKIT_VERSION))
        elif service.get("x-product"):
            product = str(service["x-product"])
            entry = load_lock(root).get(product)
            if not entry:
                raise ValueError(f"{name}: product {product} has no line in {LOCK}")
            expected = "IMAGE_PRODUCT_" + re.sub(r"[^A-Z0-9]", "_", product.upper())
            if var != expected:
                raise ValueError(f"{name}: image setting {var} should be {expected}")
            out.append(Need(var, name, "product", entry["image"], source=product))
        else:
            # x-image-from wins: the ZA services extend docker-compose.za.yml for their settings
            # but run the main stack's image (one Tank build; the region is a setting).
            ext = service.get("x-image-from") or service.get("extends") or {}
            if not ext.get("file"):
                raise ValueError(f"{name}: say which compose file builds its image (extends or x-image-from)")
            compose = str(PurePosixPath(os.path.normpath(str(base / ext["file"]))))
            source = ext["service"]
            repo = deploy_images.image_repo(compose, source, server=True)
            expected = "IMAGE_" + re.sub(r"[^A-Z0-9]", "_", repo.rsplit("/", 1)[1].upper())
            if var != expected:
                raise ValueError(f"{name}: image setting {var} should be {expected} ({repo})")
            out.append(Need(var, name, "app", repo, compose, source))
    return out


def engine_matrix(root: Path = ROOT) -> list[dict[str, str]]:
    """Build only Tank services selected by the server composes. Room builds belong to the product owners."""
    sources = {(n.compose, n.source) for compose in (PRODUCTION, GPU)
               for n in needs(root, compose) if n.kind == "app"}
    engines = {s.service for s in deploy_images.built_services("docker-compose.yml", root)}
    for compose, service in sorted(sources):
        if compose != "docker-compose.yml" or service not in engines:
            raise ValueError(f"{compose} {service}: expected a Tank engine build or an x-product lock")
    return [{"compose": compose, "service": service} for compose, service in sorted(sources)]


def _host_files(compose: str, volumes) -> set[str]:
    out = set()
    for volume in volumes or []:
        text = volume if isinstance(volume, str) else str(volume.get("source", ""))
        if text.startswith("./"):
            host = text.split(":", 1)[0]
            out.add(str(PurePosixPath(os.path.normpath(str(PurePosixPath(compose).parent / host)))))
    return out


def compose_files(root: Path = ROOT, compose: str = PRODUCTION) -> list[str]:
    """Every file one server compose reads on a server, as repo paths."""
    data = load_yaml((root / compose).read_text())
    base = PurePosixPath(compose).parent
    files = {compose}
    for service in data["services"].values():
        files |= _host_files(compose, service.get("volumes"))
        ext = service.get("extends")
        if not ext:
            continue
        source_file = str(PurePosixPath(os.path.normpath(str(base / ext["file"]))))
        files.add(source_file)
        source = load_yaml((root / source_file).read_text())["services"][ext["service"]]
        files |= _host_files(source_file, source.get("volumes"))
    files |= set(room_files(root, compose).values())
    return sorted(files)


def room_files(root: Path = ROOT, compose: str = PRODUCTION) -> dict[str, str]:
    """The rooms door's templates (x-tervory-rooms): product -> repo path of its room compose."""
    data = load_yaml((root / compose).read_text())
    base = PurePosixPath(compose).parent
    return {product: str(PurePosixPath(os.path.normpath(str(base / rel))))
            for product, rel in (data.get("x-tervory-rooms") or {}).items()}


def bundle_files(root: Path = ROOT) -> list[str]:
    """Every file the server composes (a and b, and the GPU server) read, as repo paths."""
    return sorted(set(compose_files(root, PRODUCTION)) | set(compose_files(root, GPU)))


def setting_names(root: Path = ROOT, compose: str = PRODUCTION) -> tuple[set[str], set[str], set[str]]:
    """(every name, names required anywhere, names used by a service that runs on the servers)."""
    every, required = set(), set()
    rooms = set(room_files(root, compose).values())
    for rel in compose_files(root, compose):
        if not rel.endswith(".yml") or rel in rooms:
            continue
        for name, mark in VAR.findall((root / rel).read_text()):
            every.add(name)
            if mark in (":?", "?"):
                required.add(name)
    import yaml
    used: set[str] = set()
    production = load_yaml((root / compose).read_text())
    base = PurePosixPath(compose).parent
    override_fields = {}
    nodes = {key.value: value for key, value in yaml.compose((root / compose).read_text()).value}
    for name, node in nodes["services"].value:
        override_fields[name.value] = {k.value for k, v in node.value if v.tag in ("!override", "!reset")}
    # A room runs on the servers: every name its template reads is shipped there. None stops a
    # release: a room that lacks one fails to start and Tank's order says so (rooms_door.py).
    for rel in rooms:
        names = {n for n, _ in VAR.findall((root / rel).read_text())}
        every |= names
        used |= names
    for name, service in production["services"].items():
        for config in service.get("configs", []):
            source = config if isinstance(config, str) else config["source"]
            used.update(n for n, _ in VAR.findall(yaml.safe_dump(production["configs"][source])))
        used |= {n for n, _ in VAR.findall(yaml.safe_dump(service))}
        ext = service.get("extends")
        if ext:
            compose = str(PurePosixPath(os.path.normpath(str(base / ext["file"]))))
            source = load_yaml((root / compose).read_text())["services"][ext["service"]]
            inherited = {k: v for k, v in source.items() if k not in override_fields[name]}
            used |= {n for n, _ in VAR.findall(yaml.safe_dump(inherited))}
    return every, required, used


# ---------------------------------------------------------------- engine switches

SWITCHES = "ops/servers/engine-switches.json"
# The agreed switch-on order (tests/engine_all_on_world.py holds the same list).
ENGINE_ORDER = tuple("ENGINE_" + name + "_ENABLED" for name in (
    "LEDGER", "STATUS_NUMBERS", "C1", "C4", "C5_ALL_PROVIDERS", "SHARED_WORK", "IDEMPOTENCY",
    "CODE_GATE", "CODE_PROGRESS", "CODE_TOOL_LIMITS", "CODE_PREFLIGHT", "CODE_SPIN",
    "CODE_SLICING", "CODE_OUTPUT_CAPS", "CODE_TENANT_CAPS", "CODE_FIX_MEMORY",
    "CODE_ROLLBACK", "CODE_DIFFS", "CODE_ADMISSION", "ROUTER_LATENCY", "ROUTER",
    "SHADOW_COVERAGE", "LEARNING_REPLAY", "ROLLBACK", "I8", "SEMANTIC_CALIBRATION", "STRIPE_METERING"))
ENGINE_STRIPE = "ENGINE_STRIPE_METERING_ENABLED"
# Tank reads these three as the older literal '1'; every other switch is the literal 'true'.
ENGINE_ONE = frozenset({"ENGINE_C1_ENABLED", "ENGINE_C4_ENABLED", "ENGINE_I8_ENABLED"})
SWITCH_VALUES = {"true": True, "1": True, "false": False}
ENGINE_SWITCH = re.compile(r"ENGINE_[A-Z0-9_]+_ENABLED")


class SwitchError(SystemExit):
    """A refused switch file or switch change. Messages hold names only."""


def short(name: str) -> str:
    return name.removeprefix("ENGINE_").removesuffix("_ENABLED")


def engine_on_value(name: str) -> str:
    return "1" if name in ENGINE_ONE else "true"


def order_error(state: dict[str, bool]) -> str:
    """'' when the switches that are on are a prefix of ENGINE_ORDER, else what is wrong."""
    first_off = next((i for i, name in enumerate(ENGINE_ORDER) if not state.get(name)), len(ENGINE_ORDER))
    ahead = [name for name in ENGINE_ORDER[first_off + 1:] if state.get(name)]
    if not ahead:
        return ""
    return (f"{short(ENGINE_ORDER[first_off])} is off but later steps are on: "
            + ", ".join(short(n) for n in ahead))


def reached(state: dict[str, bool]) -> str:
    """The last step switched on ('' when none is)."""
    on = [name for name in ENGINE_ORDER if state.get(name)]
    return short(on[-1]) if on else ""


def parse_switches(data: object, where: str = SWITCHES) -> dict[str, bool]:
    """Every name of ENGINE_ORDER exactly once, each "true", "1" or "false", on ones in order."""
    if not isinstance(data, dict):
        raise SwitchError(f"{where} must be one JSON object of switch names")
    unknown = sorted(str(k) for k in data if k not in ENGINE_ORDER)
    if unknown:
        raise SwitchError(f"{where} holds names that are not engine switches: " + ", ".join(unknown))
    missing = [name for name in ENGINE_ORDER if name not in data]
    if missing:
        raise SwitchError(f"{where} is missing switches: " + ", ".join(missing))
    bad = sorted(name for name, value in data.items() if not isinstance(value, str) or value not in SWITCH_VALUES)
    if bad:
        raise SwitchError(f"{where}: switches take only \"true\", \"1\" or \"false\": " + ", ".join(bad))
    state = {name: SWITCH_VALUES[data[name]] for name in ENGINE_ORDER}
    problem = order_error(state)
    if problem:
        raise SwitchError(f"{where}: {problem}")
    return state


def load_switches(path: Path) -> dict[str, bool]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        raise SwitchError(f"{path.name} is not readable JSON") from None
    return parse_switches(data, path.name)


def switch_file(state: dict[str, bool]) -> str:
    """The switch file body for a state (one line per switch, in ENGINE_ORDER)."""
    rows = [f'  "{name}": "{engine_on_value(name) if state.get(name) else "false"}"' for name in ENGINE_ORDER]
    return "{\n" + ",\n".join(rows) + "\n}\n"


def switch_settings(state: dict[str, bool]) -> dict[str, str]:
    """Settings for a state: each switch's literal on value, or false."""
    return {name: engine_on_value(name) if state.get(name) else "false" for name in ENGINE_ORDER}


def refuse_duplicates(sources: dict[str, Iterable[str]]) -> None:
    """A switch lives only in the switch file: refuse it in SERVER_SETTINGS or a variable."""
    found = []
    for source, names in sources.items():
        dupes = sorted(n for n in names if ENGINE_SWITCH.fullmatch(n))
        if dupes:
            found.append(f"{source}: " + ", ".join(dupes))
    if found:
        raise SwitchError("Engine switches are set only in " + SWITCHES + ". Remove them from "
                          + "; ".join(found))


@dataclass(frozen=True)
class Live:
    role: str
    switches: dict[str, bool] | None   # None: the live release predates recorded switches
    source: str                        # "file" or "rollout"


DAY_ONE = "ops/servers/engine-day-one.json"


# Model provider keys that may be kept as their own production secrets (each wins over SERVER_SETTINGS).
PROVIDER_KEY_SECRETS = ("HF_INFERENCE_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
                        "XAI_API_KEY", "DEEPSEEK_API_KEY", "MOONSHOT_API_KEY")


def day_one_state(root: Path = ROOT) -> dict[str, bool]:
    return load_switches(root / DAY_ONE)


def check_change(live: list[Live], new: dict[str, bool], *, rollout: bool) -> None:
    """A normal release may switch off (a reviewed revert of the file) but never on, and never
    over a rollout the file does not hold yet. engine-rollout checks its own single step."""
    if rollout:
        return
    if new == day_one_state():
        # Founder, 7 Dec 2026 (engine-day-one.json): day one runs with every engine feature on.
        # The file reaching exactly that profile is his decision, not a step-by-step rollout;
        # op=rollback still takes a server back to the release before it.
        return
    turned_on, unmerged = set(), set()
    for server in live:
        current = server.switches if server.switches is not None else {}
        turned_on |= {n for n in ENGINE_ORDER if new.get(n) and not current.get(n)}
        if server.source == "rollout" and server.switches is not None and server.switches != new:
            unmerged.add(server.role)
    if turned_on:
        raise SwitchError("This release would switch on " + ", ".join(short(n) for n in ENGINE_ORDER if n in turned_on)
                          + ". Switch-ons go through engine-rollout (one step at a time, each proven live).")
    if unmerged:
        raise SwitchError("Server " + " and ".join(sorted(unmerged)) + " runs switches from an engine-rollout that "
                          + SWITCHES + " does not hold yet. Merge that rollout's switch-file pull request first.")


# ---------------------------------------------------------------- plan

def ancestors(sha: str, root: Path = ROOT, limit: int = 300) -> list[str]:
    out = subprocess.run(["git", "rev-list", "--first-parent", f"--max-count={limit}", sha],
                         cwd=root, capture_output=True, text=True, check=True)
    return out.stdout.split()


def resolve(sha: str, wanted: list[Need], digest: Callable[[str], str], history: list[str], *,
            cloudflared_version: str, vllm_version: str = "", alloy_version: str = ALLOY_VERSION,
            lock: dict[str, dict] | None = None, product_refs: dict[str, str] | None = None) -> dict[str, str]:
    """IMAGE_* -> repo:tag@sha256:digest. All images of one app come from the same commit."""
    if not SHA.fullmatch(sha):
        raise ValueError("the release commit must be a full 40-character sha")
    refs: dict[str, str] = {}
    apps: dict[str, list[Need]] = {}
    for need in wanted:
        if need.kind == "product":
            if product_refs is None:
                entry = (lock if lock is not None else load_lock()).get(need.source)
                refs[need.var] = product_ref(need.source, entry, digest)
            else:
                refs[need.var] = product_refs[need.source]
        elif need.kind == "app":
            apps.setdefault(need.compose, []).append(need)
        elif need.kind == "alloy":
            if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", alloy_version or ""):
                raise ValueError("ops/servers/monitoring/alloy-version must name an Alloy release, like v1.22.0")
            found = digest(f"{need.repo}:{alloy_version}")
            if not found:
                raise deploy_images.MissingImage(f"grafana/alloy {alloy_version} was not found")
            refs[need.var] = f"{need.repo}:{alloy_version}@{found}"
        elif need.kind == "pinned":
            # An upstream image at the version kept in the repository (the forge's Forgejo, BuildKit).
            if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+(-rootless)?", need.source or ""):
                raise ValueError(f"{need.repo}: the version file must name a release, not {need.source!r}")
            found = digest(f"{need.repo}:{need.source}")
            if not found:
                raise deploy_images.MissingImage(f"{need.repo} {need.source} was not found")
            refs[need.var] = f"{need.repo}:{need.source}@{found}"
        elif need.kind == "edge":
            found = digest(f"{need.repo}:{sha}")
            if not found:
                raise deploy_images.MissingImage(f"{need.repo.rsplit('/', 1)[1]} has no image for {sha[:8]} "
                                                 "(build-edge runs first)")
            refs[need.var] = f"{need.repo}:{sha}@{found}"
        elif need.kind == "vllm":
            # The official vLLM image, at the release the founder set, pinned here by digest.
            if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", vllm_version or ""):
                raise ValueError("set the repository variable VLLM_VERSION to a vLLM release, like v0.11.0")
            found = digest(f"{need.repo}:{vllm_version}")
            if not found:
                raise deploy_images.MissingImage(f"vLLM {vllm_version} was not found")
            refs[need.var] = f"{need.repo}:{vllm_version}@{found}"
        else:
            if not re.fullmatch(r"[0-9]{4}\.[0-9]{1,2}\.[0-9]+", cloudflared_version or ""):
                raise ValueError("ops/servers/cloudflared-version (or the CLOUDFLARED_VERSION override) must be a "
                                 "cloudflared release, like 2026.10.7")
            found = digest(f"{need.repo}:{cloudflared_version}")
            if not found:
                raise deploy_images.MissingImage(f"cloudflared {cloudflared_version} was not found")
            refs[need.var] = f"{need.repo}:{cloudflared_version}@{found}"
    for compose, group in sorted(apps.items()):
        for commit in history:
            digests = {n.var: digest(f"{n.repo}:{commit}") for n in group}
            if all(digests.values()):
                for need in group:
                    refs[need.var] = f"{need.repo}:{commit}@{digests[need.var]}"
                break
        else:
            names = ", ".join(sorted(n.service for n in group))
            raise deploy_images.MissingImage(
                f"{deploy_images.compose_key(compose)}: no commit at or before {sha[:8]} has images for {names}")
    return refs


def product_ref(product: str, entry: dict | None, digest: Callable[[str], str]) -> str:
    """The reviewed image of a moved product: refused unless GHCR has exactly the locked digest."""
    if not entry or not entry.get("commit") or not entry.get("digest"):
        raise deploy_images.MissingImage(f"{product}: {LOCK} has no built commit and digest yet")
    image, commit, locked = entry["image"], entry["commit"], entry["digest"]
    if not PRODUCT_IMAGE.fullmatch(image):
        raise ValueError(f"{product}: {image} is not a ghcr.io/tervory-ai product image")
    tag = f"{image}:{commit}"
    try:
        found = digest(tag)
    except deploy_images.PullDenied as exc:
        raise deploy_images.MissingImage(
            f"{exc}. Check the organisation secret GHCR_PULL_TOKEN and its owner's read:packages access."
        ) from None
    if not found:
        raise deploy_images.MissingImage(
            f"{product}: {tag} was not found. Verify the published tag in {entry['repo']} "
            "and the organisation pull identity (GHCR_PULL_TOKEN).")
    if found != locked:
        raise deploy_images.MissingImage(
            f"{product}: {tag} is {found}, not the digest in {LOCK} ({locked})")
    return f"{image}:{commit}@{locked}"


def git_tree(sha: str, path: str, root: Path = ROOT) -> str:
    out = subprocess.run(["git", "rev-parse", f"{sha}:{path}"], cwd=root, capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def check_mirrors(sha: str, lock: dict[str, dict], digest: Callable[[str], str], *,
                  tree: Callable[[str, str], str] = git_tree,
                  labels: Callable[[str], dict[str, str]] = deploy_images.Registry().image_labels) -> None:
    """A path Tank keeps as a mirror of a product repo (MOVED-PATHS.txt "mirror") ships in Tank's
    own image. The release refuses it unless it is exactly the tree the locked product image was
    built from: same tree in this commit, and an image at the locked digest that says so."""
    for product, entry in sorted(lock.items()):
        mirror = entry.get("mirror")
        if not mirror:
            continue
        here = tree(sha, mirror["path"])
        if not here or here != mirror.get("tree"):
            raise deploy_images.MissingImage(
                f"{product}: {mirror['path']} at {sha[:8]} is not the tree {LOCK} records")
        if not entry.get("commit"):
            continue  # not built yet: Tank holds the tree it had when the product moved
        ref = product_ref(product, entry, digest).split(":", 1)[0] + "@" + entry["digest"]
        found = labels(ref)
        if found.get("org.opencontainers.image.revision") != entry["commit"] or found.get(MIRROR_TREE_LABEL) != here:
            raise deploy_images.MissingImage(
                f"{product}: the locked image was not built from {entry['commit'][:8]} with this {mirror['path']}")


def git_diff(tank_commit: str, sha: str, paths: list[str], root: Path = ROOT) -> int:
    """Exit code of `git diff --quiet <tank_commit> <sha> -- <paths>`: 0 same, 1 changed, else unknown."""
    return subprocess.run(["git", "diff", "--quiet", tank_commit, sha, "--", *paths],
                          cwd=root, capture_output=True).returncode


def tank_status(sha: str, lock: dict[str, dict], digest: Callable[[str], str], *,
                diff: Callable[[str, str, list[str]], int] = git_diff,
                labels: Callable[[str], dict[str, str]] | None = deploy_images.Registry().image_labels,
                ) -> dict[str, str]:
    """Each product -> CURRENT or STALE against the Tank of release commit sha.

    A product image is built against one Tank commit and copies a few Tank paths (COPY --from=tank).
    It is CURRENT when it copies none, or when none of those paths differ between that commit and
    sha. With no recorded Tank commit, or a commit git cannot compare, it is STALE. The lock line and
    the locked image must say the same (labels=None skips the image, for rebuild-stale, which only
    asks for rebuilds and reads no registry)."""
    out: dict[str, str] = {}
    for product, entry in sorted(lock.items()):
        tank_commit, tank_paths = entry.get("tank_commit"), entry.get("tank_paths")
        if labels is not None and entry.get("commit") and entry.get("digest"):
            ref = product_ref(product, entry, digest).split(":", 1)[0] + "@" + entry["digest"]
            found = labels(ref)
            if ((found.get(TANK_COMMIT_LABEL) or "") != (tank_commit or "")
                    or (found.get(TANK_PATHS_LABEL) or "") != (tank_paths or "")):
                raise deploy_images.MissingImage(
                    f"{product}: the locked image and {LOCK} name a different Tank commit or Tank paths")
        if not isinstance(tank_commit, str) or not SHA.fullmatch(tank_commit) or not isinstance(tank_paths, str):
            out[product] = STALE
        elif not tank_paths.split():
            out[product] = CURRENT
        else:
            out[product] = CURRENT if diff(tank_commit, sha, tank_paths.split()) == 0 else STALE
    return out


def check_tank_current(sha: str, lock: dict[str, dict], digest: Callable[[str], str], *,
                       diff: Callable[[str, str, list[str]], int] = git_diff,
                       labels: Callable[[str], dict[str, str]] | None = deploy_images.Registry().image_labels,
                       ) -> list[str]:
    """The products whose image was built against an older Tank than sha, sorted."""
    return sorted(name for name, state in tank_status(sha, lock, digest, diff=diff, labels=labels).items()
                  if state == STALE)


def stale_message(stale: list[str]) -> str:
    return (f"Built against an older Tank: {', '.join(stale)}. Run server-release op=rebuild-stale, "
            "merge the lock pull requests it produces, then run this again.")


def active_layout_products(root: Path = ROOT) -> set[str] | None:
    """Product names active in the current layout, or None for the full layout (every product)."""
    if load_layout(root)["layout"] == "full":
        return None
    data = load_yaml((root / PRODUCTION).read_text())
    return {
        str(service["x-product"])
        for service in data["services"].values()
        if service.get("x-product") and FULL_PROFILE not in (service.get("profiles") or ())
    }


def require_tank_current(sha: str, root: Path, lock: dict[str, dict], digest: Callable[[str], str],
                         labels: Callable[[str], dict[str, str]], *,
                         active: set[str] | None = None) -> None:
    """A plan (and so every deploy) lists each product's Tank and stops when an active one is behind."""
    states = tank_status(sha, lock, digest, labels=labels,
                         diff=lambda commit, release, paths: git_diff(commit, release, paths, root))
    for name, state in states.items():
        note = " (inactive in layout)" if active is not None and name not in active else ""
        print(f"{name:40} tank {str(lock[name].get('tank_commit') or '-')[:12]:12} {state}{note}", flush=True)
    stale = sorted(name for name, state in states.items()
                   if state == STALE and (active is None or name in active))
    if stale:
        raise deploy_images.MissingImage(stale_message(stale))


def post_dispatch(repo: str, body: dict, token: str) -> int:
    """POST one repository_dispatch event; the HTTP status (0 when GitHub was not reached)."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/dispatches", data=json.dumps(body).encode(), method="POST",
        headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
                 "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "tervory-tank-release"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, TimeoutError):
        return 0


def rebuild_stale(sha: str, lock: dict[str, dict], *, token: str, dry_run: bool = False,
                  diff: Callable[[str, str, list[str]], int] = git_diff,
                  post: Callable[[str, dict, str], int] = post_dispatch) -> int:
    """Ask each stale product's repo, once, to rebuild against sha. 0 = every request was accepted."""
    if not SHA.fullmatch(sha):
        raise SystemExit("--sha must be a full 40-character commit")
    stale = check_tank_current(sha, lock, lambda ref: "", diff=diff, labels=None)
    repos = sorted({lock[name]["repo"] for name in stale})
    if not repos:
        print(f"Every product is built against the Tank of {sha[:12]}; nothing to rebuild.")
        return 0
    body = {"event_type": TANK_UPDATED_EVENT, "client_payload": {"tank_ref": sha}}
    if dry_run:
        for repo in repos:
            print(f"{repo} would be sent {json.dumps(body)}")
        return 0
    if not token:
        raise SystemExit("GH_TOKEN is missing. server-release sets it from the organisation secret "
                         "TANK_REVENDOR_TOKEN.")
    failed = False
    for repo in repos:
        status = post(repo, body, token)
        print(f"{repo} {status}", flush=True)
        failed = failed or status != 204
    return 1 if failed else 0


def verify_products(sha: str, root: Path, lock: dict[str, dict], registry: deploy_images.Registry, *,
                    tank: bool = False, active: set[str] | None = None) -> dict[str, str]:
    """Check every published lock entry, including products only used as mirrors. With tank=True
    (a plan) also stop when an active product image was built against an older Tank than sha."""
    if not lock:
        raise deploy_images.MissingImage(f"{LOCK} contains no products")
    errors = []
    refs = {}
    digest = cache(registry.digest)
    for name, entry in sorted(lock.items()):
        try:
            refs[name] = product_ref(name, entry, digest)
            print(f"{name}: {refs[name]}", flush=True)
            check_mirrors(sha, {name: entry}, digest, tree=lambda commit, path: git_tree(commit, path, root),
                          labels=registry.image_labels)
        except (deploy_images.MissingImage, deploy_images.RegistryError) as exc:
            errors.append(str(exc))
    if errors:
        raise deploy_images.MissingImage("\n".join(errors))
    if tank:
        require_tank_current(sha, root, lock, digest, registry.image_labels, active=active)
    return refs


def read_product_images(sha: str, root: Path, lock: dict[str, dict], *,
                        tank: bool = False, active: set[str] | None = None) -> dict[str, str]:
    """Use the organisation pull identity only while inspecting reviewed product references."""
    # Other Docker, git and Buildx subprocesses in this CLI must not inherit the PAT.
    token = os.environ.pop("GHCR_PULL_TOKEN", "")
    if not token:
        raise SystemExit("GHCR_PULL_TOKEN is missing. Set the organisation Actions secret for product pulls.")
    user = os.environ.get("GHCR_PULL_USER")
    if not user:
        # A single organisation secret suffices. This read returns the login of the PAT owner.
        identity = subprocess.run(["gh", "api", "--hostname", "github.com", "user", "--jq", ".login"],
                                  env={**os.environ, "GH_TOKEN": token}, capture_output=True, text=True)
        user = identity.stdout.strip()
        if identity.returncode or not user:
            raise SystemExit("Cannot identify the owner of GHCR_PULL_TOKEN. Check the organisation secret.")
    with tempfile.TemporaryDirectory(prefix="ghcr-product-pull-") as config:
        # An explicit auth entry prevents Docker from auto-selecting a shared credential helper.
        (Path(config) / "config.json").write_text('{"auths":{"ghcr.io":{}}}')
        login = subprocess.run(["docker", "--config", config, "login", "ghcr.io", "--username", user,
                                "--password-stdin"], input=token, capture_output=True, text=True)
        if login.returncode:
            raise SystemExit("GHCR login failed for GHCR_PULL_TOKEN. Check the pull identity and read:packages scope.")
        return verify_products(sha, root, lock, deploy_images.Registry(config), tank=tank, active=active)


def cloudflared_version(root: Path = ROOT) -> str:
    """The cloudflared release: pinned in git (ops/servers/cloudflared-version); the
    CLOUDFLARED_VERSION repository variable, when set, overrides it for one release."""
    override = os.environ.get("CLOUDFLARED_VERSION", "").strip()
    if override:
        return override
    pinned = root / "ops" / "servers" / "cloudflared-version"
    return pinned.read_text().strip() if pinned.exists() else ""


# ---------------------------------------------------------------- bundle

def missing_settings(role: str, values: dict[str, str], root: Path = ROOT) -> list[str]:
    """The required settings a service on this server uses that have no value (names only)."""
    _, required, used = setting_names(root, compose_of(role))
    return sorted(name for name in (required & used) - RELEASE_PROVIDED
                  if not name.startswith("IMAGE_") and not values.get(name, ""))


def readiness(values: dict[str, str], roles: Iterable[str], root: Path = ROOT) -> list[str]:
    """Everything a release would stop on before Cloudflare is asked for a tunnel token, by
    name only: missing settings per server, a server without an age public key, no signing key.
    Never prints or returns a value."""
    problems = []
    for role in roles:
        missing = missing_settings(role, values, root)
        if missing:
            problems.append(f"server {role}: required settings not set: " + ", ".join(missing))
        if not re.fullmatch(r"age1[0-9a-z]{58}", values.get(f"SERVER_{role.upper()}_AGE_RECIPIENT", "")):
            problems.append(f"server {role}: SERVER_{role.upper()}_AGE_RECIPIENT is not an age public key")
    if "PRIVATE KEY" not in values.get("RELEASE_SIGNING_KEY", ""):
        problems.append("RELEASE_SIGNING_KEY is not an ssh private key")
    return problems


def settings_text(role: str, values: dict[str, str], tunnel_token: str, root: Path = ROOT, *,
                  release_id: str = "") -> str:
    """This server's settings file body (names from the compose files; values never printed)."""
    every, required, used = setting_names(root, compose_of(role))
    lines, missing = [], []
    for name in sorted(every - RELEASE_PROVIDED):
        if name.startswith("IMAGE_"):
            continue
        value = values.get(name, "") if name in used else ""
        if not value and name in required:
            if name in used:
                missing.append(name)
                continue
            value = NOT_ON_SERVERS
        if "\n" in value:
            raise ValueError(f"setting {name} has a line break; settings are one line each")
        if value:
            lines.append(f"{name}={value}")
    if missing:
        raise SystemExit("These settings are required and not set in the production environment: "
                         + ", ".join(missing))
    if not tunnel_token:
        raise SystemExit(f"no tunnel token for server {role}")
    lines.append(f"CLOUDFLARE_TUNNEL_TOKEN={tunnel_token}")
    if release_id:
        if not RELEASE_ID.fullmatch(release_id):
            raise SystemExit("the release id must be 16 hex characters")
        lines.append(f"RELEASE_ID={release_id}")
    return "\n".join(lines) + "\n"


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def za_on(values: dict[str, str]) -> bool:
    """ZA runs on the servers unless ZA_ON_SERVERS is "false"; any other value is refused."""
    value = values.get(ZA_SWITCH, "").strip() or "true"
    if value not in ("true", "false"):
        raise SystemExit(f"{ZA_SWITCH} must be true or false")
    if value == "false":
        return False
    missing = [name for name in ZA_REQUIRED if not values.get(name, "").strip()]
    if missing:
        raise SystemExit(f"{ZA_SWITCH} is on but these settings are empty: {', '.join(missing)}"
                         f" (set them, or set {ZA_SWITCH}=false)")
    return True


def load_layout(root: Path = ROOT) -> dict:
    """ops/servers/layout.json: {"layout": "full" | "zinzan", "servers": ["a"] or ["a", "b"]}."""
    path = root / LAYOUT_FILE
    data = json.loads(path.read_text()) if path.exists() else {"layout": "full", "servers": list(ROLES)}
    name, servers = data.get("layout"), tuple(data.get("servers") or ())
    if name not in LAYOUTS or servers not in LAYOUTS[name]:
        raise SystemExit(f"layout.json: layout must be one of {sorted(LAYOUTS)} with servers "
                         f"{' or '.join(str(list(s)) for s in LAYOUTS.get(name, ((),)))}")
    return {"layout": name, "servers": servers}


def layout_roles(plan_images: Iterable[str] = (), root: Path = ROOT) -> tuple[str, ...]:
    """The servers a release goes to: the layout's, plus the GPU server when its image is planned."""
    servers = load_layout(root)["servers"]
    return (*servers, "gpu") if "IMAGE_VLLM" in plan_images else servers


def check_layout(values: dict[str, str], root: Path = ROOT) -> None:
    """A slim layout has no brains: refuse a switch that would send work to one."""
    if load_layout(root)["layout"] == "full":
        return
    on = [name for name in BRAIN_SWITCHES if values.get(name, "").strip() == "true"]
    if on:
        raise SystemExit(f"the {load_layout(root)['layout']} layout runs no brains, but these are on: "
                         f"{', '.join(on)} (turn them off, or set the layout to full)")


def profiles_for(values: dict[str, str], roles: Iterable[str], root: Path = ROOT) -> dict[str, list[str]]:
    """Compose profiles per server: the Tervor GPU services run only when serving is on, the other
    products run only in the full layout, and the ZA stack runs on servers a and b while
    ZA_ON_SERVERS is on (never in a slim layout)."""
    on = values.get("TERVOR_GPU_SERVING_ENABLED") == "true"
    full = load_layout(root)["layout"] == "full"
    za = full and za_on(values)
    # The forge runs on server a only, when layout.json says "forge": true (founder, 15 Dec 2026).
    forge = forge_on(root)
    return {role: ([GPU_PROFILE] if on else [])
            + ([FULL_PROFILE] if full and role in ROLES else [])
            + ([ZA_PROFILE] if za and role in ROLES else [])
            + ([FORGE_PROFILE] if forge and role == "a" else [])
            for role in roles}


def forge_on(root: Path = ROOT) -> bool:
    path = root / LAYOUT_FILE
    return bool(path.exists() and json.loads(path.read_text()).get("forge") is True)


def write_bundle(out: Path, sha: str, images: dict[str, str], settings: dict[str, str], *,
                 recipients: dict[str, str], run: Callable = subprocess.run, root: Path = ROOT,
                 profiles: dict[str, list[str]] | None = None, extra: dict | None = None) -> dict:
    """Copy the files, encrypt each server's settings to it, write release.json (unsigned)."""
    shutil.rmtree(out, ignore_errors=True)
    (out / "files").mkdir(parents=True)
    listed = {}
    for rel in bundle_files(root):
        target = out / "files" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, target)
        listed[f"files/{rel}"] = file_sha(target)
    for role in (r for r in ALL_ROLES if r in settings):
        recipient = recipients.get(role, "")
        if not re.fullmatch(r"age1[0-9a-z]{58}", recipient):
            raise SystemExit(f"SERVER_{role.upper()}_AGE_RECIPIENT is not an age public key")
        target = out / f"settings.{role}.age"
        result = run(["age", "--encrypt", "--recipient", recipient, "--output", str(target)],
                     input=settings[role].encode(), capture_output=True)
        if result.returncode != 0:
            raise SystemExit(f"could not encrypt the settings for server {role}")
        listed[target.name] = file_sha(target)
    manifest = {"schema": 1, "sha": sha, "images": dict(sorted(images.items())), "files": listed,
                "profiles": profiles or {role: [] for role in ROLES},
                "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **(extra or {})}
    (out / "release.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def sign(out: Path, key_text: str, *, run: Callable = subprocess.run) -> None:
    if "PRIVATE KEY" not in key_text:
        raise SystemExit("RELEASE_SIGNING_KEY is not an ssh private key")
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "release-key"
        fd = os.open(key, os.O_WRONLY | os.O_CREAT, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(key_text.strip() + "\n")
        result = run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", "tervory-release",
                      str(out / "release.json")], capture_output=True)
        if result.returncode != 0:
            raise SystemExit("could not sign the release")


# ---------------------------------------------------------------- promote and rollback

@dataclass
class Health:
    ok: bool
    sha: str
    release: str = ""   # the release id Tank reports ('' from a Tank that predates it)


def health_url(role: str, domain: str) -> str:
    return f"https://health-{role}.{domain}/health"


def fetch_health(url: str) -> Health:
    try:
        headers = {"Accept": "application/json", "User-Agent": "tervory-release/1.0"}
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers),
                                    timeout=10) as response:
            data = json.loads(response.read(4096))
        return Health(bool(data.get("ok")), str(data.get("sha", "")), str(data.get("release") or ""))
    except (OSError, ValueError):
        return Health(False, "")


def wait_for(role: str, sha: str, *, probe: Callable[[], Health], timeout_s: int, sleep: Callable = time.sleep,
             clock: Callable[[], float] = time.monotonic, settle_checks: int = 3, release: str = "") -> bool:
    """True once the server reports this commit (and, when given, this exact release) healthy
    settle_checks times in a row. Two releases of one commit differ only by their id."""
    deadline, streak = clock() + timeout_s, 0
    while clock() < deadline:
        health = probe()
        same = health.ok and (health.release == release if release else health.sha == sha)
        streak = streak + 1 if same else 0
        if streak >= settle_checks:
            return True
        sleep(20)
    return False


def promote(role: str, digest: str, sha: str, registry, *, probe: Callable[[], Health], timeout_s: int,
            drain: Callable[[bool], None] = lambda enabled: None, sleep: Callable = time.sleep,
            clock: Callable[[], float] = time.monotonic, release: str = "") -> bool:
    """drain(False) takes this server out of the load balancers first (the other one serves
    everything while it restarts); drain(True) puts it back, whatever happened."""
    live, previous = f"{RELEASE_REPO}:server-{role}", f"{RELEASE_REPO}:server-{role}-previous"
    old = registry.digest(live)
    moves = []
    if old and old != digest:
        moves.append((f"{RELEASE_REPO}@{old}", previous))
    moves.append((f"{RELEASE_REPO}@{digest}", live))
    drain(False)
    try:
        deploy_images.retag(registry, moves)
        if wait_for(role, sha, probe=probe, timeout_s=timeout_s, sleep=sleep, clock=clock, release=release):
            return True
        # The server rolled itself back (or never answered). Put the tag back so the server and
        # the registry agree; the failed release is recorded on the server and not retried.
        if old and old != digest:
            deploy_images.retag(registry, [(f"{RELEASE_REPO}@{old}", live)])
        return False
    finally:
        drain(True)


def rollback(role: str, registry, *, sha_of: Callable[[str], str | dict], probe: Callable[[], Health], timeout_s: int,
             drain: Callable[[bool], None] = lambda enabled: None, sleep: Callable = time.sleep,
             clock: Callable[[], float] = time.monotonic) -> bool:
    """sha_of returns the previous release's manifest (or just its commit)."""
    live, previous = f"{RELEASE_REPO}:server-{role}", f"{RELEASE_REPO}:server-{role}-previous"
    current, target = registry.digest(live), registry.digest(previous)
    if not target:
        raise deploy_images.MissingImage(f"server {role} has no previous release to go back to")
    found = sha_of(f"{RELEASE_REPO}@{target}")
    manifest = found if isinstance(found, dict) else {"sha": found}
    expected, release = str(manifest["sha"]), str(manifest.get("release_id") or "")
    moves = [(f"{RELEASE_REPO}@{target}", live)]
    if current and current != target:
        moves.insert(0, (f"{RELEASE_REPO}@{current}", previous))
    drain(False)
    try:
        deploy_images.retag(registry, moves)
        return wait_for(role, expected, probe=probe, timeout_s=timeout_s, sleep=sleep, clock=clock, release=release)
    finally:
        drain(True)


def release_sha_of(ref: str) -> str:
    """The commit inside a release image."""
    return release_manifest_of(ref)["sha"]


def release_manifest_of(ref: str) -> dict:
    """The release.json inside a release image (the runner is logged in). It holds no secret:
    settings are encrypted in their own files."""
    subprocess.run(["docker", "pull", "--quiet", ref], check=True, capture_output=True)
    container = subprocess.run(["docker", "create", ref, "/none"], check=True, capture_output=True,
                               text=True).stdout.strip()
    try:
        out = subprocess.run(["docker", "cp", f"{container}:/release/release.json", "-"], check=True,
                             capture_output=True).stdout
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
    import io
    import tarfile
    with tarfile.open(fileobj=io.BytesIO(out)) as tar:
        member = tar.extractfile("release.json")
        return json.loads(member.read())


def live_releases(registry, manifest_of: Callable[[str], dict] = release_manifest_of) -> list[Live]:
    """The switches each server's live release carries (all off before the first release)."""
    out = []
    for role in ROLES:
        digest = registry.digest(f"{RELEASE_REPO}:server-{role}")
        if not digest:
            out.append(Live(role, {n: False for n in ENGINE_ORDER}, "file"))
            continue
        manifest = manifest_of(f"{RELEASE_REPO}@{digest}")
        recorded = manifest.get("engine_switches")
        switches = {n: bool(recorded.get(n)) for n in ENGINE_ORDER} if isinstance(recorded, dict) else None
        out.append(Live(role, switches, str(manifest.get("engine_switches_source") or "file")))
    return out


# ---------------------------------------------------------------- CLI

def _output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(f"{name}={value}\n")
    print(f"{name}={value}")


def parse_settings(text: str) -> dict[str, str]:
    """SERVER_SETTINGS: one NAME=value per line; blank lines and # comments are skipped."""
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name.strip()):
            raise SystemExit(f"SERVER_SETTINGS line {number} is not NAME=value")
        values[name.strip()] = value.strip()
    return values


def _environment_values(switches: dict[str, bool] | None = None) -> dict[str, str]:
    """Variables (JSON), then the SERVER_SETTINGS secret, then the named secrets of the step,
    then the engine switches (which may be in none of the others: refused by name)."""
    variables = {k: str(v) for k, v in json.loads(os.environ.get("VARS_JSON") or "{}").items()
                 if isinstance(v, (str, int))}
    extra = parse_settings(os.environ.get("SERVER_SETTINGS_EXTRA", ""))
    settings = parse_settings(os.environ.get("SERVER_SETTINGS", ""))
    values = {
        **variables,
        **{k: v for k, v in extra.items() if v},
        **{k: v for k, v in settings.items() if v},
    }
    for name in ("RELEASE_SIGNING_KEY", "CLOUDFLARE_API_TOKEN", "TANK_READ_TOKEN", "BACKUP_AGE_KEY"):
        if os.environ.get(name):
            values[name] = os.environ[name]
    # Provider keys kept as their own production secrets win over the line in SERVER_SETTINGS,
    # so one key can be replaced without rewriting the whole SERVER_SETTINGS value.
    for name in PROVIDER_KEY_SECRETS:
        if os.environ.get(name):
            values[name] = os.environ[name]
    # Use explicitly wired R2 (and Zin.Zan Mux signing) secrets only when no existing setting supplies the value.
    for name in (
        "R2_ACCOUNT_ID",
        "R2_ACCESS_KEY_ID_UPLOADS",
        "R2_SECRET_ACCESS_KEY_UPLOADS",
        "R2_ACCESS_KEY_ID_ZENAS",
        "R2_SECRET_ACCESS_KEY_ZENAS",
        "ZINZAN_MUX_SIGNING_PRIVATE_KEY",
    ):
        if not values.get(name) and os.environ.get(name):
            values[name] = os.environ[name]
    # The database backups' passphrase comes from BACKUP_AGE_KEY (ops/servers/db/passphrase.py).
    if values.get("BACKUP_AGE_KEY") and not values.get("DB_BACKUP_PASSPHRASE"):
        try:
            values["DB_BACKUP_PASSPHRASE"] = db_passphrase.db_backup_passphrase(values["BACKUP_AGE_KEY"])
        except ValueError:
            pass
    # The sign-in's ops key (public half) comes from its master key (ops/servers/signin_system_key.py).
    if values.get("TRIGGER_SIGNIN_MASTERKEY") and not values.get("TRIGGER_SIGNIN_SYSTEM_KEY_DATA"):
        try:
            values["TRIGGER_SIGNIN_SYSTEM_KEY_DATA"] = signin_system_key.key_data(values["TRIGGER_SIGNIN_MASTERKEY"])
        except ValueError:
            pass
    # The slim layout runs no ZA Tank, so Tank's sign-in reads no regional tenant directory there.
    if load_layout()["layout"] != "full" and not values.get("TRIGGER_SIGNIN_REMOTE_DIRECTORY"):
        values["TRIGGER_SIGNIN_REMOTE_DIRECTORY"] = "off"
    # Tank's sign-in user and the shared keys nobody ever set on Server A (14 Dec 2026): derived
    # from the same master key, so the release fills them without a new secret. A value set in
    # SERVER_SETTINGS still wins.
    if values.get("TRIGGER_SIGNIN_MASTERKEY"):
        master = values["TRIGGER_SIGNIN_MASTERKEY"]
        try:
            derived = {
                "TRIGGER_SIGNIN_TANK_KEY_DATA": lambda: signin_system_key.key_data(master, signin_system_key.TANK_LABEL),
                "CLIENT_SIGNON_PROVISION_KEY": lambda: signin_system_key.private_pem_data(master),
            }
            for name in DERIVED_SHARED_KEYS:
                derived[name] = lambda name=name: signin_system_key.secret(master, name)
            # Forgejo's runner secret is exactly 40 hex characters.
            derived["FORGE_RUNNER_SECRET"] = lambda: signin_system_key.secret(master, "FORGE_RUNNER_SECRET")[:40]
            for name, make in derived.items():
                if not values.get(name):
                    values[name] = make()
        except ValueError:
            pass
    if switches is not None:
        refuse_duplicates({"the SERVER_SETTINGS secret": settings,
                           "the SERVER_SETTINGS_EXTRA secret": extra,
                           "the repository variables": variables})
        values.update(switch_settings(switches))
    return values


def new_release_id() -> str:
    return secrets.token_hex(8)


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Server releases (CI only)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--sha", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--root", default=str(ROOT), help="a checkout of the release commit (default: this one)")
    p = sub.add_parser("rebuild-stale", help="ask each product built against an older Tank to rebuild")
    p.add_argument("--sha", required=True)
    p.add_argument("--dry-run", action="store_true", help="print what would be sent and send nothing")
    p.add_argument("--root", default=str(ROOT), help="a checkout of the release commit (default: this one)")
    sub.add_parser("engine-matrix", help="GitHub Actions matrix for the server engine builds")
    sub.add_parser("verify-products", help="verify the entire product lock at HEAD")
    sub.add_parser("product-access", help="verify registry access to every published lock entry")
    p = sub.add_parser("names")
    p.add_argument("--out", required=True)
    p = sub.add_parser("build-edge")
    p.add_argument("--sha", required=True)
    p = sub.add_parser("bundle")
    p.add_argument("--plan", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--switches", default=str(ROOT / SWITCHES), help="the engine switch file (default: the committed one)")
    p.add_argument("--rollout", action="store_true", help="engine-rollout's release (its step is checked there)")
    p.add_argument("--root", default=str(ROOT), help="a checkout of the release commit (default: this one)")
    p = sub.add_parser("check")
    p.add_argument("--plan", required=True)
    p.add_argument("--switches", default=str(ROOT / SWITCHES), help="the engine switch file (default: the committed one)")
    p = sub.add_parser("switches")
    p.add_argument("--check", default=str(ROOT / SWITCHES))
    p = sub.add_parser("publish")
    p.add_argument("--dir", required=True)
    p.add_argument("--tag", required=True)
    p = sub.add_parser("promote")
    p.add_argument("--role", choices=ALL_ROLES, required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--release-id", default="")
    p = sub.add_parser("rollback")
    p.add_argument("--role", choices=ALL_ROLES, required=True)
    p = sub.add_parser("servers", help="the asked servers that the layout has, in order")
    p.add_argument("--want", required=True)
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "servers":
        have = (*load_layout()["servers"], "gpu")
        print(" ".join(role for role in args.want.split() if role in have))
        return 0
    registry = deploy_images.Registry()
    domain = os.environ.get("SERVER_DOMAIN") or "tervory.com"
    timeout_s = int(os.environ.get("SERVER_WAIT_S") or 1500)

    digest = cache(registry.digest)
    if args.command == "engine-matrix":
        _output("images", json.dumps(engine_matrix()))
        return 0
    if args.command in ("verify-products", "product-access"):
        lock = load_lock()
        if args.command == "product-access":
            unpublished = sorted(name for name, entry in lock.items() if not entry.get("commit"))
            if unpublished:
                print("Awaiting publication (release blocked): " + ", ".join(unpublished), flush=True)
            lock = {name: entry for name, entry in lock.items() if entry.get("commit")}
        refs = read_product_images("HEAD", ROOT, lock)
        print(f"Verified {len(refs)} published product images.")
        return 0
    if args.command == "rebuild-stale":
        root = Path(args.root).resolve()
        # The token is taken out of the environment before anything else runs, and is never printed.
        token = os.environ.pop("GH_TOKEN", "")
        return rebuild_stale(args.sha, load_lock(root), token=token, dry_run=args.dry_run,
                             diff=lambda commit, release, paths: git_diff(commit, release, paths, root))
    if args.command == "plan":
        root = Path(args.root).resolve()
        lock = load_lock(root)
        product_refs = read_product_images(args.sha, root, lock, tank=True, active=active_layout_products(root))
        wanted = needs(root)
        if os.environ.get("TERVOR_GPU_SERVER") == "true":
            have = {n.var for n in wanted}
            wanted += [n for n in needs(root, compose=GPU) if n.var not in have]
        images = resolve(args.sha, wanted, digest, ancestors(args.sha, root),
                         cloudflared_version=cloudflared_version(root),
                         vllm_version=os.environ.get("VLLM_VERSION", ""), product_refs=product_refs,
                         alloy_version=(root / "ops/servers/monitoring/alloy-version").read_text().strip()
                         if any(n.kind == "alloy" for n in wanted) else "")
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"sha": args.sha, "images": images}, indent=2))
        for var, ref in sorted(images.items()):
            print(f"{var:40} {ref.split('@')[0].rsplit('/', 1)[1]}")
        return 0
    if args.command == "names":
        # Every setting name with a placeholder value, to render the compose file in CI (no values).
        names = setting_names()[0] | setting_names(compose=GPU)[0]
        Path(args.out).write_text("".join(f"{name}=placeholder\n" for name in sorted(names)))
        return 0
    if args.command == "build-edge":
        # The edge helpers and our own Postgres image (ops/servers/db), each once per commit.
        for repo, folder in ((EDGE_REPO, "ops/servers/edge"), (DB_REPO, "ops/servers/db")):
            name = repo.rsplit("/", 1)[1]
            if registry.digest(f"{repo}:{args.sha}"):
                print(f"{name} image already exists for this commit")
                continue
            subprocess.run(["docker", "buildx", "build", "--push", "--provenance=false", "--platform", "linux/amd64",
                            "--tag", f"{repo}:{args.sha}", "--label", f"org.opencontainers.image.revision={args.sha}",
                            "--label", f"org.opencontainers.image.source=https://github.com/{deploy_images.SERVER_REPO_SLUG}",
                            str(ROOT / folder)], check=True)
        return 0
    if args.command == "switches":
        state = load_switches(Path(args.check))
        print(f"engine switches: {sum(state.values())} of {len(ENGINE_ORDER)} on, through {reached(state) or 'none'}")
        return 0
    if args.command == "check":
        # Server day, before the logins: what a deploy would stop on, by name, with no writes.
        plan = json.loads(Path(args.plan).read_text())
        values = _environment_values(load_switches(Path(args.switches)))
        roles = layout_roles(plan["images"])
        _, required, used = setting_names()
        signin = sorted(name for name in required & used if name.startswith("TRIGGER_SIGNIN_"))
        print("trigger-signin-api and trigger-signin-login on servers a and b: " + ", ".join(signin))
        check_layout(values)
        print(f"layout: {load_layout()['layout']} on servers {' '.join(load_layout()['servers'])}")
        problems = readiness(values, roles)
        for problem in problems:
            print(f"::error::{problem}")
        print(f"{len(plan['images'])} images resolved for {plan['sha'][:12]}; "
              + (f"{len(problems)} problem(s) above" if problems else f"servers {' '.join(roles)} are ready to deploy"))
        return 1 if problems else 0
    if args.command == "bundle":
        plan = json.loads(Path(args.plan).read_text())
        root = Path(args.root).resolve()
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
        if head.returncode != 0 or head.stdout.strip() != plan["sha"]:
            raise SystemExit("--root must be a checkout of the plan's commit")
        switches = load_switches(Path(args.switches))
        check_change(live_releases(registry), switches, rollout=args.rollout)
        values = _environment_values(switches)
        release_id = new_release_id()
        cloudflare_setup = _load("cloudflare_setup", Path(__file__).with_name("cloudflare_setup.py"))
        cf = cloudflare_setup.Cloudflare(os.environ.get("CLOUDFLARE_API_TOKEN") or values.get("CLOUDFLARE_API_TOKEN", ""))
        account = os.environ.get("CLOUDFLARE_ACCOUNT_ID") or values.get("CLOUDFLARE_ACCOUNT_ID", "")
        settings = {}
        # The GPU server is in this release only when its image was planned (TERVOR_GPU_SERVER).
        check_layout(values, root)
        roles = layout_roles(plan["images"], root)
        for role in roles:
            token = cloudflare_setup.tunnel_token(cf, account, role)
            print(f"::add-mask::{token}")
            settings[role] = settings_text(role, values, token, root, release_id=release_id)
        recipients = {role: values.get(f"SERVER_{role.upper()}_AGE_RECIPIENT", "") for role in roles}
        write_bundle(Path(args.out), plan["sha"], plan["images"], settings, recipients=recipients, root=root,
                     profiles=profiles_for(values, roles, root),
                     extra={"release_id": release_id, "engine_switches": switches,
                            "engine_switches_source": "rollout" if args.rollout else "file"})
        sign(Path(args.out), values.get("RELEASE_SIGNING_KEY", ""))
        _output("release_id", release_id)
        print(f"release bundle for {plan['sha'][:12]}: {len(plan['images'])} images, signed, "
              f"engine switches through {reached(switches) or 'none'}")
        return 0
    if args.command == "publish":
        source = Path(args.dir)
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(source, Path(tmp) / "release")
            (Path(tmp) / "Dockerfile").write_text("FROM scratch\nCOPY release /release\n")
            ref = f"{RELEASE_REPO}:{args.tag}"
            subprocess.run(["docker", "buildx", "build", "--push", "--provenance=false", "--platform", "linux/amd64",
                            "--tag", ref, tmp], check=True)
        digest = registry.digest(ref)
        if not digest:
            raise SystemExit("the release image was pushed but has no digest")
        _output("digest", digest)
        return 0
    if args.command in ("promote", "rollback"):
        values = _environment_values()
        cloudflare_setup = _load("cloudflare_setup", Path(__file__).with_name("cloudflare_setup.py"))
        cf = cloudflare_setup.Cloudflare(os.environ.get("CLOUDFLARE_API_TOKEN") or values.get("CLOUDFLARE_API_TOKEN", ""))
        account = os.environ.get("CLOUDFLARE_ACCOUNT_ID") or values.get("CLOUDFLARE_ACCOUNT_ID", "")
        other = "b" if args.role == "a" else "a"

        def drain(enabled: bool) -> None:
            if args.role == "gpu":
                return  # in no load balancer: LiteLLM's next rung serves while it restarts
            # Never take a server out while the other one is not healthy: that would leave nobody.
            if not enabled and not fetch_health(health_url(other, domain)).ok:
                print(f"server {other} is not healthy: server {args.role} stays in the load balancers while it updates")
                return
            if not cloudflare_setup.set_pool_enabled(cf, account, args.role, enabled, missing_ok=True):
                print(f"server {args.role}: in no load balancer yet (tunnels only), nothing to drain")
                return
            print(f"server {args.role}: {'back in' if enabled else 'out of'} the load balancers")
    if args.command == "promote":
        if args.release_id and not RELEASE_ID.fullmatch(args.release_id):
            raise SystemExit("--release-id must be 16 hex characters")
        ok = promote(args.role, args.digest, args.sha, registry, drain=drain, release=args.release_id,
                     probe=lambda: fetch_health(health_url(args.role, domain)), timeout_s=timeout_s)
        print(f"server {args.role}: {'healthy on ' + args.sha[:12] if ok else 'did not take the release; tag put back'}")
        return 0 if ok else 1
    if args.command == "rollback":
        ok = rollback(args.role, registry, sha_of=release_manifest_of, drain=drain,
                      probe=lambda: fetch_health(health_url(args.role, domain)), timeout_s=timeout_s)
        print(f"server {args.role}: {'back on the previous release' if ok else 'did not report the previous release'}")
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (deploy_images.MissingImage, deploy_images.RegistryError) as exc:
        sys.exit(str(exc))
