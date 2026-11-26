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
    assert names[0] == "agent-roles", "one-shot jobs run first"
    order = names[1:]
    assert order.index("postgres") < order.index("tank") and order.index("litellm") < order.index("tank")
    assert order.index("tank") < order.index("workspace")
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
