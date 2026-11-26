"""Evaluate the frozen citation holdout. Default mode does not access the network."""
import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import csv
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.zenas.core.answer_verification import AnswerVerification
from agents.zenas.core.case_support import deterministic, support, FAIL
from agents.zenas.core.selftest import _tank_model
from agents.zenas.core.service import _entailment
from agents.zenas.pool.case_references import references
from agents.zenas.pool.citation_lookup import open_lookup, UNAVAILABLE

FIXTURES = ROOT / "tests/fixtures/zenas_citation_verification"
# Set both fields when FLP publishes a versioned benchmark.
FLP_SOURCE = None
FLP_SHA256 = None


def load_flp(path):
    if not FLP_SOURCE or not FLP_SHA256:
        raise ValueError("FLP benchmark requires a pinned source and digest")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != FLP_SHA256:
        raise ValueError("FLP benchmark digest mismatch")
    return json.loads(data)


def load_holdout(csv_path):
    with csv_path.open(encoding="utf-8-sig", newline="") as source:
        cases = {r["case_id"]: r for r in csv.DictReader(source)}
    examples = json.loads((FIXTURES / "holdout.json").read_text())
    for row in examples:
        if row["holdout"] is not True:
            raise ValueError("Unmarked holdout")
        case_id = row["source_case_id"]
        if case_id and not cases[case_id]["Hallucination Items"]:
            raise ValueError("Missing source decision")
    return examples


class Recorded:
    async def lookup(self, citations):
        rows = json.loads((FIXTURES / "lookup.json").read_text())
        return [r for r in rows if r["citation"] in citations]


@asynccontextmanager
async def recorded():
    yield Recorded()


async def evaluate(csv_path, *, live=False):
    examples = load_holdout(csv_path)
    passages = json.loads((FIXTURES / "opinions.json").read_text())
    model, http = _tank_model() if live else (None, None)
    if live and model is None:
        raise ValueError("Live evaluation requires a configured Tank route")
    entail = _entailment(model, "us-east", "", [])
    verification = AnswerVerification(None, passages, "us", lookup_factory=open_lookup if live else recorded)
    total, refused = Counter(), Counter()
    extracted = mismatches = semantic = 0
    try:
        all_refs = [references(row["authority"]) for row in examples]
        records, _ = await verification.existence([r for group in all_refs for r in group])
        for row, group in zip(examples, all_refs, strict=True):
            category = row["category"]
            total[category] += 1
            exact = [ref for ref in group if ref.citation == row["citation"]]
            if len(exact) != 1:
                continue
            extracted += 1
            ref = exact[0]
            record = next(r for r in records if r["name"] == ref.name and r["citation"] == ref.citation)
            if live and record["independent"] == UNAVAILABLE:
                raise ValueError("Independent verification unavailable; live evaluation incomplete")
            mismatches += int(record["name_mismatch"])
            local = [p for p in passages if p["citation"] == ref.citation]
            blocked = not record["verified"]
            if not blocked and "claim" in row:
                if live:
                    result = await support(ref, row["claim"], local, entail, row["quote"])
                    if result.get("reason") == "entailment unavailable":
                        raise ValueError("Tank entailment unavailable; live evaluation incomplete")
                    blocked = result["verdict"] == FAIL
                else:
                    _, reason = deterministic(ref, row["claim"], local, row["quote"])
                    blocked = bool(reason)
                    semantic += not blocked
            refused[category] += int(blocked)
    finally:
        if http is not None:
            await http.aclose()
    return {"mode": "live" if live else "deterministic offline", "extracted": extracted, "examples": len(examples),
            "name_mismatches": mismatches, "awaiting_entailment": semantic,
            "rates": {k: {"refused": refused[k], "total": n, "rate": refused[k] / n} for k, n in total.items()},
            "full_gate": "measured" if live else "measured on first live run"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--charlotin-csv", type=Path, default=FIXTURES / "charlotin.csv")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(evaluate(args.charlotin_csv, live=args.live)), indent=2))
