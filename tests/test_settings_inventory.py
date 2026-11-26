"""The founder can fill the template and checklist from one set of names."""

import subprocess
from pathlib import Path

from scripts import settings_inventory as settings


def omissions(root: Path, reads: list[settings.Read]) -> dict[str, list[str]]:
    registered = settings.checklist(root)
    template = settings.example_names(root)
    # Runtime-selected suffixes have no literal assignment. Require explicit
    # family declarations in both places and real assignments for concrete names.
    family_lines = (root / ".env.example").read_text().splitlines()
    families = {line.split()[3] for line in family_lines if line.startswith("# Name family: ")}
    missing = {}
    for read in reads:
        where = f"{read.path}:{read.line}"
        if read.name not in registered or read.name not in template | families:
            missing.setdefault(read.name, []).append(where)
    return missing


def test_all_settings_have_a_template_and_founder_entry():
    reads = settings.inventory()
    missing = omissions(settings.ROOT, reads)
    assert not missing, "\n".join(f"{name} at {sites[0]}" for name, sites in missing.items())
    declared = settings.example_names(settings.ROOT)
    registered = settings.checklist(settings.ROOT)
    assert declared == {n for n in registered if "*" not in n}


def test_discovers_reads_and_reports_either_missing_entry(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    doc = tmp_path / "docs/ops/FOUNDER-SETTINGS.md"
    doc.parent.mkdir(parents=True)
    (tmp_path / "service.py").write_text(
        "import os as system\nfrom os import getenv as lookup\n"
        "from helper import present\n"
        "name = 'PY_REQUIRED'\n"
        "present('PY_THROUGH_HELPER')\n"
        "system.environ[name]\nlookup(key='PY_OPTIONAL')\n"
        "system.environ['ONLY_WRITTEN'] = ''\n"
        "settings = system.environ\nsettings.get('PY_DEFAULT', '')\n"
        "read = system.getenv\nread('PY_ALIAS')\n"
    )
    (tmp_path / "helper.py").write_text(
        "from os import environ\ndef present(name):\n    return name in environ\n"
    )
    (workspace / "service.ts").write_text(
        "const env = process.env;\nconst key = 'JS_BRACKET';\n"
        "const a = env[key] ?? '';\nconst { JS_OBJECT: local } = process.env;\n"
        "const info = `read ${process.env.JS_TEMPLATE}`;\n"
        "// process.env.ONLY_COMMENTED\nprocess.env.ONLY_WRITTEN = '';\n"
    )
    (workspace / "wrangler.jsonc").write_text(
        '{ // Production and preview\n"vars": {"EDGE_VAR": {}},\n'
        '"kv_namespaces": [{"binding":"EDGE_CACHE"}],\n'
        '"env": {"preview": {"durable_objects":{"bindings":[{"name":"EDGE_OBJECT"}]},}},\n}'
    )
    (tmp_path / "compose.override.yaml").write_text(
        "x-config: &config\n  REQUIRED: ${COMPOSE_REQUIRED:?}\n"
        "services:\n  api:\n    environment:\n      <<: *config\n"
        "      FALLBACK: ${COMPOSE_DEFAULT:-${COMPOSE_OTHER}} # ${ONLY_COMMENTED}\n"
        "      ESCAPED: $${ONLY_ESCAPED}\n"
    )
    reads = settings.inventory(tmp_path)
    expected = {
        "PY_REQUIRED",
        "PY_OPTIONAL",
        "PY_DEFAULT",
        "PY_THROUGH_HELPER",
        "PY_ALIAS",
        "JS_BRACKET",
        "JS_OBJECT",
        "JS_TEMPLATE",
        "EDGE_VAR",
        "EDGE_CACHE",
        "EDGE_OBJECT",
        "COMPOSE_REQUIRED",
        "COMPOSE_DEFAULT",
        "COMPOSE_OTHER",
    }
    assert {r.name for r in reads} == expected
    assert (
        settings.Read(
            "COMPOSE_REQUIRED", "compose.override.yaml", 2, "api", "Compose rejects this deployment."
        )
        in reads
    )
    assert settings.Read("PY_REQUIRED", "service.py", 6, "Service", settings.MISSING_KEY) in reads
    assert any(r.name == "EDGE_OBJECT" and r.line == 4 for r in reads)

    (tmp_path / ".env.example").write_text("".join(n + "=\n" for n in sorted(expected - {"JS_OBJECT"})))
    doc.write_text(
        "## Optional\n### Fixture\n"
        + "".join(f"| `{n}` | No | Uses the fixture default. |\n" for n in sorted(expected - {"PY_REQUIRED"}))
    )
    assert set(omissions(tmp_path, reads)) == {"PY_REQUIRED", "JS_OBJECT"}


def test_customer_settings_are_declared_once():
    prefix = "TRIGGER_CUSTOMER_"
    template = [s.split("=", 1)[0] for s in (settings.ROOT / ".env.example").read_text().splitlines()
                if s.startswith(prefix)]
    checklist = [line.split("`")[1] for line in (settings.ROOT / "docs/ops/FOUNDER-SETTINGS.md").read_text().splitlines()
                 if line.startswith("| `" + prefix)]
    assert template and sorted(template) == sorted(checklist) == sorted(set(template))
    assert {read.name for read in settings.inventory() if read.name.startswith(prefix)} == set(template)
