"""Tank's model boundary, code-first entry point, and audited exceptions.

Keep these literal paths: CI's room selector includes tests that reference the
changed room: agents/base, agents/tiger, agents/market_lab, agents/radix,
agents/rig, agents/tisan, agents/zenas. Shared/worker/Ghost changes run full CI.
This is a static tripwire, not a substitute for runtime egress restrictions.
"""
from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".html", ".htm", ".vue", ".svelte", ".sh", ".yaml", ".yml", ".json", ".toml"}
PROVIDER_MODULES = {"openai", "anthropic", "litellm", "cohere", "groq", "mistralai", "google.generativeai", "google.genai", "huggingface_hub"}
PROVIDER_PACKAGES = PROVIDER_MODULES | {
    "@anthropic-ai/sdk", "@google/genai", "@google/generative-ai", "@huggingface/inference",
    "@mistralai/mistralai", "groq-sdk", "@ai-sdk/openai", "@ai-sdk/anthropic", "@ai-sdk/google",
}
PROVIDER_HOST = re.compile(
    r"(?:^|\.)(?:openai\.com|anthropic\.com|openrouter\.ai|deepseek\.com|mistral\.ai|x\.ai|"
    r"perplexity\.ai|groq\.com|cohere\.(?:ai|com)|generativelanguage\.googleapis\.com|"
    r"aiplatform\.googleapis\.com|router\.huggingface\.co|api-inference\.huggingface\.co|"
    r"search\.brave\.com|tavily\.com|firecrawl\.dev|serpapi\.com|serper\.dev|api\.context\.dev)$"
)
KEY = re.compile(r"^(?:OPENAI|ANTHROPIC|OPENROUTER|DEEPSEEK|GEMINI|GOOGLE|XAI|MISTRAL|MOONSHOT|GROQ|COHERE|PERPLEXITY|BRAVE|CONTEXT_DEV)_API_KEY$|^HF_(?:TOKEN|INFERENCE_TOKEN|JOBS_TOKEN)$|^LITELLM_(?:URL|MASTER_KEY)$")
TOKENS = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`')


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str
    evidence: str

    @property
    def identity(self) -> tuple[str, str, str]:
        return self.path, self.kind, hashlib.sha256(self.evidence.encode()).hexdigest()[:16]


def sensitive_literal(value: str) -> bool:
    from urllib.parse import urlsplit
    if re.search(r"/(?:v1/)?(?:chat/completions|completions|embeddings|responses)(?:$|[/?])", value):
        return True
    if value.startswith(("http://", "https://")):
        try:
            host = urlsplit(value).hostname or ""
        except ValueError:
            return False  # Malformed-URL fixtures cannot name a destination.
        return bool(PROVIDER_HOST.search(host) or host == "litellm" or host.endswith("-brain"))
    return False


def python_evidence(node: ast.AST) -> str:
    """Canonical syntax, independent of ast.dump defaults and source location.

    Python 3.13 stopped displaying some empty fields in ast.dump. Encode AST
    fields ourselves, sorting names and omitting absent/empty optional fields.
    Keep every nonempty field, including call arguments, keywords and literals.
    ast.iter_fields excludes line/column attributes and the parser's filename.
    """
    def encode(value: object) -> object:
        if isinstance(value, ast.AST):
            return {"node": type(value).__name__, "fields": {
                name: encode(item) for name, item in ast.iter_fields(value)
                if item is not None and item != []
            }}
        if isinstance(value, list):
            return [encode(item) for item in value]
        if isinstance(value, bytes):
            return {"bytes": value.hex()}
        if isinstance(value, complex):
            return {"complex": [value.real, value.imag]}
        if value is Ellipsis:
            return {"ellipsis": True}
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        raise TypeError(f"Unsupported AST value: {type(value).__name__}")

    return json.dumps(encode(node), sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def python_findings(path: str, text: str) -> list[Finding]:
    tree = ast.parse(text, filename=path)
    findings = []

    def add(node: ast.AST, kind: str) -> None:
        findings.append(Finding(path, node.lineno, kind, python_evidence(node)))

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [n.name for n in node.names]
            if any(name == provider or name.startswith(provider + ".") for name in names for provider in PROVIDER_MODULES):
                add(node, "provider import")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and sensitive_literal(node.value):
            add(node, "model/paid endpoint")
        if isinstance(node, ast.Attribute) and node.attr in {"run_job", "run_uv_job"}:
            add(node, "paid compute reference")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            def constant(value: ast.AST) -> str:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    return value.value
                if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
                    return constant(value.left) + constant(value.right)
                return ""
            if sensitive_literal(constant(node)):
                add(node, "assembled endpoint")
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            value = node.slice.value
            if isinstance(value, str) and (KEY.fullmatch(value) or value.endswith("_BRAIN_URL")):
                add(node, "provider/brain setting")
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        if node.args and isinstance(node.args[0], ast.Constant):
            value = node.args[0].value
            if isinstance(value, str) and name in {"__import__", "importlib.import_module"} and any(value == p or value.startswith(p + ".") for p in PROVIDER_MODULES):
                add(node, "provider import")
            if isinstance(value, str) and (KEY.fullmatch(value) or value.endswith("_BRAIN_URL")) and name.endswith((".get", ".getenv", "getenv", "require_env")):
                add(node, "provider/brain setting")
        if name.endswith((".chat.completions.create", ".responses.create", ".messages.create", ".generate_content", ".generateContent", ".invoke_model", ".from_pretrained")) or name in {"AIAgent", "TextEmbedding"}:
            add(node, "model invocation")
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"run_job", "run_uv_job"}:
            add(node, "paid compute")
    return findings


def other_findings(path: str, text: str) -> list[Finding]:
    findings = []
    # Tokenize comments and strings together so commented code is not executed
    # evidence. Python uses its AST above; executable JS/TS imports are checked.
    for token in TOKENS.finditer(text):
        raw = token.group()
        if raw.startswith(("//", "/*")):
            continue
        value = raw[1:-1]
        try:
            value = json.loads(raw) if raw.startswith('"') else value
        except ValueError:
            pass
        before = text[max(0, token.start() - 100):token.start()]
        imported = any(value == p or value.startswith(p + "/") for p in PROVIDER_PACKAGES) and bool(re.search(r"(?:from\s*|import\s*\(?\s*|require\s*\(\s*)$", before))
        if sensitive_literal(value) or imported:
            findings.append(Finding(path, text.count("\n", 0, token.start()) + 1,
                                    "provider import" if imported else "model/paid endpoint", raw))
    # SDK calls are still suspect when the provider object is injected elsewhere.
    # Preserve offsets while removing strings/comments, including mutation fixtures.
    code = TOKENS.sub(lambda match: re.sub(r"[^\n]", " ", match.group()), text)
    for call in re.finditer(r"\b(?:[\w$]+\.)*(?:chat\.completions\.create|responses\.create|messages\.create|generateContent|generateText|streamText|invokeModel)\s*\(", code):
        findings.append(Finding(path, code.count("\n", 0, call.start()) + 1, "model invocation", call.group().strip()))
    # Unquoted YAML/shell URLs (including curl) are executable configuration too.
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("#", "//", "*")):
            continue
        for match in re.finditer(r"https?://[^\s\"'`<>;,]+", line):
            if sensitive_literal(match.group()):
                findings.append(Finding(path, lineno, "configured endpoint", match.group()))
    return findings


