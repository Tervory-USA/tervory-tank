"""Dry run of the release workflow's logic (ops/servers/release.py) with fakes.

Image resolution against a fake registry, the settings file (names only in every message),
a bundle built here and verified by the server's own updater code (real ssh-keygen signature,
a fake age), and promote/rollback with a fake registry, health probe and clock.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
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


release = _load("servers_release", ROOT / "ops/servers/release.py")
updater = _load("servers_updater", ROOT / "ops/servers/updater.py")
deploy_images = release.deploy_images
C = [c * 40 for c in "fedcba"]          # history, newest first
DIGEST = "sha256:" + "d" * 64
FULL_LAYOUT = {"layout": "full", "servers": ("a", "b")}
ZINZAN_LAYOUT = {"layout": "zinzan", "servers": ("a",)}


@pytest.fixture(autouse=True)
def full_layout(monkeypatch):
    """These tests are about the two-server layout; the zinzan layout has its own tests at the end."""
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: dict(FULL_LAYOUT))


def fake_digest(present: set[str]):
    # The forge's upstream images (Forgejo, BuildKit) are always there; their own test below
    # checks a missing one.
    upstream = (f"{release.FORGEJO_REPO}:", f"{release.BUILDKIT_REPO}:")
    return lambda ref: DIGEST if ref in present or ref.startswith(upstream) else ""


# Production runs Tiger's browser, Tisan, the Workspace and Zenas from their product repositories' images, pinned in
# ops/servers/products-lock.json; a line with no commit and digest yet stops the release (see
# test_a_product_with_no_built_line_stops_the_release_with_the_product_named). The app tests below
# are about images built from this repository's commits, so they run against a lock whose
# production product lines are built (an already built line is kept as it is).
PRODUCTS = sorted({n.source for n in release.needs() if n.kind == "product"})


def _built(entry: dict) -> dict:
    return entry if entry.get("commit") and entry.get("digest") else {**entry, "commit": "1" * 40, "digest": DIGEST}


BUILT_LOCK = {**release.load_lock(), **{p: _built(release.load_lock()[p]) for p in PRODUCTS}}


def with_built_products(digest):
    """The registry also holds each production product's image at the commit and digest BUILT_LOCK records."""
    locked = {f"{BUILT_LOCK[p]['image']}:{BUILT_LOCK[p]['commit']}": BUILT_LOCK[p]["digest"] for p in PRODUCTS}
    return lambda ref: locked.get(ref) or digest(ref)


def test_each_app_takes_the_newest_commit_that_has_all_its_images():
    other_app = release.Need("IMAGE_EXAMPLE", "example", "app", deploy_images.REGISTRY + "/example",
                             "agents/example/docker-compose.yml", "example")
    wanted = [*release.needs(), other_app]
    # One per image: several services can run the same image (the ZA stack runs the main images).
    main = list({n.repo: n for n in wanted if n.compose == "docker-compose.yml"}.values())
    rooms = [n for n in wanted if n.kind == "app" and n.compose != "docker-compose.yml"]
    present = {f"{n.repo}:{C[2]}" for n in main} | {f"{n.repo}:{C[0]}" for n in main[:-1]}  # C0 is incomplete
    present |= {f"{n.repo}:{C[4]}" for n in rooms}
    present |= {f"{release.EDGE_REPO}:{C[0]}", f"{release.DB_REPO}:{C[0]}", f"{release.CLOUDFLARED_REPO}:2026.11.0",
                f"{release.ALLOY_REPO}:{release.ALLOY_VERSION}"}
    refs = release.resolve(C[0], wanted, with_built_products(fake_digest(present)), C,
                           cloudflared_version="2026.11.0", lock=BUILT_LOCK)
    for n in wanted:
        if n.kind == "product":
            entry = BUILT_LOCK[n.source]
            assert refs[n.var] == f"{n.repo}:{entry['commit']}@{entry['digest']}"
    for n in main:
        assert refs[n.var] == f"{n.repo}:{C[2]}@{DIGEST}", "a half-built commit is skipped for the whole app"
    assert rooms == [other_app]
    for n in rooms:
        assert refs[n.var].startswith(f"{n.repo}:{C[4]}@")
    assert refs["IMAGE_SERVERS_EDGE"] == f"{release.EDGE_REPO}:{C[0]}@{DIGEST}"
    assert refs["IMAGE_SERVERS_DB"] == f"{release.DB_REPO}:{C[0]}@{DIGEST}"
    assert refs["IMAGE_CLOUDFLARED"] == f"{release.CLOUDFLARED_REPO}:2026.11.0@{DIGEST}"
    assert refs["IMAGE_ALLOY"] == f"{release.ALLOY_REPO}:{release.ALLOY_VERSION}@{DIGEST}"
    for ref in refs.values():
        assert any(rule.fullmatch(ref) for rule in updater.IMAGE_RULES), f"the server would refuse {ref}"


def test_missing_images_stop_the_release_with_the_app_named():
    with pytest.raises(deploy_images.MissingImage, match="no commit at or before ffffffff has images for"):
        release.resolve(C[0], release.needs(), with_built_products(fake_digest({f"{release.EDGE_REPO}:{C[0]}", f"{release.DB_REPO}:{C[0]}",
                                                            f"{release.CLOUDFLARED_REPO}:2026.11.0",
                                                            f"{release.ALLOY_REPO}:{release.ALLOY_VERSION}"})),
                        C, cloudflared_version="2026.11.0", lock=BUILT_LOCK)


@pytest.mark.parametrize("product", PRODUCTS)
def test_a_product_with_no_built_line_stops_the_release_with_the_product_named(product):
    # Every app image and every other product is in the registry: only this product's lock line is missing.
    present = {f"{n.repo}:{C[0]}" for n in release.needs() if n.kind == "app"}
    present |= {f"{release.EDGE_REPO}:{C[0]}", f"{release.DB_REPO}:{C[0]}", f"{release.CLOUDFLARED_REPO}:2026.11.0",
                f"{release.ALLOY_REPO}:{release.ALLOY_VERSION}"}
    lock = {**BUILT_LOCK, product: {**BUILT_LOCK[product], "commit": None, "digest": None}}
    with pytest.raises(deploy_images.MissingImage,
                       match=f"^{product}: ops/servers/products-lock.json has no built commit and digest yet$"):
        release.resolve(C[0], release.needs(), with_built_products(fake_digest(present)), C,
                        cloudflared_version="2026.11.0", lock=lock)


def test_cloudflared_version_must_be_set_and_exact():
    with pytest.raises(ValueError, match="CLOUDFLARED_VERSION"):
        release.resolve(C[0], release.needs(), fake_digest(set()), C, cloudflared_version="latest")
    with pytest.raises(ValueError):
        release.resolve("not-a-sha", release.needs(), fake_digest(set()), C, cloudflared_version="2026.11.0")


def test_cloudflared_version_is_pinned_in_git_and_the_variable_overrides_it(tmp_path, monkeypatch):
    pinned = (release.ROOT / "ops" / "servers" / "cloudflared-version").read_text().strip()
    assert re.fullmatch(r"[0-9]{4}\.[0-9]{1,2}\.[0-9]+", pinned)
    monkeypatch.delenv("CLOUDFLARED_VERSION", raising=False)
    assert release.cloudflared_version() == pinned
    monkeypatch.setenv("CLOUDFLARED_VERSION", "2026.11.1")
    assert release.cloudflared_version() == "2026.11.1"
    monkeypatch.setenv("CLOUDFLARED_VERSION", "")
    assert release.cloudflared_version(tmp_path) == ""
    with pytest.raises(ValueError, match="cloudflared-version"):
        release.resolve(C[0], release.needs(), fake_digest(set()), C, cloudflared_version=release.cloudflared_version(tmp_path))


def all_values() -> dict[str, str]:
    every, _, _ = release.setting_names()
    return {name: f"value-of-{name.lower()}" for name in every}


def test_settings_file_holds_only_names_from_the_compose_files_and_the_tunnel_token():
    values = all_values() | {"UNRELATED_SECRET": "must-not-appear", "GITHUB_TOKEN": "must-not-appear"}
    text = release.settings_text("a", values, "t" * 60)
    assert "must-not-appear" not in text
    assert "CLOUDFLARE_TUNNEL_TOKEN=" + "t" * 60 in text
    assert not any(line.startswith("IMAGE_") or line.startswith("RELEASE_SHA=") for line in text.splitlines())


def test_missing_required_setting_is_named_and_no_value_is_printed(capsys):
    values = all_values()
    values.pop("DB_BACKUP_PASSPHRASE")
    values.pop("TRIGGER_SIGNIN_SMTP_PASSWORD")   # required only by a service that does not run on the servers
    with pytest.raises(SystemExit) as stopped:
        release.settings_text("a", values, "t" * 60)
    message = str(stopped.value)
    assert "DB_BACKUP_PASSPHRASE" in message and "TRIGGER_SIGNIN_SMTP_PASSWORD" not in message
    assert "value-of-" not in message


def test_a_setting_not_used_on_the_servers_gets_a_harmless_value():
    values = all_values()
    values.pop("TRIGGER_SIGNIN_SMTP_PASSWORD")
    text = release.settings_text("a", values, "t" * 60)
    assert "TRIGGER_SIGNIN_SMTP_PASSWORD=" + release.NOT_ON_SERVERS in text


def fake_age(args, input=None, capture_output=True):
    out = Path(args[args.index("--output") + 1])
    out.write_bytes(b"encrypted-for-" + args[args.index("--recipient") + 1].encode() + b"\n" + input)
    return subprocess.CompletedProcess(args, 0, b"", b"")


