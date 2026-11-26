#!/usr/bin/env python3
"""Tervor serving on the GPU server: one pinned base, many pinned LoRA adapters (vLLM).

Runs inside the official vLLM image (its python3), mounted read-only from the signed release. Nothing here picks a model: the base, the optional draft
and every adapter come from the registry pins (tank/tervor_gpu.py prints the settings), and
each is checked against its sha256 before vLLM is allowed to load it.

  fetch      (one-shot) download the base and the draft at their pinned revisions, check
             their sha256, keep them in /artifacts/<sha256>; a mismatch is deleted and fails
  serve      check the base (and draft) again, then exec `vllm serve` with prefix caching,
             multi-LoRA, continuous batching limits, optional quantisation and optional
             speculative decoding, each from its own setting
  adapters   keep vLLM's loaded adapters equal to TERVOR_GPU_ADAPTERS: download, check the
             sha256, hot-load; unload what is no longer pinned. GET /status on 8081
  digest P   print the sha256 of an artifact file or folder (the same digest the pins use)

Off unless TERVOR_GPU_SERVING_ENABLED is true. Settings, by name: TERVOR_GPU_BASE,
TERVOR_GPU_DRAFT, TERVOR_GPU_ADAPTERS, TERVOR_GPU_HF_TOKEN (read-only Hugging Face token),
VLLM_API_KEY (vLLM's own bearer key, from TERVOR_GPU_API_KEY), TERVOR_GPU_MEMORY_UTILIZATION,
TERVOR_GPU_MAX_MODEL_LEN, TERVOR_GPU_MAX_NUM_SEQS, TERVOR_GPU_MAX_LORAS,
TERVOR_GPU_MAX_LORA_RANK, TERVOR_GPU_QUANTIZATION, TERVOR_GPU_SPECULATIVE,
TERVOR_GPU_SPECULATIVE_TOKENS. Standard library only: artifacts are files downloaded from the
Hugging Face Hub at their pinned commit; this script makes no model call (vLLM serves, behind
LiteLLM and Tank).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

ROOT = Path("/artifacts")
BASE_NAME = "tervor-base"
ARTIFACT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*\Z")
REVISION = re.compile(r"[a-f0-9]{40}\Z")
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
MODEL = re.compile(r"tervor-(?:lite|core|max|code)-(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-[a-z][a-z0-9_]{0,39}-[0-9]{8}\Z")
QUANTIZATION = ("", "fp8", "awq", "awq_marlin", "gptq", "gptq_marlin", "compressed-tensors", "bitsandbytes")
LORA_RANKS = (8, 16, 32, 64, 128, 256)


class Refused(RuntimeError):
    """A setting or an artifact that must not be served. The message never holds a value."""


def log(message: str) -> None:
    print(f"[tervor-gpu] {message}", flush=True)


def enabled(env=os.environ) -> bool:
    return env.get("TERVOR_GPU_SERVING_ENABLED") == "true"


# ------------------------------------------------------------------ settings

def pinned(value, keys: tuple[str, ...], what: str) -> dict:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise Refused(f"{what} must have exactly the fields {', '.join(keys)}")
    if not ARTIFACT.fullmatch(str(value["artifact"])) or ".." in str(value["artifact"]).split("/"):
        raise Refused(f"{what}: artifact must be ORG/NAME")
    if not REVISION.fullmatch(str(value["revision"])):
        raise Refused(f"{what}: revision must be a full 40-character commit")
    if not SHA256.fullmatch(str(value["sha256"])):
        raise Refused(f"{what}: sha256 must be 64 lowercase hex characters")
    return value


def _json(env, name: str, empty: str):
    try:
        return json.loads(env.get(name) or empty)
    except ValueError:
        raise Refused(f"{name} is not JSON") from None


def base_of(env=os.environ) -> dict:
    return pinned(_json(env, "TERVOR_GPU_BASE", "null"), ("artifact", "revision", "sha256"), "TERVOR_GPU_BASE")


def draft_of(env=os.environ) -> dict | None:
    value = _json(env, "TERVOR_GPU_DRAFT", "{}")
    if value == {}:
        return None
    return pinned(value, ("artifact", "revision", "sha256"), "TERVOR_GPU_DRAFT")


def adapters_of(env=os.environ) -> list[dict]:
    base = base_of(env)
    value = _json(env, "TERVOR_GPU_ADAPTERS", "[]")
    if not isinstance(value, list):
        raise Refused("TERVOR_GPU_ADAPTERS must be a list")
    out, seen = [], set()
    for item in value:
        pinned(item, ("model", "tenant_id", "artifact", "revision", "sha256"), "an adapter")
        if not MODEL.fullmatch(str(item["model"])):
            raise Refused("an adapter has a model id that is not a Tervor id")
        if item["model"] in seen:
            raise Refused(f"adapter {item['model']} is listed twice")
        if item["sha256"] == base["sha256"]:
            raise Refused(f"adapter {item['model']} has the base digest")
        seen.add(item["model"])
        out.append(item)
    return out


def _number(env, name: str, default: str, low: float, high: float, kind=int):
    raw = (env.get(name) or default).strip()
    try:
        value = kind(raw)
    except ValueError:
        raise Refused(f"{name} must be a number") from None
    if not low <= value <= high:
        raise Refused(f"{name} must be from {low} to {high}")
    return value


# ------------------------------------------------------------------ digests

def _file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def artifact_sha256(path: Path) -> str:
    """Same function as tank/tervor_gpu.py artifact_sha256 (tests compare them)."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Artifacts cannot be links")
    if path.is_file():
        return _file_sha(path)
    lines = []
    for item in sorted(path.rglob("*"), key=lambda p: p.relative_to(path).as_posix()):
        rel = item.relative_to(path).as_posix()
        if rel == ".cache" or rel.startswith(".cache/"):
            continue
        if item.is_symlink():
            raise ValueError("Artifacts cannot hold links")
        if item.is_file():
            lines.append(f"{rel}\0{_file_sha(item)}\n")
    if not lines:
        raise ValueError("Artifact folder is empty")
    return hashlib.sha256("".join(lines).encode()).hexdigest()