def source_files(root: Path) -> list[Path]:
    result = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root)
    return sorted({root / name.decode() for name in result.split(b"\0") if name})


def scan(root: Path) -> list[Finding]:
    findings = []
    for file in source_files(root):
        relative = file.relative_to(root).as_posix()
        if file.suffix not in EXTENSIONS or not file.is_file():
            continue
        text = file.read_text(encoding="utf-8")
        if relative == "tank/training_jobs/run.py":
            # Tank owns this one paid-compute boundary. Audit only the submit
            # call here; provider credentials and SDK imports remain inside Tank.
            findings.extend(
                item for item in python_findings(relative, text)
                if item.kind == "paid compute"
            )
            continue
        if relative.startswith("tank/"):
            continue
        findings.extend(python_findings(relative, text) if file.suffix == ".py" else other_findings(relative, text))
    return findings


# Canonical AST/token fingerprints and occurrence counts, never a whole-file waiver.
# A changed or additional call in an audited file needs a fresh review.
EXCEPTIONS: dict[tuple[str, str, str], tuple[int, str]] = {
    ('litellm/tenant_traces.py', 'provider import', '815deb1983cbd8d4'): (1,
        'LiteLLM CustomLogger lifecycle base only; exports scalar traces to internal Langfuse and never invokes a provider.'),
    ('litellm/local-model/benchmark.py', 'model/paid endpoint', '7c773e03813fb599'): (1, 'Founder-requested CPU benchmark; hard loopback guard, local model aliases only, no credentials or production traffic.'),
    ('tests/tank_routing/litellm_probe.py', 'provider import', 'd85e5baf1e8f72b6'): (1, 'Offline LiteLLM routing probe: placeholder deployments use mock_response; HTTP requests use in-process ASGITransport, never a provider.'),
    ('tests/tank_routing/litellm_probe.py', 'provider import', '0666fda020abbadd'): (1, 'Offline LiteLLM routing probe: placeholder deployments use mock_response; HTTP requests use in-process ASGITransport, never a provider.'),
    ('tests/tank_routing/litellm_probe.py', 'provider import', '3eff0c0bfa851196'): (1, 'Offline LiteLLM routing probe: placeholder deployments use mock_response; HTTP requests use in-process ASGITransport, never a provider.'),
    ('tests/tank_routing/litellm_probe.py', 'provider import', 'f740448886a3227c'): (1, 'Offline LiteLLM routing probe: placeholder deployments use mock_response; HTTP requests use in-process ASGITransport, never a provider.'),
    ('tests/tank_routing/litellm_probe.py', 'model/paid endpoint', '7c773e03813fb599'): (4, 'Offline LiteLLM routing probe: placeholder deployments use mock_response; HTTP requests use in-process ASGITransport, never a provider.'),
    ('tests/test_base_database.py', 'model/paid endpoint', '78462f840ad17f59'): (2, 'Offline httpx.Request/Response values passed directly to Tank receipt hooks; no request is sent to Brave.'),
    ('tests/test_base_vendor_meter.py', 'model/paid endpoint', '78462f840ad17f59'): (3, 'Offline vendor-meter tests use MockTransport or call hooks directly; no provider traffic.'),
    ('tests/test_base_vendor_meter.py', 'model/paid endpoint', '47bc5ec6af477dfc'): (1, 'Offline blocked-site test with MockTransport proves Brave cannot be called after a site block.'),

    ('agents/_brain/runner.py', 'model invocation', 'e9a2464540ffec9e'): (1, 'Hermes is configured only for Tank /v1/agents/base; task agent.base.think.'),
    ('agents/base/app.py', 'provider/brain setting', '1a672692cf88e898'): (3, 'Brain-enabled preview rejection and receipt display; no model call.'),
    ('agents/base/base_brain_route.py', 'provider/brain setting', '7b5e864bea92e4d6'): (1, 'Base-only signed private adapter URL; its bounded service sends planning solely through Tank paid admission/checkpoint/ledger after free passes. Replaces removed unsigned recovery reads.'),
    ('tests/gates78/products/base_fixture.py', 'model/paid endpoint', 'cd459fa90d4cf237'): (1, 'Offline fake gateway origin routed through local ASGI/MockTransport; real Base/Tank/storage source executes, no provider sockets.'),
    ('tests/gates78/products/test_base.py', 'model/paid endpoint', '8716c2a0708e6505'): (8, 'Offline Base private-service configuration; ASGI fixture sends signed planning through real Tank admission/checkpoint/ledger with a deterministic upstream.'),
    ('tests/gates78/products/test_base.py', 'model/paid endpoint', '72dfc3d226875ce8'): (3, 'Offline ASGI client origin for real Base signed private planner; no external media, provider, or model traffic.'),
    ('agents/base/docker-compose.yml', 'configured endpoint', 'a0f34ba16fc832ef'): (1, 'Local Base recovery process address; its only model backend is Tank.'),
    ('agents/base/pilot/recording.json', 'model/paid endpoint', 'b66c19e42a77a35b'): (4, 'Saved pilot HTTP transcript, not executable provider traffic.'),
    ('agents/base/pilot/recording.json', 'model/paid endpoint', 'ba87316f64cb9f26'): (4, 'Saved pilot HTTP transcript, not executable provider traffic.'),
    ('agents/base/room.py', 'provider/brain setting', '1a672692cf88e898'): (1, 'Selects the code-first worker entry point when recovery is configured.'),
    ('agents/base/sources/context_dev.py', 'model/paid endpoint', '7735a424ce9d0d3f'): (1, 'DEFERRED F2: direct paid Context.dev call; Base sources are outside this brief.'),
    ('agents/base/sources/context_dev.py', 'provider/brain setting', 'a5649e4d8387b5e8'): (1, 'DEFERRED F2: direct paid Context.dev call; Base sources are outside this brief.'),
    ('agents/rig/forge/gpu.py', 'paid compute reference', 'dc11d2a58a65cb92'): (1, 'DEFERRED F3: Tank reserves/claims spend, but Forge holds the HF key and submits directly.'),
    ('agents/rig/forge/gpu/reconstruct.py', 'model invocation', '29597e63ca04bae9'): (1, 'Local Trellis weights inside the licensed GPU job; paid submission remains DEFERRED F3.'),
    ('agents/rig/forge/service.py', 'assembled endpoint', '96e439ee16a10ce8'): (1, 'Local Forge relay reaches Tank through the Rig brain, not a model endpoint.'),
    ('agents/rig/forge/service.py', 'model/paid endpoint', '7cf1d0b66e64bc02'): (1, 'Local Forge relay reaches Tank through the Rig brain, not a model endpoint.'),
    ('agents/rig/rig_brain/runner.py', 'model invocation', 'bad065cced900afa'): (1, 'Hermes is configured only for Tank /v1/agents/rig; task agent.rig.think.'),
    ('agents/rig/rigbox/three_d/forge.py', 'assembled endpoint', '81fa7a6be8ffecb8'): (1, 'Local job submission; paid GPU authorization is relayed to Tank before execution.'),
    ('agents/rig/rigbox/three_d/forge.py', 'model/paid endpoint', '6ccb0ebfdccd8aa5'): (1, 'Local job submission; paid GPU authorization is relayed to Tank before execution.'),
    ('docker-compose.yml', 'configured endpoint', '29a2f8b609b5bf88'): (1, 'Tank alone receives the internal LiteLLM origin in this stack.'),
    ('docker-compose.za.yml', 'configured endpoint', '29a2f8b609b5bf88'): (1, 'ZA Tank alone receives the internal LiteLLM origin in this stack.'),
    ('hermes/law_routes.py', 'model/paid endpoint', '682052aabab5db9c'): (1, 'Internal endpoint reuses the pinned CPU encoder; Zenas-only authentication and box jurisdiction checks precede encoding.'),
    ('tests/zenas_za_meaning_search/test_hermes_law.py', 'model/paid endpoint', '682052aabab5db9c'): (2, 'In-process ASGI requests with a stub encoder and local Qdrant; outbound sockets are disabled.'),
    ('hermes/embeddings.py', 'model invocation', 'f6436138f93f0a6c'): (1, 'Founder-authorized pinned CPU encoder, fixed local files only; no runtime download or external inference API.'),
    ('tank/training_jobs/run.py', 'paid compute', '8478a3829826ac55'): (1, 'Tank-owned HF Jobs submit is founder-confirmed, spend-capped, and protected by advisory lock 871228 plus a durable reservation.'),
    ('litellm/config.yaml', 'configured endpoint', '4eca9db60dcd6816'): (16, 'The Tank-owned provider backend roster, including the two routing-data HF deployments; keys are environment references.'),
    ('litellm/config.za.yaml', 'configured endpoint', '4eca9db60dcd6816'): (16, 'The ZA Tank-owned provider backend roster, including the two routing-data HF deployments; keys are environment references.'),
    ('researcher/app.py', 'model/paid endpoint', '9f3fd5c68c992e75'): (1, 'Exact loopback destination guard; the local adapter forwards model work only to Tank /v1/route.'),
    ('researcher/app.py', 'model/paid endpoint', 'bfc9f701a06f6902'): (1, 'Inbound local compatibility endpoint; its only upstream is fixed Tank /v1/route, with redirects disabled.'),
    ('tests/market_lab_gpt_researcher/test_researcher.py', 'model/paid endpoint', '7c773e03813fb599'): (1, 'Offline MockTransport provider response behind the real Tank route; socket connections are forbidden.'),
    ('tests/market_lab_gpt_researcher/test_researcher.py', 'model/paid endpoint', 'bfc9f701a06f6902'): (2, 'In-process ASGI requests test local adapter authentication and immutable tenant/model policy; no network traffic.'),
    ('tests/test_agent1_brain_route.py', 'model/paid endpoint', '7b7967ff1233927e'): (1, 'In-process Tank brain-route requests with mocked provider responses.'),
    ('tests/test_agent1_brain_route.py', 'model/paid endpoint', '73e132bd91c9775c'): (7, 'In-process Tank brain-route requests with mocked provider responses.'),
    ('tests/test_agent1_hermes_runtime.py', 'model/paid endpoint', '73e132bd91c9775c'): (1, 'Local fake Tank endpoint asserts the Hermes backend contract.'),
    ('tests/test_agent1_hermes_runtime.py', 'model/paid endpoint', '7c773e03813fb599'): (1, 'Local fake Tank endpoint asserts the Hermes backend contract.'),
    ('tests/test_agent1_isolation.py', 'model/paid endpoint', '72dfc3d226875ce8'): (3, 'Mocked local recovery URL and URL-rejection fixtures.'),
    ('tests/test_agent1_pilot.py', 'model/paid endpoint', '73e132bd91c9775c'): (1, 'Opt-in pilot uses recorded provider responses and a local recovery service.'),
    ('tests/test_agent1_pilot.py', 'model/paid endpoint', '7c773e03813fb599'): (1, 'Opt-in pilot uses recorded provider responses and a local recovery service.'),
    ('tests/test_agent1_skills.py', 'provider/brain setting', 'b0f534957fc90b06'): (1, 'In-process brain skill/receipt contract fixture.'),
    ('tests/test_b3_base_room.py', 'model/paid endpoint', '8b3004f74fc9b2db'): (1, 'Asserts the configured internal recovery service; no inference call.'),
    ('tests/test_b3_base_room.py', 'provider/brain setting', 'edace169b84d753c'): (1, 'Asserts the configured internal recovery service; no inference call.'),
    ('tests/test_dashboards.py', 'model/paid endpoint', '78462f840ad17f59'): (1, 'Tests Tank response destinations and failed-provider accounting with fakes.'),
    ('tests/test_dashboards.py', 'model/paid endpoint', '59e8bceb3a71b2e2'): (1, 'Tests Tank response destinations and failed-provider accounting with fakes.'),
    ('tests/test_ledger_sql_param.py', 'model/paid endpoint', '7b7967ff1233927e'): (1, 'In-process mocked model requests exercise parameterized ledger writes.'),
    ('tests/test_models3_open_weight.py', 'model/paid endpoint', '41e71010f55fab11'): (1, 'Asserts the configured backend roster and provider URL, not a live call.'),
    ('tests/test_models3_open_weight.py', 'model/paid endpoint', '570598ef1a7d1ba1'): (1, 'Asserts the configured backend roster and provider URL, not a live call.'),
    ('tests/test_perplexity_litellm_contract.py', 'model/paid endpoint', 'cee8dacdf06392eb'): (1, 'Opt-in contract harness with a fake provider and gated LiteLLM container.'),
    ('tests/test_perplexity_litellm_contract.py', 'model/paid endpoint', '0db03dc7f50f86e0'): (1, 'Opt-in contract harness with a fake provider and gated LiteLLM container.'),
    ('tests/tank_batch_providers/verify_passthrough.py', 'assembled endpoint', '2703e202bb2a19bc'): (1, 'Offline proof of the pinned LiteLLM pass-through with a stubbed transport; no request leaves the process.'),
    ('tests/tank_batch_providers/verify_passthrough.py', 'model/paid endpoint', 'd898b966b41955fb'): (1, 'Offline proof of the pinned LiteLLM pass-through with a stubbed transport; no request leaves the process.'),
    ('tests/test_command_streaming.py', 'model/paid endpoint', '20a97d67b3598de5'): (1, 'Offline streaming test: a fake LiteLLM address served by a mocked transport; no request leaves the process.'),
    ('tests/test_perplexity_litellm_contract.py', 'provider import', '0666fda020abbadd'): (1, 'Opt-in contract harness with a fake provider and gated LiteLLM container.'),
    ('tests/test_perplexity_litellm_contract.py', 'provider import', '6fd775f92210e598'): (1, 'Opt-in contract harness with a fake provider and gated LiteLLM container.'),
    ('tests/test_perplexity_litellm_contract.py', 'provider import', '201cdc5cb428035b'): (1, 'Opt-in contract harness with a fake provider and gated LiteLLM container.'),
    ('tests/test_perplexity_litellm_contract.py', 'provider import', 'f15a299b70d7bd45'): (1, 'Opt-in contract harness with a fake provider and gated LiteLLM container.'),
    ('tests/test_perplexity_research.py', 'model/paid endpoint', '69a0f485f0e252d9'): (1, 'Mock-transport research/provider contract fixtures.'),
    ('tests/test_perplexity_research.py', 'model/paid endpoint', 'a3db9fdfc7b3230c'): (1, 'Mock-transport research/provider contract fixtures.'),
    ('tests/test_perplexity_research.py', 'model/paid endpoint', '798dbc19232a4c1f'): (1, 'Mock-transport research/provider contract fixtures.'),
    ('tests/test_rig_box.py', 'model/paid endpoint', 'eb51fe7da3e7f13c'): (1, 'Assertions for the Rig brain model request boundary.'),
    ('tests/test_rig_box_runtime.py', 'model/paid endpoint', '7c773e03813fb599'): (1, 'Local fake Tank HTTP handler used by the Rig runtime test.'),
    ('tests/test_rig_box_runtime.py', 'model/paid endpoint', '002e2d93cf20a64b'): (1, 'Local fake Tank HTTP handler used by the Rig runtime test.'),
    ('tests/test_rig_box_tank.py', 'model/paid endpoint', '002e2d93cf20a64b'): (4, 'In-process Tank endpoint tests with mocked upstream completion.'),
    ('tests/test_searxng_ferry.py', 'provider/brain setting', 'ec23636177f7c561'): (1, 'Service URL in a network-isolation rejection fixture.'),
    ('tests/test_workers_1.py', 'model/paid endpoint', '19dbe6b9d49db063'): (1, 'Provider host is a refused worker destination.'),
    ('tests/test_za_region.py', 'model/paid endpoint', '41e71010f55fab11'): (1, 'Checks a configured backend URL in a region contract fixture.'),
    ('workers/task/__main__.py', 'model/paid endpoint', '7c773e03813fb599'): (1, 'Inbound loopback compatibility endpoint; forward_chat only sends to Tank /v1/route.'),
    ('agents/_brain/paid_approval.py', 'model/paid endpoint', '7b7967ff1233927e'): (1, 'Compare only the existing Tank completion path before waiting for owned approval; no provider destination or credential.'),
    ('agents/rig/forge/service.py', 'model/paid endpoint', '7050e1d3366d0829'): (1, 'Poll owned approval through the existing Rig brain relay; the forge receives no Tank or provider key.'),
    ('tests/test_paid_steps.py', 'assembled endpoint', 'a1284b32374ca9b9'): (1, 'Offline paid-boundary fixtures: ASGI/MockTransport only, including refused foreign/default-port URLs; no provider traffic.'),
    ('tests/test_paid_steps.py', 'model/paid endpoint', '6e731d686cb06811'): (2, 'Offline paid-boundary fixtures: ASGI/MockTransport only, including refused foreign/default-port URLs; no provider traffic.'),
    ('tests/test_paid_steps.py', 'model/paid endpoint', '7b7967ff1233927e'): (2, 'Offline paid-boundary fixtures: ASGI/MockTransport only, including refused foreign/default-port URLs; no provider traffic.'),
    ('tests/test_paid_steps.py', 'model/paid endpoint', '7c773e03813fb599'): (1, 'Offline paid-boundary fixtures: ASGI/MockTransport only, including refused foreign/default-port URLs; no provider traffic.'),
    ('tests/test_paid_steps.py', 'model/paid endpoint', '73e132bd91c9775c'): (1, "Offline SDK admission/resume proof using ASGI and MockTransport; no provider traffic."),
}