def test_bundle_built_in_ci_verifies_on_the_server(tmp_path):
    key = tmp_path / "release-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    images = {"IMAGE_MAIN_TANK": f"ghcr.io/tervory-ai/tervory-tank/main-tank:{C[0]}@{DIGEST}"}
    out = tmp_path / "bundle"
    recipients = {"a": "age1" + "q" * 58, "b": "age1" + "p" * 58}
    manifest = release.write_bundle(out, C[0], images, {"a": "A=1\n", "b": "B=2\n"},
                                    recipients=recipients, run=fake_age)
    release.sign(out, key.read_text())
    assert set(manifest["files"]) >= {f"files/{rel}" for rel in release.bundle_files()}
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "release-signers").write_text(
        f'tervory-release namespaces="tervory-release" {key.with_suffix(".pub").read_text().strip()}\n')
    server = updater.Updater(updater.Paths(etc=etc, state_dir=tmp_path / "s", run_dir=tmp_path / "r"),
                             updater.Runner(), role="b", release_repo=release.RELEASE_REPO)
    checked = server.verify(out)
    assert checked["sha"] == C[0] and checked["images"] == images
    assert b"encrypted-for-age1" + b"p" * 58 in (out / "settings.b.age").read_bytes()


def test_bundle_refuses_a_bad_recipient_and_a_bad_key(tmp_path):
    with pytest.raises(SystemExit, match="AGE_RECIPIENT"):
        release.write_bundle(tmp_path / "x", C[0], {}, {"a": "", "b": ""}, recipients={"a": "nope", "b": "nope"},
                             run=fake_age)
    with pytest.raises(SystemExit, match="RELEASE_SIGNING_KEY"):
        release.sign(tmp_path, "")


class FakeRegistry:
    def __init__(self, tags: dict[str, str]) -> None:
        self.tags = dict(tags)
        self.moves: list[tuple[str, str]] = []

    def digest(self, ref: str) -> str:
        if "@" in ref:
            return ref.split("@", 1)[1]
        return self.tags.get(ref, "")

    def tag(self, source: str, target: str) -> None:
        self.moves.append((source, target))
        self.tags[target] = source.split("@", 1)[1]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


LIVE_A = f"{release.RELEASE_REPO}:server-a"
PREV_A = f"{release.RELEASE_REPO}:server-a-previous"
OLD, NEW = "sha256:" + "1" * 64, "sha256:" + "2" * 64


def test_promote_moves_the_tag_keeps_the_previous_and_drains_while_updating():
    registry, clock, drains = FakeRegistry({LIVE_A: OLD}), Clock(), []
    answers = iter([release.Health(False, ""), release.Health(True, C[1])] + [release.Health(True, C[0])] * 5)
    ok = release.promote("a", NEW, C[0], registry, probe=lambda: next(answers), timeout_s=600,
                         drain=drains.append, sleep=clock.sleep, clock=clock)
    assert ok
    assert registry.tags[LIVE_A] == NEW and registry.tags[PREV_A] == OLD
    assert drains == [False, True], "out of the load balancers while it updates, back in after"


def test_promote_that_never_turns_healthy_puts_the_tag_back_and_fails():
    registry, clock, drains = FakeRegistry({LIVE_A: OLD}), Clock(), []
    ok = release.promote("a", NEW, C[0], registry, probe=lambda: release.Health(True, C[1]), timeout_s=300,
                         drain=drains.append, sleep=clock.sleep, clock=clock)
    assert not ok
    assert registry.tags[LIVE_A] == OLD, "the server and the registry agree on the old release"
    assert drains == [False, True], "the server goes back into the load balancers even on failure"


def test_rollback_swaps_live_and_previous_and_waits_for_the_previous_commit():
    registry, clock = FakeRegistry({LIVE_A: NEW, PREV_A: OLD}), Clock()
    seen = []
    ok = release.rollback("a", registry, sha_of=lambda ref: seen.append(ref) or C[1],
                          probe=lambda: release.Health(True, C[1]), timeout_s=300, sleep=clock.sleep, clock=clock)
    assert ok and seen == [f"{release.RELEASE_REPO}@{OLD}"]
    assert registry.tags[LIVE_A] == OLD and registry.tags[PREV_A] == NEW, "a second rollback goes forward again"


def test_rollback_without_a_previous_release_stops():
    with pytest.raises(deploy_images.MissingImage):
        release.rollback("a", FakeRegistry({LIVE_A: NEW}), sha_of=lambda ref: C[1],
                         probe=lambda: release.Health(True, C[1]), timeout_s=10)


def test_wait_needs_several_healthy_answers_in_a_row():
    clock = Clock()
    answers = iter([release.Health(True, C[0]), release.Health(False, C[0])] + [release.Health(True, C[0])] * 3)
    assert release.wait_for("a", C[0], probe=lambda: next(answers), timeout_s=1000, sleep=clock.sleep, clock=clock)
    assert clock.now == 80, "the flap reset the count"


def test_health_url_is_per_server():
    assert release.health_url("b", "tervory.com") == "https://health-b.tervory.com/health"


def test_settings_secret_is_parsed_by_name_and_bad_lines_are_refused_without_values():
    parsed = release.parse_settings("# comment\n\nTANK_API_KEY=abc=def\n  REDIS_URL = rediss://x \n")
    assert parsed == {"TANK_API_KEY": "abc=def", "REDIS_URL": "rediss://x"}
    with pytest.raises(SystemExit) as stopped:
        release.parse_settings("TANK_API_KEY=abc\nthis is not a setting with-secret-value\n")
    assert "line 2" in str(stopped.value) and "secret-value" not in str(stopped.value)


# ---------------------------------------------------------------- engine switches

ORDER = release.ENGINE_ORDER
SWITCH_FILE = ROOT / release.SWITCHES


def through(step: str) -> dict[str, bool]:
    upto = ORDER.index(f"ENGINE_{step}_ENABLED")
    return {name: i <= upto for i, name in enumerate(ORDER)}


def test_the_committed_switch_file_is_valid_and_every_switch_reaches_tank_on_the_servers():
    state = release.load_switches(SWITCH_FILE)
    assert set(state) == set(ORDER)
    assert SWITCH_FILE.read_text() == release.switch_file(state), "one line per switch, in the agreed order"
    _, _, used = release.setting_names()
    assert set(ORDER) <= used, "compose passes no other setting: every switch must be named for a server service"
    production = release.load_yaml((ROOT / release.PRODUCTION).read_text())["services"]["tank"]["environment"]
    base = release.load_yaml((ROOT / "docker-compose.yml").read_text())["services"]["tank"]["environment"]
    for name in ORDER:
        assert name in production or name in base, f"{name} never reaches Tank"


@pytest.mark.parametrize("change, match", [
    ({"ENGINE_NOT_A_SWITCH_ENABLED": "true"}, "not engine switches: ENGINE_NOT_A_SWITCH_ENABLED"),
    ({"TANK_API_KEY": "false"}, "not engine switches: TANK_API_KEY"),
    ({"ENGINE_LEDGER_ENABLED": "yes"}, "only \"true\", \"1\" or \"false\": ENGINE_LEDGER_ENABLED"),
    ({"ENGINE_LEDGER_ENABLED": True}, "ENGINE_LEDGER_ENABLED"),
    ({"ENGINE_LEDGER_ENABLED": "TRUE"}, "ENGINE_LEDGER_ENABLED"),
    ({"ENGINE_C1_ENABLED": "1"}, "LEDGER is off but later steps are on: C1"),
])
def test_switch_file_refuses_anything_but_switches_in_order(change, match):
    data = {name: "false" for name in ORDER} | change
    with pytest.raises(release.SwitchError, match=match):
        release.parse_switches(data)


def test_switch_file_needs_every_switch_and_accepts_true_1_false():
    with pytest.raises(release.SwitchError, match="missing switches: ENGINE_STRIPE_METERING_ENABLED"):
        release.parse_switches({name: "false" for name in ORDER[:-1]})
    with pytest.raises(release.SwitchError, match="one JSON object"):
        release.parse_switches(["ENGINE_LEDGER_ENABLED"])
    data = {name: "false" for name in ORDER} | {"ENGINE_LEDGER_ENABLED": "1", "ENGINE_STATUS_NUMBERS_ENABLED": "true",
                                                 "ENGINE_C1_ENABLED": "true"}
    assert release.parse_switches(data) == through("C1")
    # Tank reads C1, C4 and I8 as '1' and every other switch as 'true': the settings say exactly that.
    settings = release.switch_settings(through("C4"))
    assert settings["ENGINE_C1_ENABLED"] == settings["ENGINE_C4_ENABLED"] == "1"
    assert settings["ENGINE_LEDGER_ENABLED"] == "true" and settings["ENGINE_ROUTER_ENABLED"] == "false"


def test_a_switch_in_server_settings_or_a_variable_is_refused_by_name_only(monkeypatch):
    monkeypatch.setenv("SERVER_SETTINGS", "TANK_API_KEY=placeholder-value-never-printed\nENGINE_C1_ENABLED=1\n")
    monkeypatch.setenv("VARS_JSON", '{"ENGINE_ROUTER_ENABLED": "true", "SERVER_DOMAIN": "tervory.com"}')
    with pytest.raises(release.SwitchError) as stopped:
        release._environment_values(release.load_switches(SWITCH_FILE))
    message = str(stopped.value)
    assert "SERVER_SETTINGS secret: ENGINE_C1_ENABLED" in message
    assert "repository variables: ENGINE_ROUTER_ENABLED" in message
    assert "placeholder-value-never-printed" not in message and "=1" not in message
    monkeypatch.setenv("SERVER_SETTINGS", "TANK_API_KEY=placeholder-value-never-printed\n")
    monkeypatch.setenv("VARS_JSON", '{"SERVER_DOMAIN": "tervory.com"}')
    values = release._environment_values(through("LEDGER"))
    assert values["ENGINE_LEDGER_ENABLED"] == "true" and values["ENGINE_STATUS_NUMBERS_ENABLED"] == "false"
    text = release.settings_text("a", all_values() | values, "t" * 60, release_id="ab" * 8)
    assert "ENGINE_LEDGER_ENABLED=true\n" in text and "ENGINE_C1_ENABLED=false\n" in text
    assert text.endswith("RELEASE_ID=" + "ab" * 8 + "\n")


