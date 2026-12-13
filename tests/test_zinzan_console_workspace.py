"""Zin.Zan console in the Workspace (Figma page 20, frame E): logic per state, the six frames
at 1440 and 375 (words, axe, controls, pixels), and Tank as the only data path."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "workspace" / "app" / "zinzan"


def test_console_states():
    result = subprocess.run(["node", "--test", "tests/zinzan_console.test.mjs"], cwd=ROOT,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_console_frames_in_a_browser():
    result = subprocess.run(["node", "tests/zinzan_console/browser.cjs"], cwd=ROOT, env=os.environ.copy(),
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "frame proof passed for 6 frames" in result.stdout


def test_the_console_reads_only_through_tank():
    sources = {path.name: path.read_text(encoding="utf-8") for path in CONSOLE.rglob("*.ts*")}
    tank = sources["tank.ts"]
    assert tank.startswith('import "server-only";')
    assert 'from "@/lib/tank"' in tank and "accessRequest" in tank
    for name, text in sources.items():
        assert "TANK_API_KEY" not in text and "LITELLM" not in text, name
        if name == "viewer-bridge.ts":
            assert text.startswith('import "server-only";')
            assert 'from "@/lib/tank"' in text and ("accessRequest" in text or "commandRequest" in text)
            continue
        assert "fetch(" not in text, name
        if name != "tank.ts":
            assert '@/lib/tank' not in text, name
    for view in ("views.tsx", "no-reply.tsx", "model.ts"):
        assert "./tank" not in sources[view], view


def test_icons_are_the_figma_files_and_the_squad_row_uses_the_blocks_logo():
    for name in ("back", "external", "flag", "licence-ezcheck", "licence-none", "licence-records", "resend"):
        svg = (ROOT / "workspace" / "public" / "zinzan" / f"{name}.svg").read_text(encoding="utf-8")
        assert svg.startswith("<svg") and 'xmlns="http://www.w3.org/2000/svg"' in svg, name
    row = '{ href: "/zinzan", label: "Zin.Zan", job: "Shopping inside videos", logo: "/brand/zinzan-on-dark.png", width: 14146, height: 2932, founderOnly: false }'
    assert row in (ROOT / "workspace" / "app" / "squad-links.tsx").read_text(encoding="utf-8")
    nav = (ROOT / "workspace" / "app" / "product-nav.ts").read_text(encoding="utf-8")
    assert '{ href: "/zinzan", label: "Zin.Zan", logo: "/brand/zinzan-on-dark.png", width: 14146, height: 2932, job: "Shopping inside videos", founderOnly: false }' in nav
    from PIL import Image
    assert Image.open(ROOT / "workspace" / "public" / "brand" / "zinzan-on-dark.png").size == (14146, 2932)