def test_no_new_tank_bypass() -> None:
    findings = scan(ROOT)
    counts = Counter(item.identity for item in findings)
    unexpected = [item for item in findings if counts[item.identity] > EXCEPTIONS.get(item.identity, (0, ""))[0]]
    stale = [identity for identity, (count, reason) in EXCEPTIONS.items() if not reason or counts[identity] != count]
    assert not unexpected, "Unaudited model/paid calls outside Tank:\n" + "\n".join(
        f"{item.path}:{item.line}: {item.kind} [{item.identity[2]}]" for item in unexpected)
    assert not stale, f"Remove or re-audit stale exceptions: {stale}"


def test_python_evidence_ignores_ast_display_defaults_and_locations() -> None:
    source = 'os.environ.get("BASE_BRAIN_URL")'
    original = ast.parse(source, filename="/checkout/one/agent.py").body[0].value
    relocated = ast.parse("\n# formatting only\n" + source, filename="/different/checkout/agent.py").body[0].value
    # These produce different ast.dump text across 3.12/3.13 but mean the same
    # call: no keyword arguments and no Constant.kind marker.
    del relocated.keywords
    relocated.args[0].kind = None
    assert python_evidence(original) == python_evidence(relocated)
    # A real destination/default/keyword change must still need a new audit.
    for changed in (
        'os.environ.get("RIG_BRAIN_URL")',
        'os.environ.get("BASE_BRAIN_URL", "fallback")',
        'os.environ.get("BASE_BRAIN_URL", default="fallback")',
    ):
        assert python_evidence(original) != python_evidence(ast.parse(changed).body[0].value)