def test_settings_never_take_the_release_id_from_the_environment():
    text = release.settings_text("a", all_values() | {"RELEASE_ID": "f" * 16}, "t" * 60)
    assert "RELEASE_ID=" not in text
    with pytest.raises(SystemExit, match="16 hex"):
        release.settings_text("a", all_values(), "t" * 60, release_id="not-hex")


def live(role, step=None, source="file"):
    return release.Live(role, through(step) if step else {n: False for n in ORDER}, source)


def test_a_normal_release_never_switches_on_and_never_undoes_an_unmerged_rollout():
    with pytest.raises(release.SwitchError, match="would switch on ROUTER. Switch-ons go through engine-rollout"):
        release.check_change([live("a", "ROUTER_LATENCY"), live("b", "ROUTER_LATENCY")], through("ROUTER"), rollout=False)
    with pytest.raises(release.SwitchError, match="would switch on LEDGER"):
        release.check_change([release.Live("a", None, "file"), live("b")], through("LEDGER"), rollout=False)
    # A reviewed revert of the file switches off.
    release.check_change([live("a", "ROUTER"), live("b", "ROUTER")], through("ROUTER_LATENCY"), rollout=False)
    # The same file as the live rollout: fine (that is the merged switch-file pull request).
    release.check_change([live("a", "C4", "rollout"), live("b", "C4", "rollout")], through("C4"), rollout=False)
    with pytest.raises(release.SwitchError, match="Server a and b runs switches from an engine-rollout"):
        release.check_change([live("a", "C4", "rollout"), live("b", "C4", "rollout")], through("C1"), rollout=False)
    release.check_change([live("a", "C1"), live("b", "C1")], through("C4"), rollout=True)


def test_live_releases_read_each_servers_recorded_switches():
    registry = FakeRegistry({LIVE_A: OLD})
    seen = []

    def manifest_of(ref):
        seen.append(ref)
        return {"sha": C[0], "engine_switches": through("C1"), "engine_switches_source": "rollout"}
    found = release.live_releases(registry, manifest_of)
    assert seen == [f"{release.RELEASE_REPO}@{OLD}"]
    assert found == [release.Live("a", through("C1"), "rollout"), release.Live("b", {n: False for n in ORDER}, "file")]
    assert release.live_releases(registry, lambda ref: {"sha": C[0]})[0].switches is None


def test_bundle_records_switches_and_release_id_and_still_verifies(tmp_path):
    key = tmp_path / "release-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    out = tmp_path / "bundle"
    extra = {"release_id": "c" * 16, "engine_switches": through("C4"), "engine_switches_source": "rollout"}
    release.write_bundle(out, C[0], {}, {"a": "A=1\n", "b": "B=2\n"}, run=fake_age, extra=extra,
                         recipients={"a": "age1" + "q" * 58, "b": "age1" + "p" * 58})
    release.sign(out, key.read_text())
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "release-signers").write_text(
        f'tervory-release namespaces="tervory-release" {key.with_suffix(".pub").read_text().strip()}\n')
    server = updater.Updater(updater.Paths(etc=etc, state_dir=tmp_path / "s", run_dir=tmp_path / "r"),
                             updater.Runner(), role="a", release_repo=release.RELEASE_REPO)
    checked = server.verify(out)
    assert checked["release_id"] == "c" * 16 and checked["engine_switches"] == through("C4")


def test_promote_waits_for_the_exact_release_not_just_the_commit():
    registry, clock = FakeRegistry({LIVE_A: OLD}), Clock()
    # The server keeps reporting the old release of the same commit: not healthy on the new one.
    ok = release.promote("a", NEW, C[0], registry, probe=lambda: release.Health(True, C[0], "1" * 16),
                         timeout_s=300, sleep=clock.sleep, clock=clock, release="2" * 16)
    assert not ok and registry.tags[LIVE_A] == OLD
    answers = iter([release.Health(True, C[0], "1" * 16)] + [release.Health(True, C[0], "2" * 16)] * 3)
    assert release.promote("a", NEW, C[0], FakeRegistry({LIVE_A: OLD}), probe=lambda: next(answers), timeout_s=600,
                           sleep=Clock().sleep, clock=Clock(), release="2" * 16)
    # A compose-only release reuses Tank's previously built image SHA (C[0]) under a new bundle commit (C[1]) and release id.
    assert release.wait_for("a", C[1], probe=lambda: release.Health(True, C[0], "3" * 16),
                            timeout_s=300, sleep=Clock().sleep, clock=Clock(), release="3" * 16)


def test_rollback_waits_for_the_previous_release_id():
    registry, clock = FakeRegistry({LIVE_A: NEW, PREV_A: OLD}), Clock()
    manifest = {"sha": C[0], "release_id": "1" * 16}
    assert not release.rollback("a", FakeRegistry({LIVE_A: NEW, PREV_A: OLD}), sha_of=lambda ref: manifest,
                                probe=lambda: release.Health(True, C[0], "2" * 16), timeout_s=100,
                                sleep=clock.sleep, clock=clock)
    assert release.rollback("a", registry, sha_of=lambda ref: manifest, probe=lambda: release.Health(True, C[0], "1" * 16),
                            timeout_s=100, sleep=Clock().sleep, clock=Clock())
    assert registry.tags[LIVE_A] == OLD


def test_switches_command_checks_the_committed_file(capsys):
    assert release.main(["switches"]) == 0
    assert "engine switches: 27 of 27 on, through STRIPE_METERING" in capsys.readouterr().out


def test_alloy_is_pinned_by_the_repository_version_and_its_digest():
    assert re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", release.ALLOY_VERSION)
    wanted = [n for n in release.needs() if n.kind == "alloy"]
    assert [n.var for n in wanted] == ["IMAGE_ALLOY"]
    with pytest.raises(deploy_images.MissingImage, match="grafana/alloy"):
        release.resolve(C[0], wanted, fake_digest(set()), C, cloudflared_version="2026.11.0")
    with pytest.raises(ValueError, match="alloy-version"):
        release.resolve(C[0], wanted, fake_digest(set()), C, cloudflared_version="2026.11.0", alloy_version="latest")
    refs = release.resolve(C[0], wanted, fake_digest({f"{release.ALLOY_REPO}:{release.ALLOY_VERSION}"}), C,
                           cloudflared_version="2026.11.0")
    assert any(rule.fullmatch(refs["IMAGE_ALLOY"]) for rule in updater.IMAGE_RULES), "the server accepts it"
    assert not any(rule.fullmatch(f"{release.ALLOY_REPO}:latest@{DIGEST}") for rule in updater.IMAGE_RULES)


# ---------------------------------------------------------------- products moved to their own repos

PRODUCT_COMMIT = "1" * 40
PRODUCT_DIGEST = "sha256:" + "7" * 64


def _product_lock(commit=PRODUCT_COMMIT, digest=PRODUCT_DIGEST, mirror=None):
    entry = {"repo": "Tervory-AI/tervory-tiger", "commit": commit, "image": "ghcr.io/tervory-ai/tiger",
             "digest": digest}
    if mirror:
        entry["mirror"] = mirror
    return {"tiger": entry}


def _product_root(tmp_path, lock):
    import json
    (tmp_path / "ops/servers").mkdir(parents=True)
    (tmp_path / release.PRODUCTION).write_text(
        "services:\n"
        "  agent-tiger:\n"
        "    image: ${IMAGE_PRODUCT_TIGER:?release sets the image}\n"
        "    x-product: tiger\n")
    (tmp_path / release.LOCK).write_text(json.dumps({"schema": 1, "products": lock}))
    return tmp_path


def test_moved_product_image_comes_from_the_lock_pinned_by_digest(tmp_path):
    lock = _product_lock()
    wanted = release.needs(_product_root(tmp_path, lock))
    assert wanted == [release.Need("IMAGE_PRODUCT_TIGER", "agent-tiger", "product", "ghcr.io/tervory-ai/tiger",
                                   source="tiger")]
    digest = lambda ref: PRODUCT_DIGEST if ref == f"ghcr.io/tervory-ai/tiger:{PRODUCT_COMMIT}" else ""
    refs = release.resolve(C[0], wanted, digest, C, cloudflared_version="2026.11.0", lock=lock)
    assert refs == {"IMAGE_PRODUCT_TIGER": f"ghcr.io/tervory-ai/tiger:{PRODUCT_COMMIT}@{PRODUCT_DIGEST}"}
    assert any(rule.fullmatch(refs["IMAGE_PRODUCT_TIGER"]) for rule in updater.IMAGE_RULES), "the server accepts it"
    assert not any(rule.fullmatch(f"ghcr.io/tervory-ai/tiger:latest@{PRODUCT_DIGEST}") for rule in updater.IMAGE_RULES)
    assert not any(rule.fullmatch(f"ghcr.io/tervory-ai/tervory-tank:{PRODUCT_COMMIT}@{PRODUCT_DIGEST}")
                   for rule in updater.IMAGE_RULES)