HUB = "https://huggingface.co"


def hf_download(artifact: str, revision: str, target: Path, token: str) -> None:
    """Every file of the repository at exactly this commit (the Hub's file API, stdlib only)."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(f"{HUB}/api/models/{artifact}/revision/{revision}", headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        info = json.loads(response.read(16 << 20))
    if info.get("sha") != revision:
        raise Refused(f"{artifact} did not answer for the pinned revision")
    for item in info.get("siblings") or []:
        name = str(item.get("rfilename", ""))
        parts = name.split("/")
        if not name or name.startswith("/") or any(part in ("", ".", "..") for part in parts):
            raise Refused(f"{artifact} lists a file name that is not a plain relative path")
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"{HUB}/{artifact}/resolve/{revision}/{urllib.parse.quote(name)}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=600) as response, \
                dest.open("wb") as stream:
            shutil.copyfileobj(response, stream, 1 << 20)


def verified(root: Path, pin: dict, label: str) -> Path:
    """The local copy of a pin, only when its digest matches; never downloads."""
    path = root / pin["sha256"]
    try:
        ok = path.is_dir() and artifact_sha256(path) == pin["sha256"]
    except ValueError:
        ok = False
    if not ok:
        raise Refused(f"{label} does not match its pinned sha256")
    return path


def fetch(root: Path, pin: dict, label: str, *, download: Callable = hf_download, token: str = "") -> Path:
    """Download a pin at its revision; keep it only if its digest is the pinned one."""
    path = root / pin["sha256"]
    if path.is_dir():
        try:
            if artifact_sha256(path) == pin["sha256"]:
                return path
        except ValueError:
            pass
        log(f"{label}: the copy on disk does not match its pin; downloading again")
        shutil.rmtree(path)
    staging = root / f".partial-{pin['sha256']}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        download(pin["artifact"], pin["revision"], staging, token)
        found = artifact_sha256(staging)
    except Exception as error:
        shutil.rmtree(staging, ignore_errors=True)
        if isinstance(error, Refused):
            raise
        raise Refused(f"{label} could not be downloaded ({type(error).__name__})") from None
    if found != pin["sha256"]:
        shutil.rmtree(staging, ignore_errors=True)
        raise Refused(f"{label} downloaded with sha256 {found}, not its pin; deleted, not loaded")
    staging.replace(path)
    return path


# ------------------------------------------------------------------ vLLM command line

def serve_args(env, root: Path | None = None) -> list[str]:
    """`vllm serve` for the pinned base. Every number and choice comes from a checked setting."""
    root = ROOT if root is None else root
    base = base_of(env)
    args = ["vllm", "serve", str(root / base["sha256"]), "--served-model-name", BASE_NAME,
            "--host", "0.0.0.0", "--port", "8000",
            # C6: reuse the computed prompt prefix across requests.
            "--enable-prefix-caching",
            # I5: one base, many adapters, hot-loaded at run time (tervor-adapters).
            "--enable-lora",
            "--max-loras", str(_number(env, "TERVOR_GPU_MAX_LORAS", "8", 1, 64)),
            "--max-lora-rank", str(_lora_rank(env)),
            # I4: continuous batching is vLLM's scheduler; these bound how much shares one pass.
            "--max-num-seqs", str(_number(env, "TERVOR_GPU_MAX_NUM_SEQS", "64", 1, 1024)),
            "--max-model-len", str(_number(env, "TERVOR_GPU_MAX_MODEL_LEN", "32768", 1024, 262144)),
            # The GPU memory cap of this container.
            "--gpu-memory-utilization", str(_number(env, "TERVOR_GPU_MEMORY_UTILIZATION", "0.90", 0.5, 0.95, float))]
    quantization = (env.get("TERVOR_GPU_QUANTIZATION") or "").strip()
    if quantization not in QUANTIZATION:
        raise Refused(f"TERVOR_GPU_QUANTIZATION must be one of: {', '.join(q or '(empty)' for q in QUANTIZATION)}")
    if quantization:  # I3
        args += ["--quantization", quantization]
    if multimodal(root / base["sha256"]):
        # Tervor trains and serves a multimodal base (Qwen3.8-27B, qwen3_5) as text only:
        # no image or video input is accepted, so vLLM does not run the vision encoder.
        args += ["--limit-mm-per-prompt", json.dumps({"image": 0, "video": 0}, sort_keys=True)]
    speculative = (env.get("TERVOR_GPU_SPECULATIVE") or "off").strip()
    tokens = _number(env, "TERVOR_GPU_SPECULATIVE_TOKENS", "4", 1, 10)
    if speculative == "ngram":  # I6 without a second model
        args += ["--speculative-config", json.dumps(
            {"method": "ngram", "num_speculative_tokens": tokens, "prompt_lookup_max": 4}, sort_keys=True)]
    elif speculative == "draft":  # I6 with the founder's pinned draft model
        draft = draft_of(env)
        if draft is None:
            raise Refused("TERVOR_GPU_SPECULATIVE is draft but no draft is pinned (TERVOR_GPU_DRAFT)")
        args += ["--speculative-config", json.dumps(
            {"model": str(root / draft["sha256"]), "num_speculative_tokens": tokens}, sort_keys=True)]
    elif speculative != "off":
        raise Refused("TERVOR_GPU_SPECULATIVE must be off, ngram or draft")
    return args


TEXT_ONLY = ("qwen3_5",)


def multimodal(path: Path) -> bool:
    """The pinned base's own config.json says it carries a vision tower."""
    config = path / "config.json"
    if not config.is_file() or config.is_symlink():
        return False
    value = json.loads(config.read_text())
    return value.get("model_type") in TEXT_ONLY or "vision_config" in value