def test_audited_sites_are_independent_of_checkout_root(tmp_path: Path) -> None:
    paths = {
        "agents/_brain/runner.py", "agents/base/app.py", "agents/base/room.py",
        "agents/base/sources/context_dev.py", "agents/rig/forge/gpu/reconstruct.py",
        "researcher/app.py", "tank/training_jobs/run.py",
        "tests/market_lab_gpt_researcher/test_researcher.py",
    }
    expected = Counter({identity: count for identity, (count, _) in EXCEPTIONS.items() if identity[0] in paths})
    for directory, prefix in (("clone-one", ""), ("different parent/clone-two", "\n# relocated checkout\n")):
        checkout = tmp_path / directory
        checkout.mkdir(parents=True)
        subprocess.run(["git", "init", "--quiet", str(checkout)], check=True)
        for path in paths:
            file = checkout / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(prefix + (ROOT / path).read_text(encoding="utf-8"), encoding="utf-8")
        assert Counter(item.identity for item in scan(checkout)) == expected
        # A new occurrence in an already-audited file is not covered by the
        # exception's existing count, even if its syntax is identical.
        with (checkout / "agents/base/app.py").open("a", encoding="utf-8") as file:
            file.write('\nos.environ.get("BASE_BRAIN_URL")\n')
        assert Counter(item.identity for item in scan(checkout)) - expected