def test_moved_product_with_missing_or_mismatched_digest_is_refused(tmp_path):
    wanted = release.needs(_product_root(tmp_path, _product_lock()))
    with pytest.raises(deploy_images.MissingImage, match="was not found"):
        release.resolve(C[0], wanted, lambda ref: "", C, cloudflared_version="2026.11.0", lock=_product_lock())
    other = "sha256:" + "8" * 64
    with pytest.raises(deploy_images.MissingImage, match="not the digest in ops/servers/products-lock.json"):
        release.resolve(C[0], wanted, lambda ref: other, C, cloudflared_version="2026.11.0", lock=_product_lock())
    unbuilt = _product_lock(None, None)
    with pytest.raises(deploy_images.MissingImage, match="no built commit and digest"):
        release.resolve(C[0], wanted, lambda ref: PRODUCT_DIGEST, C, cloudflared_version="2026.11.0", lock=unbuilt)


@pytest.mark.parametrize("entry, message", [
    ({"commit": PRODUCT_COMMIT, "digest": None}, "both a commit and a digest"),
    ({"commit": "abc", "digest": PRODUCT_DIGEST}, "full sha"),
    ({"digest": "sha256:short"}, "full sha"),
    ({"image": "ghcr.io/tervory-ai/tervory-tank/tiger"}, "image must be ghcr.io/tervory-ai/tiger"),
    ({"repo": "someone/else"}, "Tervory-AI repo"),
])
def test_malformed_lock_lines_stop_the_release(tmp_path, entry, message):
    lock = _product_lock()
    lock["tiger"].update(entry)
    root = _product_root(tmp_path, lock)
    with pytest.raises(ValueError, match=message):
        release.load_lock(root)


def test_product_service_must_have_a_lock_line_and_the_right_setting(tmp_path):
    root = _product_root(tmp_path, {})
    with pytest.raises(ValueError, match="no line in ops/servers/products-lock.json"):
        release.needs(root)
    root = _product_root(tmp_path / "b", _product_lock())
    (root / release.PRODUCTION).write_text((root / release.PRODUCTION).read_text().replace(
        "IMAGE_PRODUCT_TIGER", "IMAGE_TIGER"))
    with pytest.raises(ValueError, match="should be IMAGE_PRODUCT_TIGER"):
        release.needs(root)


def test_mirror_must_be_the_tree_the_locked_image_was_built_from():
    tree = "e" * 40
    mirror = {"path": "tank/skills", "tree": tree}
    good_labels = {"org.opencontainers.image.revision": PRODUCT_COMMIT, release.MIRROR_TREE_LABEL: tree}
    digest = lambda ref: PRODUCT_DIGEST
    # built and matching
    release.check_mirrors(C[0], _product_lock(mirror=mirror), digest,
                          tree=lambda sha, path: tree, labels=lambda ref: good_labels)
    # not built yet: only Tank's tree is checked (the tree it held when the product moved)
    release.check_mirrors(C[0], _product_lock(None, None, mirror), digest,
                          tree=lambda sha, path: tree, labels=lambda ref: {})
    with pytest.raises(deploy_images.MissingImage, match="is not the tree"):
        release.check_mirrors(C[0], _product_lock(None, None, mirror), digest,
                              tree=lambda sha, path: "f" * 40, labels=lambda ref: {})
    with pytest.raises(deploy_images.MissingImage, match="was not built from"):
        release.check_mirrors(C[0], _product_lock(mirror=mirror), digest, tree=lambda sha, path: tree,
                              labels=lambda ref: good_labels | {release.MIRROR_TREE_LABEL: "f" * 40})
    with pytest.raises(deploy_images.MissingImage, match="not the digest"):
        release.check_mirrors(C[0], _product_lock(mirror=mirror), lambda ref: "sha256:" + "9" * 64,
                              tree=lambda sha, path: tree, labels=lambda ref: good_labels)


def test_the_repository_lock_is_valid_and_its_mirrors_match_this_tree():
    lock = release.load_lock()
    assert "skala" in lock
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    release.check_mirrors(head, {k: v for k, v in lock.items() if not v.get("commit")}, lambda ref: "")
    # Base's room and companions, the product brains with their sandboxes and browsers (Base's images),
    # Market Lab's room and researcher, Radix's three services (one image), Rig's room
    # and Forge, Tiger's browser, Tisan, the Trigger (CRM) room, the Workspace and Zenas (also its ZA room) are the production services
    # that take a moved product's image; every other service keeps today's path (built from this repository). Until a
    # product's line has a built commit and digest, the release refuses to plan and names it.
    assert sorted((n.service, n.source) for n in release.needs() if n.kind == "product") == [
        ("agent-base", "base"), ("agent-ghost", "autumbra-room"), ("agent-market-lab", "market-lab"),
        ("agent-radix", "radix"), ("agent-rig", "rig"), ("agent-tiger", "tiger-room"), ("agent-tisan", "tisan"),
        ("agent-trigger", "trigger"), ("agent-zenas", "zenas"), ("agent-zenas-za", "zenas"),
        ("base-brain", "base-brain"), ("base-browser", "base-browser"),
        ("base-browser-gateway", "base-browser-gateway"), ("base-sandbox", "base-sandbox"),
        ("figma-egress-proxy", "radix"), ("ghost-brain", "autumbra-room"), ("ghost-browser", "autumbra-browser"),
        ("ghost-sandbox", "base-sandbox"), ("market-lab-brain", "market-lab"),
        ("market-lab-browser", "base-browser"), ("market-lab-browser-gateway", "base-browser-gateway"),
        ("market-lab-sandbox", "base-sandbox"), ("market-research", "market-lab-researcher"),
        ("passive-egress", "radix"), ("radix-brain", "radix"), ("radix-browser", "base-browser"),
        ("radix-browser-gateway", "base-browser-gateway"), ("radix-egress-proxy", "radix"),
        ("radix-sandbox", "base-sandbox"), ("rig-brain", "rig-brain"), ("rig-browser", "base-browser"),
        ("rig-browser-gateway", "base-browser-gateway"), ("rig-forge", "rig-forge"),
        ("rig-forge-egress", "rig-forge"), ("rig-sandbox", "base-sandbox"), ("skala-brain", "skala-brain"), ("tiger", "tiger"),
        ("tiger-brain", "tiger-room"), ("tiger-browser", "base-browser"),
        ("tiger-browser-gateway", "base-browser-gateway"), ("tiger-sandbox", "base-sandbox"),
        ("tisan-brain", "tisan"), ("tisan-browser", "base-browser"),
        ("tisan-browser-gateway", "base-browser-gateway"), ("tisan-sandbox", "base-sandbox"),
        ("trigger-brain", "trigger"), ("trigger-browser", "base-browser"),
        ("trigger-browser-gateway", "base-browser-gateway"), ("trigger-sandbox", "base-sandbox"),
        ("workspace", "workspace"), ("zenas-brain", "zenas"), ("zenas-brain-za", "zenas")]
    assert {n.var for n in release.needs() if n.source == "radix"} == {"IMAGE_PRODUCT_RADIX"}
    unbuilt = [p for p in PRODUCTS if not (lock[p].get("commit") and lock[p].get("digest"))]
    if unbuilt:
        with pytest.raises(deploy_images.MissingImage,
                           match=f"^({'|'.join(unbuilt)}): ops/servers/products-lock.json has no built commit"):
            release.resolve(C[0], release.needs(), with_built_products(lambda ref: DIGEST), C,
                            cloudflared_version="2026.11.0", lock=lock)


AGE = "age1" + "q" * 58


def test_readiness_names_what_a_deploy_would_stop_on_and_never_a_value():
    ready = all_values() | {"SERVER_A_AGE_RECIPIENT": AGE, "SERVER_B_AGE_RECIPIENT": AGE,
                            "RELEASE_SIGNING_KEY": "value-of-key (an ssh PRIVATE KEY in production)"}
    assert release.readiness(ready, release.ROLES) == []
    # The same required names settings_text would stop on, and no more.
    values = dict(ready)
    values.pop("DB_BACKUP_PASSPHRASE")
    values.pop("TRIGGER_SIGNIN_SMTP_PASSWORD")   # required only by a service that does not run on the servers
    values["SERVER_B_AGE_RECIPIENT"] = "value-of-not-a-key"
    values.pop("RELEASE_SIGNING_KEY")
    problems = release.readiness(values, release.ROLES)
    assert problems == ["server a: required settings not set: DB_BACKUP_PASSPHRASE",
                        "server b: required settings not set: DB_BACKUP_PASSPHRASE",
                        "server b: SERVER_B_AGE_RECIPIENT is not an age public key",
                        "RELEASE_SIGNING_KEY is not an ssh private key"]
    assert "value-of-" not in " ".join(problems)
    assert release.missing_settings("a", values) == ["DB_BACKUP_PASSPHRASE"]
    with pytest.raises(SystemExit, match="DB_BACKUP_PASSPHRASE"):
        release.settings_text("a", values, "t" * 60)


def test_check_command_reads_the_environment_and_fails_on_any_problem(tmp_path, monkeypatch, capsys):
    import json
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"sha": C[0], "images": {"IMAGE_MAIN_TANK": "x"}}))
    settings = "\n".join(f"{k}={v}" for k, v in all_values().items() if not release.ENGINE_SWITCH.fullmatch(k))
    monkeypatch.setenv("SERVER_SETTINGS", settings)
    monkeypatch.setenv("VARS_JSON", json.dumps({"SERVER_A_AGE_RECIPIENT": AGE, "SERVER_B_AGE_RECIPIENT": AGE}))
    monkeypatch.setenv("RELEASE_SIGNING_KEY", "value-of-key (an ssh PRIVATE KEY in production)")
    assert release.main(["check", "--plan", str(plan)]) == 0
    assert "servers a b are ready to deploy" in capsys.readouterr().out
    monkeypatch.delenv("RELEASE_SIGNING_KEY")
    assert release.main(["check", "--plan", str(plan)]) == 1
    out = capsys.readouterr().out
    assert "::error::RELEASE_SIGNING_KEY is not an ssh private key" in out and "value-of-" not in out


