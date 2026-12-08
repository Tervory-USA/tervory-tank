"""zenas.scope 1.3.0 bundles no rules.py; Tank's brain path reads the shared Zenas file instead."""
from pathlib import Path

import agent_skills

ROOT = Path(__file__).resolve().parents[1]


def test_newest_scope_package_loads_tanks_shared_rules():
    agent_skills.zenas_scope_rules.cache_clear()
    package = ROOT / "tank" / "skills" / "zenas.scope" / "1.3.0"
    assert not (package / "rules.py").exists()
    rules = agent_skills.zenas_scope_rules(package)
    assert Path(rules.__file__).resolve() == (ROOT / "agents" / "zenas" / "core" / "scope_rules.py").resolve()
    result = rules.classify("How do I get bail for theft?")
    assert result["criminal"] is True and result["reason"] == rules.REFUSED


def test_older_packages_still_load_their_own_rules():
    agent_skills.zenas_scope_rules.cache_clear()
    package = ROOT / "tank" / "skills" / "zenas.scope" / "1.2.1"
    assert Path(agent_skills.zenas_scope_rules(package).__file__).resolve() == (package / "rules.py").resolve()