@pytest.mark.parametrize("source", [
    "import openai as provider",
    "from anthropic import AsyncAnthropic",
    "client.chat.completions.create(model=chosen, messages=messages)",
    'http.post("https://api.openai.com/v1/chat/completions")',
    'url = "https://api." + "anthropic.com/v1/messages"',
    'client.post(os.environ["BASE_BRAIN_URL"] + "/tasks")',
    'key = os.getenv("HF_INFERENCE_TOKEN")',
    'provider = importlib.import_module("openai")',
    'model = AutoModel.from_pretrained(model_path)',
])
def test_python_detector_rejects_new_bypasses(source: str) -> None:
    assert python_findings("new_agent.py", source)


@pytest.mark.parametrize("source", [
    'import OpenAI from "openai";',
    'const client = require("anthropic");',
    'import Anthropic from "@anthropic-ai/sdk";',
    'const provider = await import("@google/genai");',
    'await provider.chat.completions.create(request);',
    'fetch("https://api.openai.com/v1/chat/completions", options);',
])
def test_browser_detector_rejects_new_bypasses(source: str) -> None:
    assert other_findings("new_agent.ts", source)


def test_room_ci_always_selects_boundary_check() -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("one_door_ci_scope", ROOT / ".github/scripts/ci_scope.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for room in module.ROOM_TESTS:
        selected = module.select([f"agents/{room}/new_call.py"])
        assert "tests/test_tank_one_door.py" in selected["tests"]


@pytest.fixture
def base_bridge(monkeypatch):
    import importlib.util
    import sys
    monkeypatch.syspath_prepend(str(ROOT / "agents/base"))
    spec = importlib.util.spec_from_file_location("one_door_base_bridge", ROOT / "agents/base/base_brain.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
@pytest.mark.parametrize("status,unresolved,expected", [("done", [], False), ("queued", ["gap"], False), ("failed", ["gap"], False), ("done", ["gap"], True)])
async def test_base_code_precedes_optional_brain(monkeypatch, base_bridge, status, unresolved, expected):
    from contextlib import asynccontextmanager
    import sys
    from types import SimpleNamespace
    from uuid import uuid4
    tenant, task = uuid4(), uuid4()
    events = []

    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield self

        async def fetch(self, sql, *args):
            assert args == (tenant, task) and "tenant_id=$1 AND task_id=$2" in sql
            return [{"id": uuid4(), "raw": {}, "profile": {}, "status": "failed"} for _ in unresolved]

        async def fetchrow(self, sql, *args):
            assert args == (tenant, task) and "tenant_id=$1 AND id=$2" in sql
            return {"status": status, "result": "Free pass"}

    async def skill(name, payload):
        events.append("code")
        assert payload["_base_brain_free"] is True
        assert payload["_base_brain_task"] == str(task)
        return {}

    async def pipeline(pool, task_id, cfg, call, *, planning=False):
        assert planning is True
        assert task_id == task
        await call("base.normalize", {})

    async def recover(*args, free_result):
        assert events == ["code"] and free_result["unresolved"]
        events.append("brain")

    monkeypatch.setitem(sys.modules, "room", SimpleNamespace(_run_batch=pipeline))
    monkeypatch.setattr(base_bridge, "drive_batch", recover)
    await base_bridge.run_code_first(Pool(), None, task, {"tenant_id": str(tenant)}, skill)
    assert events == (["code", "brain"] if expected else ["code"])


@pytest.mark.asyncio
@pytest.mark.parametrize("brain_available", [True, False])
async def test_base_recovery_reuses_free_result_and_continues_once(monkeypatch, base_bridge, brain_available):
    from contextlib import asynccontextmanager
    import secrets
    import sys
    from types import SimpleNamespace
    from uuid import uuid4
    from fastapi import FastAPI

    tenant, task = uuid4(), uuid4()
    key = secrets.token_urlsafe(24)
    monkeypatch.setenv("TANK_KEY", key)
    monkeypatch.setenv("BASE_BRAIN_URL", "http://base-recovery" if brain_available else "")
    events = []
    state = {"unresolved": True}
    final = []
    app = FastAPI()
    base_bridge.register(app)

    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield self

        async def execute(self, sql, *args):
            assert args[:2] == (tenant, task)
            if "status=$4" in sql:
                final.append(args[3])

        async def fetch(self, sql, *args):
            assert args == (tenant, task)
            return [{"id": uuid4(), "raw": {}, "profile": {}, "status": "failed"}] if state["unresolved"] else []

        async def fetchrow(self, sql, *args):
            assert args == (tenant, task)
            return {"status": "done", "result": "Pipeline completed"}

    async def skill(name, payload):
        assert payload["_base_brain_task"] == str(task)
        free = payload.get("_base_brain_free") is True
        events.append("free" if free else "continuation")
        state["unresolved"] = free
        return {}

    async def pipeline(pool, task_id, cfg, call, *, planning=False):
        assert task_id == task
        assert cfg["tenant_id"] == str(tenant)
        assert "verified_user_id" not in cfg
        assert "brain_receipt" not in cfg
        assert planning is (not events)
        await call("base.normalize", {})
        if not planning:
            final.append("done")

    # Ownerless historical work must stay on the deterministic pipeline. The
    # signed private planner has real actor/checkpoint tests in Base acceptance.
    import base_brain_route
    def no_private_dispatch(**kwargs):
        raise AssertionError("Ownerless rows cannot enter signed personal planning")

    monkeypatch.setitem(sys.modules, "room", SimpleNamespace(_run_batch=pipeline))
    monkeypatch.setattr(base_brain_route.httpx, "AsyncClient", no_private_dispatch)
    cfg = {"tenant_id": str(tenant), "batch": "fixture", "count": 1}
    await base_bridge.run_code_first(Pool(), SimpleNamespace(_headers=lambda: {"X-Tank-Key": key}), task, cfg, skill)
    assert events == ["free", "continuation"]
    assert final == ["done"] and (tenant, task) not in base_bridge.active


@pytest.mark.asyncio
async def test_autumbra_model_call_uses_existing_tank_client(monkeypatch):
    import secrets
    from uuid import uuid4
    import httpx
    from agents.ghost import dogfood_hf as dogfood
    key, ledger = secrets.token_urlsafe(24), str(uuid4())
    monkeypatch.setenv("TANK_KEY", key)
    monkeypatch.setenv("AUTUMBRA_HF_LIVE", "1")
    seen = []

    def upstream(request):
        assert str(request.url) == "http://tank:8000/v1/route"
        assert request.headers["X-Tank-Key"] == key and "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["tenant_id"] == dogfood.PLATFORM_TENANT
        assert body["agent"] == "ghost" and body["task_type"] == "reason.brief"
        assert body["max_tokens"] == 200
        assert "model" not in body
        seen.append(body)
        return httpx.Response(200, json={"content": "Fixture summary", "ledger_id": ledger, "cost_usd": 0})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original_client(transport=httpx.MockTransport(upstream), **kw))
    answer = await dogfood.call_tank_inference("Synthetic events only")
    assert answer["ledger_id"] == ledger and len(seen) == 1
    monkeypatch.delenv("AUTUMBRA_HF_LIVE")
    with pytest.raises(dogfood.HfDogfoodError, match="STOPPED"):
        await dogfood.call_tank_inference("Synthetic events only")
    assert len(seen) == 1


def test_autumbra_refuses_agent_model_override():
    from agents.ghost.dogfood_hf import HfDogfoodError, call_hf_inference
    with pytest.raises(HfDogfoodError, match="Tank selects"):
        call_hf_inference("Synthetic events only", model="external-choice")
