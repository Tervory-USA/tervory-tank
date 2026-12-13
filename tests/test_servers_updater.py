"""Dry run of the server updater (ops/servers/updater.py) against a fake Docker.

Signatures are real (ssh-keygen with a throwaway key made in the test's temp folder); Docker,
Compose and age are fakes that record every call, so the test sees exactly which services were
restarted, in which order, and what happened when one did not become healthy.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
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


updater = _load("servers_updater", ROOT / "ops/servers/updater.py")
REPO = "ghcr.io/tervory-ai/tervory-tank/servers-release"


def image(name: str, n: int) -> str:
    return f"ghcr.io/tervory-ai/tervory-tank/{name}:{str(n) * 40}@sha256:{str(n) * 64}"


BASE_SERVICES = {
    "postgres": {"image": image("servers-edge", 1)},
    "litellm": {"image": image("main-litellm", 1)},
    "tank": {"image": image("main-tank", 1), "depends_on": {"postgres": {}, "litellm": {}}},
    "workspace": {"image": image("main-workspace", 1), "depends_on": {"tank": {}}},
    "agent-roles": {"image": image("main-agent-roles", 1), "labels": {"tervory.oneshot": "true"},
                    "depends_on": {"postgres": {}}},
}


@pytest.fixture()
def signer(tmp_path):
    key = tmp_path / "keys" / "release"
    key.parent.mkdir()
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(key)], check=True)
    etc = tmp_path / "etc"
    etc.mkdir()
    public = key.with_suffix(".pub").read_text().strip()
    (etc / "release-signers").write_text(f'tervory-release namespaces="tervory-release" {public}\n')
    (etc / "age.key").write_text("fake identity\n")
    return key, etc


def make_release(tmp_path: Path, key: Path, n: int, services: dict, *, sign: bool = True,
                 images: dict | None = None) -> Path:
    """A release folder as release.py writes it: files, settings, release.json, signature."""
    folder = tmp_path / "built" / f"r{n}"
    shutil.rmtree(folder, ignore_errors=True)
    compose = folder / updater.COMPOSE_FILE
    compose.parent.mkdir(parents=True)
    compose.write_text(json.dumps({"services": services}))  # the fake Compose reads this
    for role in "ab":
        (folder / f"settings.{role}.age").write_text(f"SETTING_FOR_{role.upper()}=value\n")
    files = {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in folder.rglob("*") if p.is_file()}
    manifest = {"schema": 1, "sha": str(n) * 40, "files": files, "profiles": {"a": [], "b": []},
                "images": images if images is not None else {"IMAGE_MAIN_TANK": services["tank"]["image"]}}
    (folder / "release.json").write_text(json.dumps(manifest))
    if sign:
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", "tervory-release",
                        str(folder / "release.json")], check=True, capture_output=True)
    return folder


class FakeHost(updater.Runner):
    """Docker, Compose and age on one server, in memory. ssh-keygen runs for real."""

    def __init__(self) -> None:
        self.tag_points_to: Path | None = None
        self.digest = ""
        self.containers: dict[str, dict] = {}   # service -> definition it runs
        self.unhealthy: set[tuple[str, str]] = set()  # (release name, service) that never get healthy
        self.calls: list[list[str]] = []
        self.ups: list[tuple[str, str]] = []   # (release name, service)

    def publish(self, folder: Path, digest_char: str) -> None:
        self.tag_points_to, self.digest = folder, digest_char * 64

    def run(self, args, *, input_bytes=None, check=True, capture=True):
        self.calls.append(list(args))
        ok, out = True, b""
        if args[0] == "ssh-keygen":
            return super().run(args, input_bytes=input_bytes, check=check)
        if args[:2] == ["docker", "pull"]:
            ok = self.tag_points_to is not None
        elif args[:3] == ["docker", "image", "inspect"]:
            out = json.dumps([f"{REPO}@sha256:{self.digest}"]).encode()
        elif args[:2] == ["docker", "create"]:
            out = b"container-1\n"
        elif args[:2] == ["docker", "cp"]:
            target = Path(args[3])
            shutil.copytree(self.tag_points_to, target, dirs_exist_ok=True)
        elif args[0] == "age":
            out = Path(args[-1]).read_bytes()
        elif args[:2] == ["docker", "compose"]:
            env, file = Path(args[5]), Path(args[7])
            release_name = file.parents[3].name
            services = json.loads(file.read_text())["services"]
            rest = args[8:]
            if rest[:1] == ["config"]:
                # As in real Compose, only Tank's definition carries the release commit (SOURCE_COMMIT).
                sha = next(line.split("=", 1)[1] for line in env.read_text().splitlines() if line.startswith("RELEASE_SHA="))
                rendered = {name: {**svc, **({"environment": {"SOURCE_COMMIT": sha}} if name == "tank" else {})}
                            for name, svc in services.items()}
                out = json.dumps({"services": rendered}).encode()
            elif rest[:1] == ["up"] and rest[-1] not in ("--wait-timeout",) and not rest[-1].isdigit():
                name = rest[-1]
                self.ups.append((release_name, name))
                if (release_name, name) in self.unhealthy:
                    ok = False
                self.containers[name] = services[name]
            elif rest[:1] == ["run"]:
                self.ups.append((release_name, rest[-1]))
                ok = (release_name, rest[-1]) not in self.unhealthy
        elif args[:2] == ["docker", "ps"]:
            name = args[-1].split("=", 2)[2]
            out = b"abc\n" if name in self.containers else b""
        result = subprocess.CompletedProcess(args, 0 if ok else 1, out, b"" if ok else b"unhealthy")
        if check and not ok:
            raise updater.ReleaseError(f"{args[0]} failed")
        return result


@pytest.fixture()
def host(tmp_path, signer):
    _, etc = signer
    fake = FakeHost()
    paths = updater.Paths(etc=etc, state_dir=tmp_path / "state", run_dir=tmp_path / "run")
    return fake, updater.Updater(paths, fake, role="a", release_repo=REPO, wait_s=5), paths


def state(paths) -> dict:
    return json.loads(paths.state.read_text())


def test_first_release_starts_everything_in_dependency_order_one_at_a_time(tmp_path, signer, host):
    key, _ = signer
    fake, up, paths = host
    fake.publish(make_release(tmp_path, key, 1, BASE_SERVICES), "1")
    assert up.check() == 0
    names = [name for _, name in fake.ups]
    assert names.index("postgres") < names.index("agent-roles"), "one-shot jobs wait for their dependencies"
    assert names.index("agent-roles") < names.index("tank"), "one-shot jobs run before downstream services"
    assert names.index("postgres") < names.index("tank") and names.index("litellm") < names.index("tank")
    assert names.index("tank") < names.index("workspace")
    waits = [c for c in fake.calls if c[:2] == ["docker", "compose"] and "up" in c and "--no-deps" in c]
    assert all("--wait" in c for c in waits), "every service waits for healthy before the next"
    pulls = [i for i, c in enumerate(fake.calls) if c[:2] == ["docker", "compose"] and "pull" in c]
    first_up = next(i for i, c in enumerate(fake.calls) if c[:2] == ["docker", "compose"] and ("up" in c or "run" in c))
    assert pulls and pulls[0] < first_up, "every image is pulled before anything restarts"
    assert state(paths)["current"] == "1" * 64 and state(paths)["status"] == "applied"
    env = (paths.run_dir / ("1" * 64 + ".env")).read_text()
    assert "SETTING_FOR_A=value" in env and "SETTING_FOR_B" not in env, "each server gets only its own settings"
    assert "RELEASE_SHA=" + "1" * 40 in env


def test_same_release_again_changes_nothing(tmp_path, signer, host):
    key, _ = signer
    fake, up, _ = host
    fake.publish(make_release(tmp_path, key, 1, BASE_SERVICES), "1")
    up.check()
    fake.ups.clear()
    assert up.check() == 0
    assert fake.ups == []


def test_next_release_restarts_only_what_changed_and_keeps_the_previous(tmp_path, signer, host):
    key, _ = signer
    fake, up, paths = host
    fake.publish(make_release(tmp_path, key, 1, BASE_SERVICES), "1")
    up.check()
    fake.ups.clear()
    changed = json.loads(json.dumps(BASE_SERVICES))
    changed["workspace"]["image"] = image("main-workspace", 2)
    fake.publish(make_release(tmp_path, key, 2, changed), "2")
    assert up.check() == 0
    # Tank also restarts: its /health reports the release commit the deploy waits for.
    assert sorted(n for _, n in fake.ups) == ["tank", "workspace"]
    assert state(paths)["current"] == "2" * 64 and state(paths)["previous"] == "1" * 64


def test_unhealthy_service_rolls_back_what_moved_and_is_not_retried(tmp_path, signer, host):
    key, _ = signer
    fake, up, paths = host
    first = make_release(tmp_path, key, 1, BASE_SERVICES)
    fake.publish(first, "1")
    up.check()
    fake.ups.clear()
    broken = json.loads(json.dumps(BASE_SERVICES))
    broken["tank"]["image"] = image("main-tank", 3)
    fake.publish(make_release(tmp_path, key, 3, broken), "3")
    fake.unhealthy.add(("3" * 64, "tank"))
    assert up.check() == 1
    new_ups = [n for r, n in fake.ups if r == "3" * 64]
    restored = [n for r, n in fake.ups if r == "1" * 64]
    assert "tank" in new_ups and "workspace" not in new_ups, "stops at the first unhealthy service"
    assert restored and restored[0] == "tank", "what moved goes back to the previous release, newest first"
    assert set(restored) == set(new_ups)
    st = state(paths)
    assert st["current"] == "1" * 64 and st["status"] == "failed" and "3" * 64 in st["failed"]
    fake.ups.clear()
    assert up.check() == 0
    assert fake.ups == [], "a failed release is never applied again"


def test_unsigned_release_is_refused_before_anything_changes(tmp_path, signer, host):
    key, _ = signer
    fake, up, paths = host
    fake.publish(make_release(tmp_path, key, 1, BASE_SERVICES, sign=False), "1")
    assert up.check() == 1
    assert fake.ups == []
    assert state(paths)["status"] == "refused"


def test_tampered_file_is_refused(tmp_path, signer, host):
    key, _ = signer
    fake, up, paths = host
    folder = make_release(tmp_path, key, 1, BASE_SERVICES)
    (folder / "settings.a.age").write_text("SOMETHING_ELSE=1\n")
    fake.publish(folder, "1")
    assert up.check() == 1
    assert fake.ups == [] and "does not match" in state(paths)["detail"]


def test_signature_from_another_key_is_refused(tmp_path, signer, host):
    fake, up, paths = host
    other = tmp_path / "other"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other)], check=True)
    fake.publish(make_release(tmp_path, other, 1, BASE_SERVICES), "1")
    assert up.check() == 1
    assert fake.ups == []


def test_image_without_digest_is_refused(tmp_path, signer, host):
    key, _ = signer
    fake, up, paths = host
    fake.publish(make_release(tmp_path, key, 1, BASE_SERVICES,
                              images={"IMAGE_MAIN_TANK": "ghcr.io/tervory-ai/tervory-tank/main-tank:live"}), "1")
    assert up.check() == 1
    assert fake.ups == [] and "digest-pinned" in state(paths)["detail"]


def test_image_from_another_registry_is_refused(tmp_path, signer, host):
    key, _ = signer
    fake, up, _ = host
    fake.publish(make_release(tmp_path, key, 1, BASE_SERVICES,
                              images={"IMAGE_MAIN_TANK": "docker.io/someone/tank:" + "1" * 40 + "@sha256:" + "1" * 64}), "1")
    assert up.check() == 1
    assert fake.ups == []


def test_local_rollback_goes_to_the_previous_release_and_back(tmp_path, signer, host):
    key, _ = signer
    fake, up, paths = host
    fake.publish(make_release(tmp_path, key, 1, BASE_SERVICES), "1")
    up.check()
    changed = json.loads(json.dumps(BASE_SERVICES))
    changed["tank"]["image"] = image("main-tank", 2)
    fake.publish(make_release(tmp_path, key, 2, changed), "2")
    up.check()
    fake.ups.clear()
    assert up.rollback() == 0
    assert any(r == "1" * 64 and n == "tank" for r, n in fake.ups)
    assert state(paths)["current"] == "1" * 64 and state(paths)["previous"] == "2" * 64
    assert up.rollback() == 0
    assert state(paths)["current"] == "2" * 64


def test_role_and_repository_are_checked():
    with pytest.raises(updater.ReleaseError):
        updater.Updater(updater.Paths(), FakeHost(), role="c", release_repo=REPO)
    with pytest.raises(updater.ReleaseError):
        updater.Updater(updater.Paths(), FakeHost(), role="a", release_repo="ghcr.io/someone/else")


def test_dependency_order_is_stable_and_detects_loops():
    assert updater.Updater.order(BASE_SERVICES).index("postgres") < updater.Updater.order(BASE_SERVICES).index("tank")
    with pytest.raises(updater.ReleaseError):
        updater.Updater.order({"x": {"depends_on": {"y": {}}}, "y": {"depends_on": {"x": {}}}})


def test_rollbacks_are_recorded_for_monitoring(tmp_path, signer, host):
    key, _ = signer
    fake, up, paths = host
    fake.publish(make_release(tmp_path, key, 1, BASE_SERVICES), "1")
    up.check()
    assert state(paths)["rollbacks"] == 0 and state(paths)["rolled_back_at"] == 0
    broken = json.loads(json.dumps(BASE_SERVICES))
    broken["tank"]["image"] = image("main-tank", 3)
    fake.publish(make_release(tmp_path, key, 3, broken), "3")
    fake.unhealthy.add(("3" * 64, "tank"))
    up.check()
    first = state(paths)
    assert first["rollbacks"] == 1 and first["rolled_back_at"] > 0, "an automatic rollback is recorded"
    changed = json.loads(json.dumps(BASE_SERVICES))
    changed["tank"]["image"] = image("main-tank", 2)
    fake.publish(make_release(tmp_path, key, 2, changed), "2")
    up.check()
    assert up.rollback() == 0
    assert state(paths)["rollbacks"] == 2, "a rollback by hand is recorded too"


# ---------------------------------------------------------------- rooms door (tank/rooms_door.py)

TENANT = "0b1c2d3e-4f50-4612-8a7b-9c0d1e2f3a4b"
ROOM = "rig-room-" + TENANT
RIG = image("rig", 3).replace("tervory-tank/rig", "rig")
ENFORCE = "autumbra-enforce-" + TENANT
AUTUMBRA = image("autumbra-room", 3).replace("tervory-tank/autumbra-room", "autumbra-room")
RADIX = image("radix", 3).replace("tervory-tank/radix", "radix")


class RoomHost(FakeHost):
    """The fake server, plus Tank's room orders and the rooms' own Compose projects."""

    def __init__(self) -> None:
        super().__init__()
        self.orders: list[dict] = []
        self.reports: list[list[str]] = []
        self.room_calls: list[list[str]] = []
        self.room_fails = False

    def run(self, args, *, input_bytes=None, check=True, capture=True):
        if args[:2] == ["docker", "compose"] and "exec" in args:
            self.calls.append(list(args))
            tail = args[args.index("rooms_door.py") + 1:]
            out = json.dumps(self.orders).encode() if tail == ["next"] else b"{}"
            if tail[:1] == ["report"]:
                self.reports.append(tail[1:])
            self.orders = [] if tail == ["next"] else self.orders
            return subprocess.CompletedProcess(args, 0, out, b"")
        if args[:3] == ["docker", "network", "inspect"]:
            self.calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, b"172.30.0.0/16,\n", b"")
        if args[:2] == ["docker", "run"]:
            self.room_calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, b"", b"")
        if args[:4] == ["docker", "compose", "--project-name", ROOM] or args[3:4] == [ENFORCE]:
            self.room_calls.append(list(args))
            ok = not self.room_fails
            if check and not ok:
                raise updater.ReleaseError("docker compose failed")
            return subprocess.CompletedProcess(args, 0 if ok else 1, b"", b"")
        return super().run(args, input_bytes=input_bytes, check=check, capture=capture)


def room_release(tmp_path, key, n=1):
    folder = make_release(tmp_path, key, n, BASE_SERVICES, sign=False,
                          images={"IMAGE_MAIN_TANK": BASE_SERVICES["tank"]["image"], "IMAGE_PRODUCT_RIG": RIG,
                                  "IMAGE_PRODUCT_AUTUMBRA_ROOM": AUTUMBRA, "IMAGE_PRODUCT_RADIX": RADIX})
    manifest = json.loads((folder / "release.json").read_text())
    for product, body in (("rig", "services: {room: {}, database: {}}\n"), ("autumbra", "services: {enforce: {}}\n")):
        template = folder / updater.ROOMS[product]["file"]
        template.parent.mkdir(parents=True, exist_ok=True)
        template.write_text(body)
        manifest["files"][updater.ROOMS[product]["file"]] = hashlib.sha256(template.read_bytes()).hexdigest()
    (folder / "release.json").write_text(json.dumps(manifest))
    subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", "tervory-release",
                    str(folder / "release.json")], check=True, capture_output=True)
    return folder


@pytest.fixture()
def rooms(tmp_path, signer):
    key, etc = signer
    fake = RoomHost()
    paths = updater.Paths(etc=etc, state_dir=tmp_path / "state", run_dir=tmp_path / "run")
    fake.publish(room_release(tmp_path, key), "1")
    up = updater.Updater(paths, fake, role="a", release_repo=REPO, wait_s=5)
    assert up.check() == 0
    return fake, up, paths


def order(n, action, room=ROOM, tenant=TENANT, product="rig"):
    return {"id": n, "product": product, "tenant_id": tenant, "action": action, "room": room}


def test_a_room_order_starts_the_room_with_the_locked_image_and_its_own_password(rooms):
    fake, up, paths = rooms
    fake.orders = [order(7, "create")]
    assert up.check() == 0
    pull, start = fake.room_calls
    assert pull[-2:] == ["pull", "--quiet"]
    assert start[8:] == ["--file", start[9], "up", "--detach", "--no-build", "--wait", "--wait-timeout", "5"]
    override = Path(start[-7]).read_text()
    assert f"image: {RIG}" in override and "build: !reset null" in override
    assert "image: " + updater.ROOM_DATABASE_IMAGE in override
    env = Path(start[5]).read_text()
    assert "SETTING_FOR_A=value" in env and f"RIG_ROOM_TENANT={TENANT}" in env and f"RIG_ROOM_NAME={ROOM}" in env
    assert "RIG_TRUSTED_PROXY_CIDRS=172.30.0.0/16" in env
    secret = paths.state_dir / "rooms" / f"{ROOM}.env"
    stored = secret.read_text().strip()
    name, _, value = stored.partition("=")
    assert name == "RIG_ROOM_DB_PASSWORD" and len(value) == 64
    assert stored in env and oct(secret.stat().st_mode)[-3:] == "600"
    assert fake.reports == [["7", "done", ""]]
    # The same room later keeps the password its database volume was made with.
    fake.orders = [order(8, "destroy")]
    assert up.check() == 0
    assert fake.room_calls[-1][-2:] == ["down", "--remove-orphans"], "destroy keeps the room's volumes"
    assert secret.read_text().strip() == stored and fake.reports[-1] == ["8", "done", ""]


def test_a_room_that_does_not_start_is_reported_failed(rooms):
    fake, up, _ = rooms
    fake.room_fails = True
    fake.orders = [order(9, "create")]
    assert up.check() == 1
    assert fake.reports[0][:2] == ["9", "failed"]


def test_a_malformed_room_order_never_reaches_docker(rooms):
    fake, up, _ = rooms
    fake.orders = [order(1, "create", room="rig-room-../../etc"), order(2, "create", tenant="0" * 36),
                   order(3, "wipe")]
    assert up.check() == 1
    assert fake.room_calls == []
    assert [r[:2] for r in fake.reports] == [["1", "failed"], ["2", "failed"], ["3", "failed"]]


def test_only_the_room_server_asks_for_room_orders(tmp_path, signer):
    key, etc = signer
    fake = RoomHost()
    fake.publish(room_release(tmp_path, key), "1")
    paths = updater.Paths(etc=etc, state_dir=tmp_path / "state", run_dir=tmp_path / "run")
    fake.orders = [order(7, "create")]
    assert updater.Updater(paths, fake, role="b", release_repo=REPO, wait_s=5).check() == 0
    assert not any("exec" in c for c in fake.calls) and fake.room_calls == []


def test_an_enforce_order_starts_the_clients_room_on_its_own_queue_folder(rooms):
    # Autumbra Enforce (ops/servers/rooms/autumbra-enforce.yml): one room per client, no database
    # and no password; it mounts only that client's folder of Watch's queue volume.
    fake, up, paths = rooms
    fake.orders = [order(11, "create", room=ENFORCE, product="autumbra")]
    assert up.check() == 0
    folder, pull, start = fake.room_calls
    assert folder[:2] == ["docker", "run"] and folder[-1] == TENANT
    assert f"{updater.QUEUE_VOLUME}:/queues" in folder and AUTUMBRA in folder
    assert folder[folder.index("--network") + 1] == "none" and folder[folder.index("--user") + 1] == "1000:1000"
    assert "--cap-drop" in folder and "--read-only" in folder
    assert pull[-2:] == ["pull", "--quiet"] and pull[3] == ENFORCE
    assert start[6:8] == ["--file", start[7]] and start[7].endswith(updater.ROOMS["autumbra"]["file"])
    assert start[8:] == ["up", "--detach", "--no-build", "--wait", "--wait-timeout", "5"], "no override for Enforce"
    env = Path(start[5]).read_text()
    assert f"AUTUMBRA_ROOM_TENANT={TENANT}" in env and f"AUTUMBRA_ROOM_NAME={ENFORCE}" in env
    assert f"AUTUMBRA_ROOM_HEALTH_VOLUME={ENFORCE}-health" in env and f"AUTUMBRA_ROOM_NETWORK={ENFORCE}-private" in env
    assert "DB_PASSWORD" not in env and not (paths.state_dir / "rooms" / f"{ENFORCE}.env").exists()
    assert fake.reports == [["11", "done", ""]]
    fake.orders = [order(12, "destroy", room=ENFORCE, product="autumbra")]
    assert up.check() == 0
    assert fake.room_calls[-1][-2:] == ["down", "--remove-orphans"] and fake.reports[-1] == ["12", "done", ""]


def test_an_order_whose_room_name_and_product_disagree_is_refused(rooms):
    fake, up, _ = rooms
    fake.orders = [order(13, "create", room=ENFORCE, product="rig"), order(14, "create", room=ROOM, product="autumbra")]
    assert up.check() == 1
    assert fake.room_calls == [] and [r[:2] for r in fake.reports] == [["13", "failed"], ["14", "failed"]]


def test_the_enforce_template_keeps_the_room_sealed():
    import yaml
    template = yaml.safe_load((Path(__file__).resolve().parents[1] / "ops/servers/rooms/autumbra-enforce.yml").read_text())
    services = template["services"]
    assert set(services) == {"enforce", "egress-proxy", "health-observer", "health-egress-proxy"}
    for name, service in services.items():
        assert service["cap_drop"] == ["ALL"] and service["read_only"] is True, name
        assert "no-new-privileges:true" in service["security_opt"] and not service.get("ports"), name
        assert service["image"].startswith("${IMAGE_PRODUCT_"), name
    enforce = services["enforce"]
    assert enforce["networks"] == ["private"] and "TANK_KEY" not in str(enforce["environment"])
    (queue,) = [v for v in enforce["volumes"] if isinstance(v, dict)]
    assert queue["target"] == "/queue" and queue["volume"]["subpath"] == "${AUTUMBRA_ROOM_TENANT:?}"
    assert template["volumes"]["queues"] == {"external": True, "name": updater.QUEUE_VOLUME}
    assert template["networks"]["private"]["internal"] is True and template["networks"]["health"]["internal"] is True
    assert set(services["egress-proxy"]["networks"]) == {"private", "egress"}


def test_an_enforce_room_takes_its_clients_site_and_token_and_nothing_else(rooms):
    fake, up, _ = rooms
    given = {"AUTUMBRA_ROOM_SITE": "shop.example", "AUTUMBRA_ROOM_EDGE_TOKEN": "cf-Placeholder_token.123"}
    fake.orders = [{**order(15, "create", room=ENFORCE, product="autumbra"), "settings": given}]
    assert up.check() == 0
    env = Path(fake.room_calls[-1][5]).read_text()
    assert "AUTUMBRA_ROOM_SITE=shop.example\n" in env and "AUTUMBRA_ROOM_EDGE_TOKEN=cf-Placeholder_token.123\n" in env
    bad = [{**given, "TANK_KEY_GHOST": "x"}, {"AUTUMBRA_ROOM_EDGE_TOKEN": "a\nSETTING_FOR_A=evil"},
           {"AUTUMBRA_ROOM_EDGE_TOKEN": "${SETTING_FOR_A}"}]
    calls = len(fake.room_calls)
    fake.orders = [{**order(16 + i, "create", room=ENFORCE, product="autumbra"), "settings": s} for i, s in enumerate(bad)]
    assert up.check() == 1
    assert len(fake.room_calls) == calls and all(r[1] == "failed" for r in fake.reports[-3:])
    assert not any("evil" in r[2] or "SETTING_FOR_A}" in r[2] for r in fake.reports), "values are never echoed"
    fake.orders = [{**order(19, "create"), "settings": given}]
    assert up.check() == 1, "a Rig room takes no client settings"


@pytest.mark.parametrize("repository, allowed", [
    ("ghcr.io/tervory-ai/tervory-tank/main-tank", True),
    ("ghcr.io/tervory-usa/tervory-tank/main-tank", True),
    ("ghcr.io/tervory-ai/zinzan", True),
    ("ghcr.io/tervory-usa/zinzan", True),
    ("ghcr.io/someone/zinzan", False),
    ("ghcr.io/someone/tervory-tank/main-tank", False),
])
def test_signed_release_keeps_product_registry_boundary(tmp_path, signer, host, repository, allowed):
    key, _ = signer
    fake, up, paths = host
    services = json.loads(json.dumps(BASE_SERVICES))
    services["tank"]["image"] = repository + ":" + "1" * 40 + "@sha256:" + "1" * 64
    fake.publish(make_release(tmp_path, key, 1, services), "1")
    assert up.check() == (0 if allowed else 1)
    if allowed:
        assert state(paths)["status"] == "applied"
    else:
        assert fake.ups == []
        assert "digest-pinned" in state(paths)["detail"]