def test_release_plan_op_resolves_and_checks_but_never_publishes_or_promotes():
    import yaml
    workflow = yaml.safe_load((ROOT / ".github/workflows/server-release.yml").read_text())
    steps = workflow["jobs"]["release"]["steps"]
    by_name = {s.get("name", ""): s for s in steps}
    runs_in_plan = {name for name, s in by_name.items() if "release-plan" in str(s.get("if", ""))}
    assert runs_in_plan == {"Log in to GHCR", "Build the edge helpers image (CI only, never on a server)",
                            "Resolve every image to a commit tag and digest",
                            "What a deploy would stop on (names only, no writes)",
                            "Keep only the servers this layout has (ops/servers/layout.json)"}
    check = by_name["What a deploy would stop on (names only, no writes)"]
    assert "CLOUDFLARE_API_TOKEN" not in check["env"], "the check asks Cloudflare for nothing"
    for name, step in by_name.items():
        if any(word in name for word in ("Bundle", "Publish", "Roll out", "Roll back", "Cloudflare")):
            assert "release-plan" not in str(step.get("if", "")), name


def test_market_lab_services_use_the_two_product_images():
    services = {need.service: need for need in release.needs()}
    for service, product in (("agent-market-lab", "market-lab"), ("market-research", "market-lab-researcher")):
        need = services[service]
        assert need.kind == "product" and need.source == product
        assert need.repo == f"ghcr.io/tervory-ai/{product}"
        assert need.var == "IMAGE_PRODUCT_" + product.upper().replace("-", "_")
    assert not deploy_images.built_services("agents/market_lab/docker-compose.yml")
    assert "market-research" not in {spec.service for spec in deploy_images.built_services("docker-compose.yml")}


def test_server_matrix_accounts_for_every_service_and_builds_no_room():
    matrix = {(row["compose"], row["service"]) for row in release.engine_matrix()}
    engines = {"Ferry", "agent-roles", "hermes", "litellm", "mcp", "r2-backup", "searxng", "tank",
               "local-model", "local-model-large", "forge-runner"}
    assert matrix == {("docker-compose.yml", service) for service in engines}
    lock = release.load_lock()
    for compose in (release.PRODUCTION, release.GPU):
        wanted = release.needs(compose=compose)
        upstream = {"trigger-languagetool", "trigger-signin-api", "trigger-signin-login", "redis", "qdrant",
                    "za-redis", "za-qdrant"} if compose == release.PRODUCTION else set()
        services = release.load_yaml((ROOT / compose).read_text())["services"]
        assert {n.service for n in wanted} == services.keys() - upstream
        for n in wanted:
            if n.kind == "app":
                assert (n.compose, n.source) in matrix
            elif n.kind == "product":
                assert n.repo == lock[n.source]["image"] and n.compose == ""
            else:
                assert n.kind in {"edge", "alloy", "cloudflared", "vllm", "pinned"}
    specs = deploy_images.built_services("docker-compose.yml")
    assert all((ROOT / s.dockerfile).is_file() for s in specs if s.service in engines)


def test_missing_product_and_denied_read_are_both_reported_with_full_tag(tmp_path):
    entry = _product_lock()["tiger"]
    lock = {"tiger": entry, "opli": {**entry, "image": "ghcr.io/tervory-ai/opli"}}
    tried = []

    def digest(ref):
        tried.append(ref)
        if "/opli:" in ref:
            raise deploy_images.PullDenied(f"{ref}: registry pull authorization failed (HTTP 403)")
        return ""

    registry = FakeRegistry({})
    registry.digest = digest
    with pytest.raises(deploy_images.MissingImage) as caught:
        release.verify_products(C[0], tmp_path, lock, registry)
    assert tried == [f"ghcr.io/tervory-ai/{name}:{entry['commit']}" for name in ("opli", "tiger")]
    assert "HTTP 403" in str(caught.value)
    assert "GHCR_PULL_TOKEN" in str(caught.value)
    assert "read:packages" in str(caught.value)
    assert f"{tried[1]} was not found" in str(caught.value)


def test_cli_plan_verifies_all_owner_packages_once_and_emits_only_runtime_images(tmp_path, monkeypatch):
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    # Every product image was built against this Tank commit and copies nothing from Tank.
    lock = {name: {**_built(entry), "tank_commit": head, "tank_paths": ""}
            for name, entry in release.load_lock().items()}
    tags = {f"{entry['image']}:{entry['commit']}": entry["digest"] for entry in lock.values()}
    mirror_labels = {f"{entry['image']}@{entry['digest']}": {
        "org.opencontainers.image.revision": entry["commit"],
        release.TANK_COMMIT_LABEL: entry["tank_commit"], release.TANK_PATHS_LABEL: entry["tank_paths"],
        **({release.MIRROR_TREE_LABEL: entry["mirror"]["tree"]} if "mirror" in entry else {})}
        for entry in lock.values()}
    inspected = []

    configs = []
    token = "fixture-product-reader"
    run = subprocess.run

    def run_tools(command, **kwargs):
        if command[0] == "git":
            return run(command, **kwargs)
        assert token not in os.environ.values()
        assert token not in command
        if command[0] == "gh":
            assert command[1:] == ["api", "--hostname", "github.com", "user", "--jq", ".login"]
            assert kwargs["env"]["GH_TOKEN"] == token
            return subprocess.CompletedProcess(command, 0, "product-owner\n", "")
        assert command[0] == "docker"
        if "login" in command:
            assert command[1] == "--config"
            assert command[3:] == ["login", "ghcr.io", "--username", "product-owner", "--password-stdin"]
            assert kwargs["input"] == token
            config = Path(command[2])
            assert config.is_dir() and config.stat().st_mode & 0o077 == 0
            configs.append(config)
            return subprocess.CompletedProcess(command, 0, "", "")
        args = command[3:] if command[1] == "--config" else command[1:]
        assert args[:3] == ["buildx", "imagetools", "inspect"]
        ref = args[3]
        if ref in tags or ref in mirror_labels:
            assert command[1:3] == ["--config", str(configs[0])]
            assert configs[0].is_dir()
        else:
            assert command[1] == "buildx", "Tank and upstream images use the default Docker config"
        if "--format" in args:
            output = json.dumps({"config": {"Labels": mirror_labels[ref]}})
        else:
            inspected.append(ref)
            output = "Digest: " + tags.get(ref, DIGEST)
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(subprocess, "run", run_tools)
    monkeypatch.setattr(release, "load_lock", lambda *a: lock)
    monkeypatch.setenv("GHCR_PULL_TOKEN", token)
    monkeypatch.delenv("GHCR_PULL_USER", raising=False)
    monkeypatch.setenv("TERVOR_GPU_SERVER", "true")
    monkeypatch.setenv("VLLM_VERSION", "v0.11.0")
    path = tmp_path / "plan.json"
    assert release.main(["plan", "--sha", head, "--out", str(path)]) == 0
    assert len(configs) == 1 and not configs[0].exists()
    images = json.loads(path.read_text())["images"]
    wanted = [*release.needs(), *release.needs(compose=release.GPU)]
    assert images.keys() == {n.var for n in wanted}
    assert all(inspected.count(ref) == 1 for ref in tags)
    for n in wanted:
        if n.kind == "product":
            entry = lock[n.source]
            assert images[n.var] == f"{entry['image']}:{entry['commit']}@{entry['digest']}"

def test_product_access_names_the_missing_secret_before_any_login(monkeypatch):
    monkeypatch.delenv("GHCR_PULL_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "fixture-writer")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected process"))
    with pytest.raises(SystemExit, match="^GHCR_PULL_TOKEN is missing"):
        release.main(["product-access"])


def test_product_access_login_failure_is_sanitized_and_cleans_credentials(monkeypatch, capsys):
    configs = []
    token = "fixture-bad-reader"

    def deny(cmd, **kwargs):
        assert cmd[0:2] == ["docker", "--config"] and cmd[-2:] == ["product-owner", "--password-stdin"]
        assert kwargs["input"] == token and kwargs["capture_output"]
        configs.append(Path(cmd[2]))
        return subprocess.CompletedProcess(cmd, 1, "", "unsanitized stderr " + token)

    monkeypatch.setattr(subprocess, "run", deny)
    monkeypatch.setenv("GHCR_PULL_USER", "product-owner")
    monkeypatch.setenv("GHCR_PULL_TOKEN", token)
    with pytest.raises(SystemExit, match="login failed for GHCR_PULL_TOKEN") as stopped:
        release.main(["product-access"])
    assert token not in str(stopped.value) + capsys.readouterr().out
    assert len(configs) == 1 and not configs[0].exists()


def test_access_checks_published_locks_and_release_still_requires_every_image(monkeypatch, tmp_path, capsys):
    lock = _product_lock()
    lock["tiger-room"] = dict(lock["tiger"], image="ghcr.io/tervory-ai/tiger-room", commit=None, digest=None)
    tag = f"{lock['tiger']['image']}:{lock['tiger']['commit']}"
    registry = deploy_images.Registry()
    monkeypatch.setattr(registry, "digest", lambda ref: lock["tiger"]["digest"] if ref == tag else "")
    monkeypatch.setattr(release, "load_lock", lambda *a: lock)
    monkeypatch.setattr(release, "read_product_images", lambda sha, root, entries, **kw:
                        release.verify_products(sha, root, entries, registry, **kw))
    assert release.main(["product-access"]) == 0
    output = capsys.readouterr().out
    assert "Awaiting publication (release blocked): tiger-room" in output
    assert "Verified 1 published product images" in output
    with pytest.raises(deploy_images.MissingImage, match="tiger-room.*no built commit"):
        release.main(["plan", "--sha", C[0], "--out", str(tmp_path / "plan")])
    assert not (tmp_path / "plan").exists()
    monkeypatch.setattr(registry, "digest", lambda ref: "")
    with pytest.raises(deploy_images.MissingImage, match="was not found"):
        release.main(["product-access"])


