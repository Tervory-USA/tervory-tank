"""The GPU server (ops/servers role gpu): compose rules, the vLLM script, the relay and health,
and the release, updater and Cloudflare plan with the GPU in them. Offline: vLLM is the fake in
tests/fake_vllm.py, Hugging Face downloads are a function that writes files, and Cloudflare,
GHCR and Docker are the fakes the other server tests use.

No real vLLM runs here: its CPU backend has no prebuilt image small enough for CI time, so the
serving path is proved against the fake OpenAI-compatible server instead.
"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from fake_vllm import FakeVllm

ROOT = Path(__file__).resolve().parents[1]
GPU = ROOT / "ops/servers/docker-compose.gpu.yml"
PRODUCTION = ROOT / "ops/servers/docker-compose.production.yml"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


release = _load("servers_release", ROOT / "ops/servers/release.py")


@pytest.fixture(autouse=True)
def full_layout(monkeypatch):
    """These tests are about the two-server layout (ops/servers/layout.json may say otherwise)."""
    monkeypatch.setattr(release, "load_layout", lambda root=release.ROOT: {"layout": "full", "servers": ("a", "b")})
updater = _load("servers_updater", ROOT / "ops/servers/updater.py")
node = _load("tervor_vllm", ROOT / "ops/servers/gpu/tervor_vllm.py")
relay = _load("gpu_relay", ROOT / "ops/servers/edge/gpu_relay.py")
health = _load("gpu_health", ROOT / "ops/servers/edge/gpu_health.py")
cf_setup = _load("servers_cloudflare", ROOT / "ops/servers/cloudflare_setup.py")
sys.path.insert(0, str(ROOT / "tank"))
tervor_gpu = importlib.import_module("tervor_gpu")  # tank is not a package

SERVING = ("tervor-fetch", "tervor-vllm", "tervor-adapters")
BASE = {"artifact": "fixture-org/base", "revision": "1" * 40, "sha256": ""}
MODEL = "tervor-lite-1.0-zenas-20261107"


def render(path: Path, *profiles: str, values: dict | None = None) -> dict:
    names = release.setting_names()[0] | release.setting_names(compose=release.GPU)[0]
    env = {name: f"placeholder-{name.lower()}" for name in names} | (values or {})
    with tempfile.TemporaryDirectory() as folder:
        env_file = Path(folder) / "names.env"
        env_file.write_text("".join(f"{k}={v}\n" for k, v in sorted(env.items())))
        args = ["docker", "compose", "--env-file", str(env_file), "--file", str(path)]
        for profile in profiles:
            args += ["--profile", profile]
        result = subprocess.run([*args, "config", "--format", "json"], capture_output=True, text=True,
                                cwd=path.parent)
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def gpu_on() -> dict:
    # Numbers keep their compose defaults: a placeholder is not a number.
    return render(GPU, "tervor-gpu", values={"TERVOR_GPU_SERVING_ENABLED": "true"})


# ------------------------------------------------------------------ compose

def test_serving_is_off_unless_the_profile_is_on():
    off = render(GPU)
    assert set(off["services"]) == {"cloudflared", "gpu-health"}, "no GPU service runs while serving is off"
    on = render(GPU, "tervor-gpu")
    assert set(SERVING) <= set(on["services"])
    assert release.profiles_for({"ZA_ON_SERVERS": "false"}, release.ALL_ROLES) == {"a": ["full"], "b": ["full"], "gpu": []}
    assert release.profiles_for({"TERVOR_GPU_SERVING_ENABLED": "true", "ZA_ON_SERVERS": "false"}, ("a", "gpu")) == {
        "a": ["tervor-gpu", "full"], "gpu": ["tervor-gpu"]}
    production = render(PRODUCTION)
    assert "tervor-gpu" not in production["services"], "the relay on a and b is off as well"
    assert "tervor-gpu" in render(PRODUCTION, "tervor-gpu")["services"]


def test_every_gpu_service_is_capped_checked_and_sealed(gpu_on):
    networks = gpu_on["networks"]
    for name, service in gpu_on["services"].items():
        assert "build" not in service, name
        assert 0 < int(service["mem_limit"]) <= 48 * 1024 ** 3, f"{name}: memory cap"
        assert 0 < float(service["cpus"]) <= 12, f"{name}: CPU cap"
        assert not service.get("ports") and not service.get("privileged") and not service.get("cap_add"), name
        assert service.get("network_mode") in (None, ""), name
        assert service.get("cap_drop") == ["ALL"] and service.get("read_only") is True, f"{name}: hardening"
        if (service.get("labels") or {}).get("tervory.oneshot") == "true":
            assert service["restart"] == "no", name
        else:
            assert service["restart"] == "unless-stopped" and service["healthcheck"]["test"], name
        for volume in service.get("volumes") or []:
            if volume["type"] == "bind":
                assert volume["source"] == str(ROOT / "ops/servers/gpu/tervor_vllm.py") and volume["read_only"], name
            elif volume["type"] == "volume":
                assert volume["source"] in {"tervor_artifacts", "tervor_vllm_cache"}, name
        out = [n for n in service.get("networks") or {} if not networks[n].get("internal")]
        assert not out or name in {"cloudflared", "tervor-fetch", "tervor-adapters"}, f"{name} has a route out"
    vllm = gpu_on["services"]["tervor-vllm"]
    assert all(networks[n].get("internal") for n in vllm["networks"]), "vLLM has no route out"
    artifacts = next(v for v in vllm["volumes"] if v["target"] == "/artifacts")
    assert artifacts["read_only"] is True, "vLLM only reads artifacts the adapter manager checked"


def test_only_vllm_gets_the_gpu_and_the_compute_servers_get_none(gpu_on):
    def gpu(service):
        devices = ((service.get("deploy") or {}).get("resources") or {}).get("reservations", {}).get("devices") or []
        return [d for d in devices if "gpu" in d.get("capabilities", [])]
    assert [n for n, s in gpu_on["services"].items() if gpu(s)] == ["tervor-vllm"]
    assert gpu(gpu_on["services"]["tervor-vllm"])[0]["count"] == 1
    for name, service in render(PRODUCTION, "tervor-gpu")["services"].items():
        assert not gpu(service), f"{name} asks for a GPU on a compute server"


def test_gpu_images_come_from_the_release_and_vllm_is_pinned_by_digest():
    wanted = {n.var: n for n in release.needs(compose=release.GPU)}
    assert set(wanted) == {"IMAGE_CLOUDFLARED", "IMAGE_SERVERS_EDGE", "IMAGE_VLLM"}
    digest = "sha256:" + "e" * 64
    found = lambda ref: digest if ref in {f"{release.VLLM_REPO}:v0.11.0", f"{release.CLOUDFLARED_REPO}:2026.11.0",
                                          f"{release.EDGE_REPO}:{'f' * 40}"} else ""
    refs = release.resolve("f" * 40, list(wanted.values()), found, ["f" * 40], cloudflared_version="2026.11.0",
                           vllm_version="v0.11.0")
    assert refs["IMAGE_VLLM"] == f"{release.VLLM_REPO}:v0.11.0@{digest}"
    for ref in refs.values():
        assert any(rule.fullmatch(ref) for rule in updater.IMAGE_RULES), f"the GPU server would refuse {ref}"
    with pytest.raises(ValueError, match="VLLM_VERSION"):
        release.resolve("f" * 40, list(wanted.values()), found, ["f" * 40], cloudflared_version="2026.11.0",
                        vllm_version="latest")
    assert not any(r.fullmatch(f"docker.io/vllm/vllm-openai:latest@{digest}") for r in updater.IMAGE_RULES)


def test_the_release_ships_the_gpu_files_and_settings_by_name(gpu_on):
    files = release.bundle_files()
    assert {"ops/servers/docker-compose.gpu.yml", "ops/servers/gpu/tervor_vllm.py",
            "ops/servers/docker-compose.production.yml"} <= set(files)
    every = release.setting_names(compose=release.GPU)[0]
    assert "TERVOR_GPU_API_KEY" in every and "MANAGED_POSTGRES_HOSTPORT" not in every, "GPU settings only"
    values = {name: f"value-of-{name.lower()}" for name in every} | {"POSTGRES_PASSWORD": "must-not-appear"}
    text = release.settings_text("gpu", values, "t" * 60)
    assert "must-not-appear" not in text and "TERVOR_GPU_BASE=value-of-tervor_gpu_base" in text
    vllm = gpu_on["services"]["tervor-vllm"]["environment"]
    assert vllm["VLLM_API_KEY"] == "placeholder-tervor_gpu_api_key"
    assert "TERVOR_GPU_ADAPTERS" not in vllm, "a new adapter hot-loads; it never restarts vLLM"
    assert "TERVOR_GPU_ADAPTERS" in gpu_on["services"]["tervor-adapters"]["environment"]


def test_litellm_on_a_and_b_reaches_the_gpu_only_through_the_relay():
    services = render(PRODUCTION, "tervor-gpu")["services"]
    relay_service = services["tervor-gpu"]
    assert relay_service["command"] == ["python", "gpu_relay.py"] and not relay_service.get("ports")
    assert relay_service["environment"]["GPU_RELAY_ACCESS_SECRET"] == "placeholder-tervor_gpu_access_client_secret"
    litellm = services["litellm"]["environment"]
    for name in ("TERVOR_GPU_SERVING_ENABLED", "TERVOR_GPU_BASE", "TERVOR_GPU_ADAPTERS", "TERVOR_GPU_API_KEY"):
        assert litellm[name] == f"placeholder-{name.lower()}"
    assert services["tank"]["environment"]["TERVOR_GPU_SERVING_ENABLED"] == "placeholder-tervor_gpu_serving_enabled"
    edge = {name for name, s in services.items() if "edge" in (s.get("networks") or {})}
    assert "tervor-gpu" not in edge, "the relay is not reachable from the tunnel"


# ------------------------------------------------------------------ the vLLM script

def write_artifact(path: Path, marker: str, adapter: bool = True) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / ("adapter_config.json" if adapter else "config.json")).write_text(json.dumps({"r": 16, "marker": marker}))
    (path / "weights.safetensors").write_bytes(marker.encode() * 64)
    (path / ".cache" / "huggingface").mkdir(parents=True, exist_ok=True)
    (path / ".cache" / "huggingface" / "lock").write_text("download tool state, not the artifact")


def digest_of(marker: str, tmp_path: Path, adapter: bool = True) -> str:
    folder = tmp_path / f"digest-{marker}"
    write_artifact(folder, marker, adapter)
    return node.artifact_sha256(folder)


def downloader(markers: dict[str, str], calls: list):
    def download(artifact, revision, target, token):
        calls.append((artifact, revision))
        write_artifact(target, markers[artifact], adapter=artifact != "fixture-org/base")
    return download


def env_for(base: dict, adapters: list[dict], **extra) -> dict:
    return {"TERVOR_GPU_SERVING_ENABLED": "true", "TERVOR_GPU_BASE": json.dumps(base),
            "TERVOR_GPU_ADAPTERS": json.dumps(adapters), "VLLM_API_KEY": "fixture-key", **extra}


def test_tank_and_the_gpu_server_compute_the_same_digest(tmp_path):
    write_artifact(tmp_path / "a", "one")
    assert node.artifact_sha256(tmp_path / "a") == tervor_gpu.artifact_sha256(tmp_path / "a")
    (tmp_path / "a" / ".cache" / "huggingface" / "lock").write_text("changed")
    assert node.artifact_sha256(tmp_path / "a") == digest_of("one", tmp_path), "the download cache is not hashed"
    (tmp_path / "a" / "weights.safetensors").write_bytes(b"tampered")
    assert node.artifact_sha256(tmp_path / "a") != digest_of("one", tmp_path)
    (tmp_path / "link").symlink_to(tmp_path / "a")
    with pytest.raises(ValueError):
        node.artifact_sha256(tmp_path / "link")
    with pytest.raises(ValueError):
        tervor_gpu.artifact_sha256(tmp_path / "link")


def test_serve_arguments_turn_on_prefix_caching_lora_and_batching_and_nothing_else_by_default(tmp_path):
    base = {**BASE, "sha256": "b" * 64}
    args = node.serve_args(env_for(base, []), root=tmp_path)
    assert args[:3] == ["vllm", "serve", str(tmp_path / ("b" * 64))]
    assert {"--enable-prefix-caching", "--enable-lora"} <= set(args)
    pairs = {flag: args[i + 1] for i, flag in enumerate(args[:-1]) if flag.startswith('--')}
    assert pairs["--max-loras"] == "8" and pairs["--max-lora-rank"] == "64" and pairs["--max-num-seqs"] == "64"
    assert pairs["--gpu-memory-utilization"] == "0.9" and pairs["--max-model-len"] == "32768"
    assert pairs["--served-model-name"] == node.BASE_NAME
    assert "--quantization" not in args and "--speculative-config" not in args
    assert "--api-key" not in args and "fixture-key" not in " ".join(args), "the key stays in vLLM's environment"


def test_quantisation_and_speculative_decoding_each_have_their_own_setting(tmp_path):
    base = {**BASE, "sha256": "b" * 64}
    fp8 = node.serve_args(env_for(base, [], TERVOR_GPU_QUANTIZATION="fp8"), root=tmp_path)
    assert fp8[fp8.index("--quantization") + 1] == "fp8"
    ngram = node.serve_args(env_for(base, [], TERVOR_GPU_SPECULATIVE="ngram", TERVOR_GPU_SPECULATIVE_TOKENS="3"),
                            root=tmp_path)
    assert json.loads(ngram[ngram.index("--speculative-config") + 1]) == {
        "method": "ngram", "num_speculative_tokens": 3, "prompt_lookup_max": 4}
    with pytest.raises(node.Refused, match="no draft is pinned"):
        node.serve_args(env_for(base, [], TERVOR_GPU_SPECULATIVE="draft"), root=tmp_path)
    draft = {"artifact": "fixture-org/draft", "revision": "2" * 40, "sha256": "d" * 64}
    spec = node.serve_args(env_for(base, [], TERVOR_GPU_SPECULATIVE="draft", TERVOR_GPU_DRAFT=json.dumps(draft)),
                           root=tmp_path)
    assert json.loads(spec[spec.index("--speculative-config") + 1])["model"] == str(tmp_path / ("d" * 64))
    for name, value in (("TERVOR_GPU_QUANTIZATION", "int3"), ("TERVOR_GPU_SPECULATIVE", "eagle-ish"),
                        ("TERVOR_GPU_MEMORY_UTILIZATION", "0.99"), ("TERVOR_GPU_MAX_LORA_RANK", "48"),
                        ("TERVOR_GPU_MAX_NUM_SEQS", "many")):
        with pytest.raises(node.Refused, match=name):
            node.serve_args(env_for(base, [], **{name: value}), root=tmp_path)


def test_disabled_serving_starts_nothing(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(node, "ROOT", tmp_path)
    monkeypatch.setattr(node.os, "execvpe", lambda *a: calls.append(a))
    for command, code in (("fetch", 0), ("serve", 1), ("adapters", 1)):
        assert node.main([command], env={"TERVOR_GPU_BASE": json.dumps(BASE)}) == code
    assert calls == [] and list(tmp_path.iterdir()) == []
    assert "nothing is served" in capsys.readouterr().out


def test_serve_refuses_a_base_that_does_not_match_its_pin_and_never_execs(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(node, "ROOT", tmp_path)
    monkeypatch.setattr(node.os, "execvpe", lambda *a: calls.append(a))
    good = digest_of("base", tmp_path, adapter=False)
    base = {**BASE, "sha256": good}
    write_artifact(tmp_path / good, "not-the-base", adapter=False)
    assert node.main(["serve"], env=env_for(base, [])) == 1 and calls == []
    write_artifact(tmp_path / good, "base", adapter=False)
    assert node.main(["serve"], env=env_for(base, [], VLLM_API_KEY="")) == 1 and calls == [], "no key, no vLLM"
    assert node.main(["serve"], env=env_for(base, [])) == 0
    assert calls and calls[0][1][:3] == ["vllm", "serve", str(tmp_path / good)]
    assert calls[0][2]["VLLM_ALLOW_RUNTIME_LORA_UPDATING"] == "True" and calls[0][2]["HF_HUB_OFFLINE"] == "1"


def test_fetch_keeps_only_a_download_whose_digest_is_the_pin(tmp_path):
    calls = []
    good = digest_of("base", tmp_path, adapter=False)
    root = tmp_path / "artifacts"
    download = downloader({"fixture-org/base": "base"}, calls)
    path = node.fetch(root, {**BASE, "sha256": good}, "the base", download=download)
    assert path == root / good and node.artifact_sha256(path) == good
    assert calls == [("fixture-org/base", "1" * 40)], "downloaded once, at the pinned revision"
    node.fetch(root, {**BASE, "sha256": good}, "the base", download=download)
    assert len(calls) == 1, "a matching copy is not downloaded again"
    with pytest.raises(node.Refused, match="not its pin; deleted"):
        node.fetch(root, {**BASE, "sha256": "0" * 64}, "the base", download=download)
    assert not (root / ("0" * 64)).exists() and not list(root.glob(".partial-*"))


def test_adapters_hot_load_and_unload_with_the_digest_checked_before_each_load(tmp_path):
    vllm = FakeVllm(tmp_path / "artifacts")
    try:
        markers = {"fixture-org/zenas": "zenas", "fixture-org/base": "base", "fixture-org/tiger": "tiger"}
        base = {**BASE, "sha256": digest_of("base", tmp_path, adapter=False)}
        zenas = {"model": MODEL, "tenant_id": "t", "artifact": "fixture-org/zenas", "revision": "3" * 40,
                 "sha256": digest_of("zenas", tmp_path)}
        tiger = {"model": "tervor-lite-1.0-tiger-20261107", "tenant_id": "t", "artifact": "fixture-org/tiger",
                 "revision": "4" * 40, "sha256": digest_of("tiger", tmp_path)}
        calls, root = [], tmp_path / "artifacts"
        client = node.Vllm(vllm.url, "fixture-key")
        manager = node.Manager(client, root, node.adapters_of(env_for(base, [zenas, tiger])),
                               download=downloader(markers, calls))
        status = manager.reconcile()
        assert status["ready"] and status["loaded"] == sorted([MODEL, tiger["model"]])
        assert vllm.adapters[MODEL] == str(root / zenas["sha256"])
        with pytest.raises(OSError):
            client.load("outside", tmp_path / "digest-zenas")  # the fake, like vLLM here, loads only from /artifacts
        # A new release drops one pin: it is unloaded, the other stays loaded and is not reloaded.
        loads = [c for c in vllm.calls if c[1] == "/v1/load_lora_adapter"]
        manager.adapters = node.adapters_of(env_for(base, [zenas]))
        assert manager.reconcile()["loaded"] == [MODEL]
        assert [c for c in vllm.calls if c[1] == "/v1/load_lora_adapter"] == loads
        assert ("POST", "/v1/unload_lora_adapter", {"lora_name": tiger["model"]}) in vllm.calls
        # A pin whose artifact does not hash to it is never loaded, and the server is not ready.
        bad = {**tiger, "sha256": "9" * 64}
        manager.adapters = node.adapters_of(env_for(base, [zenas, bad]))
        status = manager.reconcile()
        assert not status["ready"] and status["refused"][0]["model"] == tiger["model"]
        assert tiger["model"] not in vllm.adapters
        # Tampered on disk after a good download: checked again right before the load.
        manager.adapters = node.adapters_of(env_for(base, [zenas, tiger]))
        (root / tiger["sha256"]).mkdir(parents=True, exist_ok=True)
        real_fetch = node.fetch
        def tamper(root_, pin, label, **kw):
            path = real_fetch(root_, pin, label, **kw)
            (path / "weights.safetensors").write_bytes(b"swapped after the check")
            return path
        node.fetch = tamper
        try:
            assert not manager.reconcile()["ready"] and tiger["model"] not in vllm.adapters
        finally:
            node.fetch = real_fetch
    finally:
        vllm.close()


def test_adapter_settings_are_refused_when_malformed():
    base = {**BASE, "sha256": "b" * 64}
    good = {"model": MODEL, "tenant_id": "t", "artifact": "o/n", "revision": "3" * 40, "sha256": "c" * 64}
    for bad in ([{**good, "model": "gpt-4o"}], [good, good], [{**good, "sha256": "b" * 64}],
                [{**good, "artifact": "../etc"}], [{**good, "revision": "main"}], [{**good, "extra": 1}]):
        with pytest.raises(node.Refused):
            node.adapters_of(env_for(base, bad))
    with pytest.raises(node.Refused):
        node.base_of({"TERVOR_GPU_BASE": "not json"})


# ------------------------------------------------------------------ health and relay

def test_gpu_health_is_ok_idle_and_only_ready_when_every_adapter_is_loaded():
    sha = "a" * 40
    assert health.report({"RELEASE_SHA": sha}) == {"ok": True, "sha": sha, "serving": False}
    on = {"RELEASE_SHA": sha, "TERVOR_GPU_SERVING_ENABLED": "true"}
    assert health.report(on, status=lambda url: {"ready": True, "loaded": ["x"]})["ok"] is True
    assert health.report(on, status=lambda url: {"ready": False, "loaded": []})["ok"] is False
    def down(url):
        raise OSError("refused")
    assert health.report(on, status=down) == {"ok": False, "sha": sha, "serving": True, "loaded": 0}


def test_relay_adds_the_access_headers_and_relays_only_serving_paths():
    async def scenario():
        seen = []

        async def upstream(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            length = int(next(l.split(b":")[1] for l in head.split(b"\r\n") if l.lower().startswith(b"content-length")))
            seen.append(head + await reader.readexactly(length))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: keep-alive\r\n"
                         b"Content-Length: 11\r\n\r\n{\"ok\":true}")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(upstream, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        gateway = relay.Relay("tervor-gpu.example.com", "client-id", "client-secret",
                              opener=lambda: asyncio.open_connection("127.0.0.1", port))
        front = await asyncio.start_server(gateway.handle, "127.0.0.1", 0)
        front_port = front.sockets[0].getsockname()[1]

        async def ask(raw: bytes) -> bytes:
            reader, writer = await asyncio.open_connection("127.0.0.1", front_port)
            writer.write(raw)
            await writer.drain()
            out = await reader.read()
            writer.close()
            return out

        body = b'{"model":"m"}'
        answer = await ask(b"POST /v1/chat/completions HTTP/1.1\r\nHost: tervor-gpu:8000\r\n"
                           b"Authorization: Bearer k\r\nCF-Access-Client-Secret: dummy-forged\r\nConnection: keep-alive\r\n"
                           b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        assert answer.startswith(b"HTTP/1.1 200 OK") and answer.endswith(b'{"ok":true}')
        assert b"Connection: close" in answer and b"keep-alive" not in answer
        sent = seen[0]
        assert b"Host: tervor-gpu.example.com" in sent and b"CF-Access-Client-Id: client-id" in sent
        assert sent.count(b"CF-Access-Client-Secret") == 1 and b"dummy-forged" not in sent
        assert b"Authorization: Bearer k" in sent and sent.endswith(body)
        for raw in (b"POST /v1/load_lora_adapter HTTP/1.1\r\nContent-Length: 2\r\n\r\n{}",
                    b"GET /metrics HTTP/1.1\r\n\r\n"):
            assert (await ask(raw)).startswith(b"HTTP/1.1 404"), raw
        assert (await ask(b"POST /v1/completions HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n")).startswith(
            b"HTTP/1.1 411")
        assert len(seen) == 1, "nothing else reached the GPU server"
        front.close()
        server.close()

    asyncio.run(scenario())


def test_relay_refuses_to_start_without_its_settings():
    with pytest.raises(SystemExit, match="TERVOR_GPU_HOST"):
        relay.settings({"GPU_RELAY_HOST": "", "GPU_RELAY_ACCESS_ID": "x", "GPU_RELAY_ACCESS_SECRET": "y"})
    with pytest.raises(SystemExit, match="TERVOR_GPU_ACCESS_CLIENT_ID") as stopped:
        relay.settings({"GPU_RELAY_HOST": "tervor-gpu.tervory.com", "GPU_RELAY_ACCESS_SECRET": "secret-value"})
    assert "secret-value" not in str(stopped.value)


# ------------------------------------------------------------------ release, updater, Cloudflare

def fake_age(args, input=None, capture_output=True):
    out = Path(args[args.index("--output") + 1])
    out.write_bytes(b"encrypted\n" + input)
    return subprocess.CompletedProcess(args, 0, b"", b"")


def test_a_release_with_the_gpu_verifies_on_the_gpu_server_with_its_own_compose(tmp_path):
    key = tmp_path / "release-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    sha, digest = "c" * 40, "sha256:" + "d" * 64
    images = {"IMAGE_VLLM": f"{release.VLLM_REPO}:v0.11.0@{digest}"}
    recipients = {"a": "age1" + "q" * 58, "b": "age1" + "p" * 58, "gpu": "age1" + "g" * 58}
    out = tmp_path / "bundle"
    manifest = release.write_bundle(out, sha, images, {"a": "A=1\n", "b": "B=2\n", "gpu": "G=3\n"},
                                    recipients=recipients, run=fake_age,
                                    profiles=release.profiles_for({"TERVOR_GPU_SERVING_ENABLED": "true", "ZA_ON_SERVERS": "false"},
                                                                  release.ALL_ROLES))
    release.sign(out, key.read_text())
    assert "settings.gpu.age" in manifest["files"] and manifest["profiles"]["gpu"] == ["tervor-gpu"]
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "release-signers").write_text(
        f'tervory-release namespaces="tervory-release" {key.with_suffix(".pub").read_text().strip()}\n')
    server = updater.Updater(updater.Paths(etc=etc, state_dir=tmp_path / "s", run_dir=tmp_path / "r"),
                             updater.Runner(), role="gpu", release_repo=release.RELEASE_REPO)
    assert server.compose_file == "files/ops/servers/docker-compose.gpu.yml"
    assert server.verify(out)["images"] == images
    # Without the GPU in the release, the GPU server refuses it rather than guess.
    plain = tmp_path / "plain"
    release.write_bundle(plain, sha, {}, {"a": "A=1\n", "b": "B=2\n"}, recipients=recipients, run=fake_age)
    release.sign(plain, key.read_text())
    with pytest.raises(updater.ReleaseError, match="no settings for server gpu"):
        server.verify(plain)
    with pytest.raises(updater.ReleaseError, match="a, b or gpu"):
        updater.Updater(updater.Paths(), updater.Runner(), role="c", release_repo=release.RELEASE_REPO)


def test_promote_on_the_gpu_server_waits_for_its_health_and_rolls_back_the_tag():
    live = f"{release.RELEASE_REPO}:server-gpu"
    old, new, sha = "sha256:" + "1" * 64, "sha256:" + "2" * 64, "3" * 40

    class Registry:
        tags = {live: old}

        def digest(self, ref):
            return ref.split("@", 1)[1] if "@" in ref else self.tags.get(ref, "")

        def tag(self, source, target):
            self.tags[target] = source.split("@", 1)[1]

    clock = {"t": 0.0}
    registry = Registry()
    ok = release.promote("gpu", new, sha, registry, probe=lambda: release.Health(True, "other"), timeout_s=60,
                         sleep=lambda s: clock.__setitem__("t", clock["t"] + s), clock=lambda: clock["t"])
    assert not ok and registry.tags[live] == old
    assert release.health_url("gpu", "tervory.com") == "https://health-gpu.tervory.com/health"


def test_cloudflare_gpu_plan_routes_health_and_serving_paths_behind_access_only():
    rules = cf_setup.ingress("gpu", "tervory.com")
    assert rules[-1] == {"service": "http_status:404"}
    served = {r["hostname"]: r for r in rules if "hostname" in r}
    assert served["health-gpu.tervory.com"]["service"] == "http://gpu-health:8081"
    vllm = served["tervor-gpu.tervory.com"]
    assert vllm["service"] == "http://tervor-vllm:8000"
    assert vllm["path"] == cf_setup.GPU_PATHS and re.match(vllm["path"], "/v1/models")
    assert not re.match(vllm["path"], "/v1/load_lora_adapter")
    assert not re.match(vllm["path"], "/v1/unload_lora_adapter") and not re.match(vllm["path"], "/metrics")
    assert cf_setup.ACCESS_POLICY["include"] == [{"any_valid_service_token": {}}]
    assert cf_setup.ACCESS_POLICY["decision"] == "non_identity"
    test_cloudflare = _load("test_servers_cloudflare_fake", ROOT / "tests/test_servers_cloudflare.py")
    fake = test_cloudflare.FakeCloudflare()
    without = cf_setup.Plan(fake, "acc", "zone", "tervory.com", apply=False).run()
    assert not any("gpu" in change for change in without), "no GPU server unless TERVOR_GPU_SERVER is true"
    fake = test_cloudflare.FakeCloudflare()
    changes = cf_setup.Plan(fake, "acc", "zone", "tervory.com", apply=True, gpu=True,
                            tank_token_id=test_cloudflare.TOKEN_ID).run()
    assert "create tunnel tervory-server-gpu" in changes
    assert "create Access application tervor-gpu.tervory.com" in changes
    assert "create Access policy of tervory-gpu" in changes
    pools = fake.items.get("/accounts/acc/load_balancers/pools", [])
    assert all("gpu" not in p["name"] for p in pools), "the GPU server is in no load balancer"
    again = cf_setup.Plan(fake, "acc", "zone", "tervory.com", apply=True, gpu=True,
                            tank_token_id=test_cloudflare.TOKEN_ID).run()
    assert again == [], "a second run changes nothing"


def test_hub_download_takes_every_file_at_the_pinned_commit_and_refuses_odd_names(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    revision = "5" * 40
    listing = {"sha": revision, "siblings": [{"rfilename": "adapter_config.json"},
                                             {"rfilename": "nested/weights.safetensors"}]}
    seen = []

    class Hub(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path == f"/api/models/o/n/revision/{revision}":
                body = json.dumps(listing).encode()
            elif self.path.startswith(f"/o/n/resolve/{revision}/"):
                body = self.path.rsplit("/", 1)[1].encode() * 8
            else:
                body = b""
            self.send_response(200 if body else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(node, "HUB", f"http://127.0.0.1:{server.server_address[1]}")
    try:
        node.hf_download("o/n", revision, tmp_path / "a", "read-token-dummy")
        assert (tmp_path / "a/nested/weights.safetensors").read_bytes() == b"weights.safetensors" * 8
        assert all(auth == "Bearer read-token-dummy" for _, auth in seen)
        assert {path for path, _ in seen} == {f"/api/models/o/n/revision/{revision}",
                                              f"/o/n/resolve/{revision}/adapter_config.json",
                                              f"/o/n/resolve/{revision}/nested/weights.safetensors"}
        listing["siblings"] = [{"rfilename": "../escape"}]
        with pytest.raises(node.Refused, match="plain relative path"):
            node.hf_download("o/n", revision, tmp_path / "b", "")
        assert not (tmp_path / "escape").exists()
        listing["sha"] = "6" * 40
        with pytest.raises(node.Refused, match="pinned revision"):
            node.hf_download("o/n", revision, tmp_path / "c", "")
    finally:
        server.shutdown()
        server.server_close()


def test_a_multimodal_base_is_served_text_only(tmp_path):
    """Qwen3.8-27B (qwen3_5) carries a vision tower; Tervor serves it with no image or video input."""
    base = {**BASE, "sha256": "b" * 64}
    folder = tmp_path / ("b" * 64)
    folder.mkdir()
    (folder / "config.json").write_text(json.dumps({"model_type": "qwen3_5", "architectures": [
        "Qwen3_5ForConditionalGeneration"], "text_config": {"model_type": "qwen3_5_text"}, "vision_config": {"depth": 1}}))
    args = node.serve_args(env_for(base, []), root=tmp_path)
    assert json.loads(args[args.index("--limit-mm-per-prompt") + 1]) == {"image": 0, "video": 0}
    (folder / "config.json").write_text(json.dumps({"model_type": "qwen3_next"}))
    assert "--limit-mm-per-prompt" not in node.serve_args(env_for(base, []), root=tmp_path)

