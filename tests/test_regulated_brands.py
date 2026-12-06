"""regulated.brands only produces the brand's own Zin.Zan switch; Zin.Zan enforces the steps."""
import json
from pathlib import Path

import pytest

import skala

PACKAGE = Path(__file__).resolve().parents[1] / "tank/skills/regulated.brands/1.0.0"


def package():
    return skala.load_packages(PACKAGE.parents[1])[("regulated.brands", "1.0.0")]


@pytest.mark.asyncio
async def test_offline_evals_pass():
    run = skala._import_run(package())
    for line in (PACKAGE / "evals/cases.jsonl").read_text().splitlines():
        case = json.loads(line)
        ok, why = skala.score_case(case["expected"], await run(case["input"], None), case.get("tolerance", "exact"))
        assert ok, case["name"] + ": " + why


def test_skill_md_is_agent_skills_format():
    text = (PACKAGE / "SKILL.md").read_text()
    head = text.split("---")[1]
    assert "name: regulated-brands" in head and "description:" in head