def test_workflows_use_the_org_secret_for_product_reads_and_the_job_token_for_tank_writes():
    import yaml
    for workflow, job, product_cmd in (("server-release", "release", " plan --root"),
                                       ("engine-rollout", "rollout", " plan --root"),
                                       ("servers", "product-access", " product-access")):
        flow = yaml.safe_load((ROOT / f".github/workflows/{workflow}.yml").read_text())
        config = flow["jobs"][job]
        steps = config["steps"]
        reads = [s for s in steps if product_cmd in s.get("run", "")]
        assert len(reads) == 1
        assert reads[0]["env"]["GHCR_PULL_TOKEN"] == "${{ secrets.GHCR_PULL_TOKEN }}"
        assert reads[0]["env"]["GHCR_PULL_USER"] == "${{ vars.GHCR_PULL_USER }}"
        assert all("GHCR_PULL_TOKEN" not in s.get("env", {}) for s in steps if s != reads[0])
        if job == "product-access":
            assert config["permissions"] == {"contents": "read"}
            assert config["if"] == "github.event_name == 'workflow_dispatch'"
            assert "github.token" not in json.dumps(steps)
        else:
            writer = next(s for s in steps if "docker login ghcr.io" in s.get("run", ""))
            assert writer["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
            assert 'docker login ghcr.io -u "$ACTOR" --password-stdin' in writer["run"]
            assert """printf '%s' "$GITHUB_TOKEN" | docker login""" in writer["run"]
            assert writer["env"]["HAS_PULL_TOKEN"] == "${{ secrets.GHCR_PULL_TOKEN != '' }}"
            assert writer["run"].index("GHCR_PULL_TOKEN is missing") < writer["run"].index("docker login")
            assert config["permissions"]["packages"] == "write"


def test_release_check_requires_search_secret(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(release, "_environment_values", lambda switches: {})
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"sha": C[0], "images": {}}))
    assert release.main(["check", "--plan", str(plan)]) == 1
    output = capsys.readouterr().out.splitlines()
    for role in release.ROLES:
        assert any(f"server {role}: required settings not set:" in line and "SEARXNG_SECRET" in line for line in output)


# ---------------------------------------------------------------- one Tank at release (28 Nov 2026)

TANK_OLD = "2" * 40
TANK_PATHS = "agents/_chassis/chassis tank/request_identity.py"


def _tank_lock(tank_commit=TANK_OLD, tank_paths=TANK_PATHS, **more):
    entry = dict(_product_lock()["tiger"], **more)
    if tank_commit is not None:
        entry["tank_commit"] = tank_commit
    if tank_paths is not None:
        entry["tank_paths"] = tank_paths
    return {"tiger": entry}


def _tank_labels(tank_commit=TANK_OLD, tank_paths=TANK_PATHS):
    return lambda ref: {release.TANK_COMMIT_LABEL: tank_commit, release.TANK_PATHS_LABEL: tank_paths}


def _diff(code, seen=None):
    def run(tank_commit, sha, paths):
        if seen is not None:
            seen.append((tank_commit, sha, paths))
        return code
    return run


def _digest(ref):
    return PRODUCT_DIGEST


def test_a_product_whose_tank_paths_did_not_change_is_current():
    seen = []
    stale = release.check_tank_current(C[0], _tank_lock(), _digest, diff=_diff(0, seen), labels=_tank_labels())
    assert stale == []
    assert seen == [(TANK_OLD, C[0], ["agents/_chassis/chassis", "tank/request_identity.py"])]


def test_a_product_whose_tank_paths_changed_is_stale():
    assert release.check_tank_current(C[0], _tank_lock(), _digest, diff=_diff(1), labels=_tank_labels()) == ["tiger"]


def test_a_product_with_no_tank_commit_is_stale_without_asking_git():
    never = lambda *a: pytest.fail("git is not asked")
    lock = _tank_lock(None, None)
    assert release.check_tank_current(C[0], lock, _digest, diff=never, labels=lambda ref: {}) == ["tiger"]
    unbuilt = _tank_lock(None, None, commit=None, digest=None)
    assert release.check_tank_current(C[0], unbuilt, lambda ref: "", diff=never,
                                      labels=lambda ref: pytest.fail("no image to read")) == ["tiger"]


def test_a_product_that_copies_nothing_from_tank_is_current_without_asking_git():
    never = lambda *a: pytest.fail("git is not asked")
    assert release.check_tank_current(C[0], _tank_lock(tank_paths=""), _digest, diff=never,
                                      labels=_tank_labels(tank_paths="")) == []


def test_a_tank_commit_git_does_not_know_is_stale(tmp_path):
    assert release.check_tank_current(C[0], _tank_lock(), _digest, diff=_diff(128), labels=_tank_labels()) == ["tiger"]
    # The real git call: an unknown commit is neither 0 nor 1.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert release.git_diff(TANK_OLD, C[0], ["tank"], tmp_path) not in (0, 1)


@pytest.mark.parametrize("labels", [
    _tank_labels(tank_commit="3" * 40),
    _tank_labels(tank_paths="tank/other.py"),
    lambda ref: {},
])
def test_lock_and_image_naming_a_different_tank_stop_with_the_product_named(labels):
    with pytest.raises(deploy_images.MissingImage, match="^tiger: the locked image and ops/servers/products-lock.json"):
        release.check_tank_current(C[0], _tank_lock(), _digest, diff=_diff(0), labels=labels)
    with pytest.raises(deploy_images.MissingImage, match="^tiger: the locked image"):
        release.check_tank_current(C[0], _tank_lock(None, None), _digest, diff=_diff(0), labels=_tank_labels())