def _lora_rank(env) -> int:
    rank = _number(env, "TERVOR_GPU_MAX_LORA_RANK", "64", 8, 256)
    if rank not in LORA_RANKS:
        raise Refused(f"TERVOR_GPU_MAX_LORA_RANK must be one of {', '.join(map(str, LORA_RANKS))}")
    return rank


# ------------------------------------------------------------------ adapters

class Vllm:
    """The few calls the adapter manager makes to vLLM's OpenAI-compatible server."""

    def __init__(self, url: str, key: str) -> None:
        self.url, self.key = url.rstrip("/"), key

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data=data, method=method,
                                         headers={"Authorization": f"Bearer {self.key}",
                                                  "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read()
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            return {}

    def loaded(self) -> set[str]:
        return {m["id"] for m in self._call("GET", "/v1/models").get("data", []) if m.get("id") != BASE_NAME}

    def load(self, name: str, path: Path) -> None:
        self._call("POST", "/v1/load_lora_adapter", {"lora_name": name, "lora_path": str(path)})

    def unload(self, name: str) -> None:
        self._call("POST", "/v1/unload_lora_adapter", {"lora_name": name})


class Manager:
    def __init__(self, vllm, root: Path, adapters: list[dict], *, download: Callable = hf_download,
                 token: str = "") -> None:
        self.vllm, self.root, self.adapters, self.download, self.token = vllm, root, adapters, download, token
        self.status = {"ready": False, "loaded": [], "refused": [], "error": "not reconciled yet"}

    def reconcile(self) -> dict:
        try:
            current = self.vllm.loaded()
        except (OSError, ValueError) as error:
            self.status = {**self.status, "ready": False, "error": f"vLLM is not answering ({type(error).__name__})"}
            return self.status
        wanted = {a["model"]: a for a in self.adapters}
        refused = []
        for name in sorted(current - set(wanted)):
            try:
                self.vllm.unload(name)
                log(f"unloaded {name}: no longer pinned")
            except (OSError, ValueError) as error:
                refused.append({"model": name, "reason": f"vLLM did not unload it ({type(error).__name__})"})
        for name, pin in sorted(wanted.items()):
            if name in current:
                continue
            try:
                path = fetch(self.root, pin, f"adapter {name}", download=self.download, token=self.token)
                # Checked again right before the load: what vLLM reads is what was pinned.
                path = verified(self.root, pin, f"adapter {name}")
                self.vllm.load(name, path)
                log(f"loaded {name}")
            except Refused as error:
                refused.append({"model": name, "reason": str(error)})
                log(str(error))
            except (OSError, ValueError) as error:
                refused.append({"model": name, "reason": f"vLLM refused the load ({type(error).__name__})"})
        try:
            loaded = sorted(self.vllm.loaded())
        except (OSError, ValueError):
            loaded = []
        self.status = {"ready": not refused and set(loaded) == set(wanted), "loaded": loaded,
                       "refused": refused, "error": ""}
        return self.status


def status_server(manager: Manager, port: int = 8081) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/live":
                body, code = b'{"ok":true}', 200
            elif self.path == "/status":
                body, code = json.dumps(manager.status, sort_keys=True).encode(), 200
            else:
                body, code = b"{}", 404
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ------------------------------------------------------------------ commands

def main(argv: list[str] | None = None, env=os.environ) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else ""
    if command == "digest" and len(argv) == 2:
        print(artifact_sha256(Path(argv[1])))
        return 0
    if command not in ("fetch", "serve", "adapters"):
        print(__doc__)
        return 2
    if not enabled(env):
        # The compose profile keeps these services from starting at all; this is the second lock.
        log("TERVOR_GPU_SERVING_ENABLED is not true: nothing is served")
        return 0 if command == "fetch" else 1
    try:
        token = env.get("TERVOR_GPU_HF_TOKEN", "")
        if command == "fetch":
            ROOT.mkdir(parents=True, exist_ok=True)
            fetch(ROOT, base_of(env), "the base", token=token)
            if (draft := draft_of(env)) is not None:
                fetch(ROOT, draft, "the draft", token=token)
            log("base and draft match their pins")
            return 0
        if command == "serve":
            if not env.get("VLLM_API_KEY"):
                raise Refused("TERVOR_GPU_API_KEY is not set: vLLM would serve without a key")
            args = serve_args(env)
            verified(ROOT, base_of(env), "the base")
            if (env.get("TERVOR_GPU_SPECULATIVE") or "off").strip() == "draft":
                verified(ROOT, draft_of(env), "the draft")
            log("base matches its pin; starting vLLM")
            os.execvpe(args[0], args, {**env, "VLLM_ALLOW_RUNTIME_LORA_UPDATING": "True", "VLLM_NO_USAGE_STATS": "1",
                                       "DO_NOT_TRACK": "1", "HF_HUB_OFFLINE": "1"})
            return 0  # not reached: vLLM replaces this process
        manager = Manager(Vllm(env.get("TERVOR_VLLM_URL", "http://tervor-vllm:8000"), env.get("VLLM_API_KEY", "")),
                          ROOT, adapters_of(env), token=token)
        status_server(manager)
        while True:
            manager.reconcile()
            time.sleep(30)
    except Refused as error:
        log(f"refused: {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
