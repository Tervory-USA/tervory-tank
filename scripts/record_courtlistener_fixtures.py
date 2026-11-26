"""Manually refresh the coordinator's seed fixture with an authenticated raw lookup."""
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.zenas.pool.citation_lookup import open_lookup

FIXTURES = ROOT / "tests/fixtures/zenas_citation_verification"


async def main():
    if os.getenv("CI") or not os.getenv("COURTLISTENER_API_TOKEN"):
        raise SystemExit("Manual recording requires COURTLISTENER_API_TOKEN outside CI")
    citations = json.loads((FIXTURES / "lookup-provenance.json").read_text())["citations"]
    async with open_lookup() as client:
        rows = await client.lookup(citations)
    if {r["citation"] for r in rows} != set(citations) or any(r["status"] == 429 for r in rows):
        raise SystemExit("Incomplete reply; kept previous fixture")
    with NamedTemporaryFile(mode="w", dir=FIXTURES, delete=False) as out:
        json.dump(rows, out, ensure_ascii=False, indent=2)
        out.write("\n")
    Path(out.name).replace(FIXTURES / "lookup.json")


if __name__ == "__main__":
    asyncio.run(main())