def test_stale_products_come_back_sorted_and_the_real_git_diff_decides(tmp_path):
    repo = tmp_path / "tank"
    repo.mkdir()
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                                       check=True).stdout.strip()
    git("init", "-q", "-b", "main")
    git("config", "user.email", "placeholder@example.invalid")
    git("config", "user.name", "placeholder")
    (repo / "tank").mkdir()
    (repo / "tank/a.py").write_text("a = 1\n")
    (repo / "tank/b.py").write_text("b = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    old = git("rev-parse", "HEAD")
    (repo / "tank/b.py").write_text("b = 2\n")
    git("add", "-A")
    git("commit", "-q", "-m", "two")
    new = git("rev-parse", "HEAD")
    entry = _product_lock()["tiger"]
    lock = {"zeta": {**entry, "tank_commit": old, "tank_paths": "tank/b.py"},
            "alpha": {**entry, "tank_commit": old, "tank_paths": "tank/a.py tank/b.py"},
            "kept": {**entry, "tank_commit": old, "tank_paths": "tank/a.py"},
            "fresh": {**entry, "tank_commit": new, "tank_paths": "tank/b.py"}}
    diff = lambda commit, sha, paths: release.git_diff(commit, sha, paths, repo)
    assert release.check_tank_current(new, lock, _digest, diff=diff, labels=None) == ["alpha", "zeta"]


def _plan_stops(monkeypatch, tmp_path, lock, labels):
    registry = deploy_images.Registry()
    monkeypatch.setattr(registry, "digest", lambda ref: PRODUCT_DIGEST)
    monkeypatch.setattr(registry, "image_labels", labels)
    monkeypatch.setattr(release, "load_lock", lambda *a: lock)
    monkeypatch.setattr(release, "read_product_images", lambda sha, root, entries, **kw:
                        release.verify_products(sha, root, entries, registry, **kw))
    return release.main(["plan", "--sha", C[0], "--out", str(tmp_path / "plan.json")])


def test_plan_lists_each_products_tank_and_stops_naming_every_stale_one(monkeypatch, tmp_path, capsys):
    entry = _product_lock()["tiger"]
    lock = {"tiger": {**entry, "tank_commit": TANK_OLD, "tank_paths": ""},
            "rig": {**entry, "image": "ghcr.io/tervory-ai/rig", "repo": "Tervory-AI/tervory-rig"},
            "base": {**entry, "image": "ghcr.io/tervory-ai/base", "repo": "Tervory-AI/tervory-base"}}
    labels = lambda ref: _tank_labels(tank_paths="")(ref) if "/tiger@" in ref else {}
    with pytest.raises(deploy_images.MissingImage) as stopped:
        _plan_stops(monkeypatch, tmp_path, lock, labels)
    assert str(stopped.value) == ("Built against an older Tank: base, rig. Run server-release op=rebuild-stale, "
                                  "merge the lock pull requests it produces, then run this again.")
    assert not (tmp_path / "plan.json").exists()
    lines = capsys.readouterr().out.splitlines()
    assert [line.split() for line in lines if " tank " in line] == [
        ["base", "tank", "-", "STALE"], ["rig", "tank", "-", "STALE"], ["tiger", "tank", TANK_OLD[:12], "CURRENT"]]


def test_rebuild_stale_dry_run_lists_each_repo_once_and_sends_nothing(monkeypatch, tmp_path, capsys):
    entry = _product_lock()["tiger"]
    lock = {"tiger": dict(entry), "tiger-room": {**entry, "image": "ghcr.io/tervory-ai/tiger-room"},
            "rig": {**entry, "image": "ghcr.io/tervory-ai/rig", "repo": "Tervory-AI/tervory-rig"},
            "base": {**entry, "image": "ghcr.io/tervory-ai/base", "repo": "Tervory-AI/tervory-base",
                     "tank_commit": TANK_OLD, "tank_paths": ""}}
    monkeypatch.setattr(release, "load_lock", lambda *a: lock)
    monkeypatch.setattr(release, "post_dispatch", lambda *a: pytest.fail("a dry run sends nothing"))
    monkeypatch.setattr(release.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("a dry run sends nothing"))
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert release.main(["rebuild-stale", "--sha", C[0], "--dry-run", "--root", str(tmp_path)]) == 0
    body = json.dumps({"event_type": "tank-updated", "client_payload": {"tank_ref": C[0]}})
    assert capsys.readouterr().out.splitlines() == [
        f"Tervory-AI/tervory-rig would be sent {body}", f"Tervory-AI/tervory-tiger would be sent {body}"]


def test_rebuild_stale_sends_one_event_per_repo_and_reports_a_refusal(monkeypatch, tmp_path, capsys):
    entry = _product_lock()["tiger"]
    lock = {"tiger": dict(entry), "tiger-room": {**entry, "image": "ghcr.io/tervory-ai/tiger-room"},
            "rig": {**entry, "image": "ghcr.io/tervory-ai/rig", "repo": "Tervory-AI/tervory-rig"}}
    token = "fixture-dispatch-token"
    sent = []

    def post(repo, body, used):
        sent.append((repo, body, used))
        return 404 if repo.endswith("rig") else 204

    assert release.rebuild_stale(C[0], lock, token=token, post=post, diff=_diff(1)) == 1
    body = {"event_type": "tank-updated", "client_payload": {"tank_ref": C[0]}}
    assert sent == [("Tervory-AI/tervory-rig", body, token), ("Tervory-AI/tervory-tiger", body, token)]
    out = capsys.readouterr().out
    assert out.splitlines() == ["Tervory-AI/tervory-rig 404", "Tervory-AI/tervory-tiger 204"] and token not in out
    assert release.rebuild_stale(C[0], lock, token=token, post=lambda *a: 204, diff=_diff(1)) == 0
    with pytest.raises(SystemExit, match="GH_TOKEN is missing"):
        release.rebuild_stale(C[0], lock, token="", post=post, diff=_diff(1))
    with pytest.raises(SystemExit, match="full 40-character"):
        release.rebuild_stale("main", lock, token=token, post=post)
    current = {"tiger": {**entry, "tank_commit": TANK_OLD, "tank_paths": ""}}
    assert release.rebuild_stale(C[0], current, token="", post=lambda *a: pytest.fail("nothing is stale")) == 0


def test_the_dispatch_request_is_the_documented_one_and_keeps_the_token_in_a_header(monkeypatch, capsys):
    token = "fixture-dispatch-token"
    seen = []

    class Reply:
        status = 204
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def urlopen(request, timeout):
        seen.append(request)
        return Reply()

    monkeypatch.setattr(release.urllib.request, "urlopen", urlopen)
    body = {"event_type": "tank-updated", "client_payload": {"tank_ref": C[0]}}
    assert release.post_dispatch("Tervory-AI/tervory-rig", body, token) == 204
    request = seen[0]
    assert request.full_url == "https://api.github.com/repos/Tervory-AI/tervory-rig/dispatches"
    assert request.get_method() == "POST" and json.loads(request.data) == body
    assert request.get_header("Authorization") == f"Bearer {token}" and token not in request.full_url

    def refused(request, timeout):
        raise release.urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(release.urllib.request, "urlopen", refused)
    assert release.post_dispatch("Tervory-AI/tervory-rig", body, token) == 403
    assert token not in capsys.readouterr().out


def test_rebuild_stale_op_sends_events_only_and_holds_the_token_in_one_step():
    import yaml
    text = (ROOT / ".github/workflows/server-release.yml").read_text()
    workflow = yaml.safe_load(text)
    assert "rebuild-stale" in workflow[True]["workflow_dispatch"]["inputs"]["op"]["options"]
    job = workflow["jobs"]["release"]
    assert job["environment"] == "production"
    holders = [s for s in job["steps"] if "TANK_REVENDOR_TOKEN" in json.dumps(s)]
    assert len(holders) == 1 and text.count("TANK_REVENDOR_TOKEN") == 1
    step = holders[0]
    assert step["if"] == "${{ env.OP == 'rebuild-stale' }}"
    assert step["env"] == {"GH_TOKEN": "${{ secrets.TANK_REVENDOR_TOKEN }}"}
    assert step["run"] == 'python3 ops/servers/release.py rebuild-stale --sha "$SHA"'
    always = {"What to do", "Pick the commit (main only)",
              "Install the existing pinned YAML parser (reads the compose files)"}
    for other in job["steps"]:
        if other is step or "uses" in other or other["name"] in always:
            continue
        assert "if" in other, f"{other['name']} would also run for rebuild-stale"
        assert "rebuild-stale" not in other["if"], other["name"]
    for name in ("live-check", "engine-live-proof", "payee-audit-proof", "bank-transfer-proof"):
        assert "rebuild-stale" not in workflow["jobs"][name]["if"]


def test_product_image_workflow_supplies_tank_and_records_it():
    import yaml
    text = (ROOT / ".github/workflows/product-image.yml").read_text()
    assert text.splitlines()[0] == "# ONE-TANK-CONTRACT-1"
    flow = yaml.safe_load(text)
    assert flow[True]["workflow_call"]["inputs"]["tank_ref"] == {
        "description": "A 40-character Tank commit to build against (Tank's rebuild-stale sets it). "
                       "Empty: the tip of Tank's main.", "type": "string", "default": ""}
    check, image, lock_pr = (flow["jobs"][name] for name in ("check", "image", "lock-pr"))
    assert check["outputs"] == {"tank_sha": "${{ steps.tank-source.outputs.sha }}",
                                "vendored": "${{ steps.tank-source.outputs.vendored }}"}
    choose = next(s for s in check["steps"] if s.get("name") == "Choose the Tank commit")
    assert choose["id"] == "tank-source"
    order = [choose["run"].index(mark) for mark in ('-n "$TANK_REF"', '-f "$legacy/SOURCE"', "git ls-remote")]
    assert order == sorted(order), "tank_ref, then a repo not converted yet, then the tip of main"
    assert "TANK_READ_TOKEN@" not in choose["run"] and "echo \"$TANK_READ_TOKEN" not in choose["run"]
    assert "https://github.com/Tervory-USA/tervory-tank refs/heads/main" in choose["run"]
    build = next(s for s in image["steps"] if s.get("id") == "push")["run"]
    for needed in ('tank_paths.py" "$DOCKERFILE"', '--build-context "tank=$tank_src"',
                   '--label "org.tervory.tank.commit=$TANK_SHA"', '--label "org.tervory.tank.paths=$paths"'):
        assert needed in build, needed
    assert release.TANK_COMMIT_LABEL in build and release.TANK_PATHS_LABEL in build
    assert image["outputs"]["tank_commit"] == "${{ steps.push.outputs.tank_commit }}"
    assert image["outputs"]["tank_paths"] == "${{ steps.push.outputs.tank_paths }}"
    bump = lock_pr["steps"][-1]["run"]
    assert '--tank-commit "$TANK_COMMIT" --tank-paths "$TANK_PATHS"' in bump
    for step in (s for job in flow["jobs"].values() for s in job["steps"] if "uses" in s):
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), "every action is pinned to a commit"
    assert flow["permissions"] == {"contents": "read"}
    assert image["permissions"] == {"contents": "read", "packages": "write"}
    assert check["permissions"] == lock_pr["permissions"] == {"contents": "read"}


def test_day_one_engine_profile_switches_every_feature_on():
    # Founder, 7 Dec 2026: day one runs with every engine feature on. engine-rollout reaches this
    # profile with through=STRIPE_METERING and stripe_metering ticked, one proven step at a time.
    profile = json.loads((ROOT / "ops/servers/engine-day-one.json").read_text())
    state = release.parse_switches(profile, "ops/servers/engine-day-one.json")
    assert list(profile) == list(release.ENGINE_ORDER) and len(profile) == 27
    assert all(state.values())
    workflow = (ROOT / ".github/workflows/engine-rollout.yml").read_text()
    assert "engine-day-one.json" in workflow and "- STRIPE_METERING" in workflow


def test_room_templates_ship_in_the_release_and_never_stop_it():
    # The rooms door (tank/rooms_door.py, updater.py): server a starts Rig store rooms from the
    # template in the signed release; their names reach the server, none is required to release.
    assert release.room_files() == {"rig": "agents/rig/docker-compose.room.yml",
                                    "autumbra": "ops/servers/rooms/autumbra-enforce.yml"}
    assert "agents/rig/docker-compose.room.yml" in release.bundle_files()
    assert "ops/servers/rooms/autumbra-enforce.yml" in release.bundle_files()
    every, required, used = release.setting_names()
    assert {"RIG_RETAILER_KEY", "TANK_KEY_RIG", "R2_ACCESS_KEY_ID_RIG"} <= every & used
    room_only = {"RIG_RETAILER_KEY", "RIG_ROOM_TENANT", "RIG_ROOM_DB_PASSWORD", "AUTUMBRA_ROOM_TENANT",
                 "AUTUMBRA_ROOM_HEALTH_VOLUME", "CLOUDFLARE_API_TOKEN_ENFORCE"}
    assert not room_only & set(release.missing_settings("a", {}))


def test_the_database_backup_passphrase_comes_from_backup_age_key(monkeypatch):
    """No extra secret: server-release derives the pgBackRest passphrase from BACKUP_AGE_KEY."""
    key = "AGE-SECRET-KEY-1" + "Q" * 58
    monkeypatch.setenv("BACKUP_AGE_KEY", key)
    monkeypatch.delenv("SERVER_SETTINGS", raising=False)
    values = release._environment_values()
    assert values["DB_BACKUP_PASSPHRASE"] == release.db_passphrase.db_backup_passphrase(key)
    assert key not in values["DB_BACKUP_PASSPHRASE"] and len(values["DB_BACKUP_PASSPHRASE"]) == 64
    monkeypatch.setenv("BACKUP_AGE_KEY", "not-a-key")
    assert "DB_BACKUP_PASSPHRASE" not in release._environment_values()


def test_hf_inference_token_secret_wins_over_server_settings(monkeypatch):
    """One provider key can be replaced without rewriting all of SERVER_SETTINGS (14 Dec: HF 401)."""
    monkeypatch.setenv("SERVER_SETTINGS", "HF_INFERENCE_TOKEN=dummy-old\nOPENAI_API_KEY=dummy-openai\n")
    monkeypatch.delenv("HF_INFERENCE_TOKEN", raising=False)
    names = ("HF_INFERENCE_TOKEN", "OPENAI_API_KEY")

    def picked():
        values = release._environment_values()
        return [values[name] for name in names]

    assert picked() == ["dummy-old", "dummy-openai"]
    monkeypatch.setenv(names[0], "dummy-new")
    assert picked() == ["dummy-new", "dummy-openai"]
    flow = (ROOT / ".github/workflows/server-release.yml").read_text()
    assert flow.count("HF_INFERENCE_TOKEN: ${{ secrets.HF_INFERENCE_TOKEN }}") == 2
    for name in release.PROVIDER_KEY_SECRETS:
        assert flow.count(f"{name}: ${{{{ secrets.{name} }}}}") == 2, name
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-openai-secret")
    assert picked() == ["dummy-new", "dummy-openai-secret"]


# ---------------------------------------------------------------- slim zinzan layout (9 Dec 2026)

def test_committed_layout_file_is_valid():
    data = json.loads((ROOT / release.LAYOUT_FILE).read_text())
    assert data["layout"] in release.LAYOUTS
    assert tuple(data["servers"]) in release.LAYOUTS[data["layout"]]


def test_layout_file_with_wrong_servers_is_refused(tmp_path, monkeypatch):
    monkeypatch.undo()
    (tmp_path / "ops/servers").mkdir(parents=True)
    (tmp_path / release.LAYOUT_FILE).write_text(json.dumps({"layout": "full", "servers": ["a"]}))
    with pytest.raises(SystemExit, match="layout.json"):
        release.load_layout(tmp_path)
    (tmp_path / release.LAYOUT_FILE).write_text(json.dumps({"layout": "zinzan", "servers": ["b"]}))
    with pytest.raises(SystemExit, match="layout.json"):
        release.load_layout(tmp_path)
    (tmp_path / release.LAYOUT_FILE).write_text(json.dumps({"layout": "zinzan", "servers": ["a"]}))
    assert release.load_layout(tmp_path) == {"layout": "zinzan", "servers": ("a",)}


def test_a_commit_without_a_layout_file_is_the_full_layout(tmp_path, monkeypatch):
    monkeypatch.undo()
    assert release.load_layout(tmp_path) == {"layout": "full", "servers": ("a", "b")}


def test_full_layout_runs_every_product_and_za_on_both_servers():
    values = {name: "x" for name in release.ZA_REQUIRED}
    # layout.json has "forge": true (founder, 15 Dec 2026): the forge runs on server a only.
    assert release.profiles_for(values, ("a", "b")) == {"a": ["full", "za", "forge"], "b": ["full", "za"]}
    assert release.profiles_for({**values, "ZA_ON_SERVERS": "false"}, ("a", "b", "gpu")) == {
        "a": ["full", "forge"], "b": ["full"], "gpu": []}


def test_zinzan_layout_runs_neither_the_other_products_nor_za(monkeypatch):
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: dict(ZINZAN_LAYOUT))
    # ZA's settings are not asked for at all: ZA never runs in the slim layout.
    assert release.profiles_for({}, ("a",)) == {"a": ["forge"]}
    assert release.profiles_for({"TERVOR_GPU_SERVING_ENABLED": "true"}, ("a", "gpu")) == {
        "a": ["tervor-gpu", "forge"], "gpu": ["tervor-gpu"]}
    assert release.layout_roles({}) == ("a",)
    assert release.layout_roles({"IMAGE_VLLM": "x"}) == ("a", "gpu")


def test_zinzan_layout_refuses_a_brain_switch(monkeypatch):
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: dict(ZINZAN_LAYOUT))
    # Rig works beside Zin.Zan, so its brain may run; no other brain does.
    release.check_layout({"RIG_BRAIN_ENABLED": "true", "TIGER_BRAIN_ENABLED": "false"})
    with pytest.raises(SystemExit, match="TIGER_BRAIN_ENABLED"):
        release.check_layout({"TIGER_BRAIN_ENABLED": "true"})
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: dict(FULL_LAYOUT))
    release.check_layout({"TIGER_BRAIN_ENABLED": "true"})


def test_zinzan_check_asks_only_for_server_a(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: dict(ZINZAN_LAYOUT))
    monkeypatch.setattr(release, "_environment_values", lambda switches: {})
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"sha": C[0], "images": {}}))
    assert release.main(["check", "--plan", str(plan)]) == 1
    output = capsys.readouterr().out
    assert "layout: zinzan on servers a" in output
    assert "server a: SERVER_A_AGE_RECIPIENT" in output
    assert "server b:" not in output


def test_servers_command_keeps_only_the_layouts_servers(monkeypatch, capsys):
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: dict(ZINZAN_LAYOUT))
    for want, have in (("a b", "a"), ("b", ""), ("gpu", "gpu"), ("a", "a")):
        assert release.main(["servers", "--want", want]) == 0
        assert capsys.readouterr().out.strip() == have
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: dict(FULL_LAYOUT))
    assert release.main(["servers", "--want", "a b"]) == 0
    assert capsys.readouterr().out.strip() == "a b"


def test_workflow_deploys_only_the_layouts_servers():
    import yaml
    text = (ROOT / ".github/workflows/server-release.yml").read_text()
    steps = yaml.safe_load(text)["jobs"]["release"]["steps"]
    step = next(s for s in steps if s.get("id") == "layout")
    assert "release.py servers --want" in step["run"] and "layout.json" in step["run"]
    assert "needs.release.outputs.promoted == 'a b'" not in text
    assert text.count("needs.release.outputs.complete == 'true'") == 3


def test_server_settings_extra_fallback_and_switch_refusal(monkeypatch):
    monkeypatch.setenv("VARS_JSON", "{}")
    monkeypatch.setenv("SERVER_SETTINGS", "POSTGRES_PASSWORD=dummy-primary\n")
    monkeypatch.setenv("SERVER_SETTINGS_EXTRA", "POSTGRES_PASSWORD=dummy-extra\nQDRANT_API_KEY=dummy-extra-qdrant\n")
    values = release._environment_values(through("LEDGER"))
    assert values["POSTGRES_PASSWORD"] == "dummy-primary"
    assert values["QDRANT_API_KEY"] == "dummy-extra-qdrant"
    monkeypatch.setenv("SERVER_SETTINGS_EXTRA", "ENGINE_C1_ENABLED=1\n")
    with pytest.raises(release.SwitchError, match="SERVER_SETTINGS_EXTRA secret: ENGINE_C1_ENABLED"):
        release._environment_values(release.load_switches(SWITCH_FILE))


def test_empty_server_settings_entries_do_not_clobber_variables_or_extra(monkeypatch):
    monkeypatch.setenv("VARS_JSON", '{"RIG_TRUSTED_PROXY_CIDRS": "172.16.0.0/12"}')
    monkeypatch.setenv("SERVER_SETTINGS_EXTRA", "RIG_TRUSTED_PROXY_CIDRS=\nQDRANT_API_KEY=dummy-extra-qdrant\n")
    monkeypatch.setenv("SERVER_SETTINGS", "RIG_TRUSTED_PROXY_CIDRS=\nQDRANT_API_KEY=\n")
    values = release._environment_values(through("LEDGER"))
    assert values["RIG_TRUSTED_PROXY_CIDRS"] == "172.16.0.0/12"
    assert values["QDRANT_API_KEY"] == "dummy-extra-qdrant"
    assert "RIG_TRUSTED_PROXY_CIDRS" not in release.RELEASE_PROVIDED




def test_the_day_one_profile_is_the_one_switch_on_a_normal_release_takes():
    # Founder, 7 Dec 2026: every engine feature on. The file may go straight to that profile;
    # any other switch-on still goes through engine-rollout one step at a time.
    day_one = release.day_one_state()
    off = release.Live("a", {name: False for name in release.ENGINE_ORDER}, "file")
    release.check_change([off], day_one, rollout=False)
    partly = {**day_one, release.ENGINE_ORDER[-1]: False}
    with pytest.raises(release.SwitchError, match="Switch-ons go through engine-rollout"):
        release.check_change([off], partly, rollout=False)
    assert release.load_switches(ROOT / release.SWITCHES) == day_one


def test_the_forge_images_are_pinned_by_the_repository_versions_and_their_digests():
    wanted = [n for n in release.needs() if n.kind == "pinned"]
    assert {n.var for n in wanted} == {"IMAGE_FORGEJO", "IMAGE_BUILDKIT"}
    refs = release.resolve(C[0], wanted, lambda ref: DIGEST, C, cloudflared_version="2026.11.0")
    assert refs["IMAGE_FORGEJO"] == f"codeberg.org/forgejo/forgejo:{release.FORGEJO_VERSION}@{DIGEST}"
    assert refs["IMAGE_BUILDKIT"].startswith("docker.io/moby/buildkit:v") and "-rootless@" in refs["IMAGE_BUILDKIT"]
    with pytest.raises(deploy_images.MissingImage, match="forgejo"):
        release.resolve(C[0], wanted, lambda ref: "", C, cloudflared_version="2026.11.0")
    for ref in refs.values():
        assert any(rule.fullmatch(ref) for rule in updater.IMAGE_RULES), ref
