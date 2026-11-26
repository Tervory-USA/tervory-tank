import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from agents.zenas.core.answer_verification import AnswerVerification
from agents.zenas.core.case_support import FAIL, PART, PASS, support
from agents.zenas.core.ladder_store import LadderMemory, PgLadder
from agents.zenas.core.precedent import external_treatment
from agents.zenas.pool.adapters.courtlistener_bulk import MemoryApiBudget
from agents.zenas.pool.case_references import references
from agents.zenas.pool.citation_lookup import CitationLookup, UNAVAILABLE
from agents.zenas.pool.store import MemoryStore
from scripts import evaluate_zenas_citations as evaluation

DATA = evaluation.FIXTURES


def rows(name):
    return json.loads((DATA / name).read_text())


async def unexpected(*args):
    pytest.fail("unexpected remote call")


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setenv("COURTLISTENER_MIN_INTERVAL", "0")

    def build(handler, waits):
        async def record(delay):
            waits.append(delay)

        @asynccontextmanager
        async def factory():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                yield CitationLookup(http, MemoryApiBudget(), sleep=record)
        return factory
    return build


@pytest.mark.asyncio
async def test_batch_lookup_names_and_wrong_page(transport):
    examples = rows("holdout.json")[:12]
    refs = [references(r["authority"])[0] for r in examples]
    calls = []

    def handle(request):
        assert request.url.path.endswith("/citation-lookup/") and request.method == "POST"
        calls.append(parse_qs(request.content.decode())["text"][0].splitlines())
        return httpx.Response(200, json=rows("lookup.json"))

    check = AnswerVerification(None, rows("opinions.json"), "us", lookup_factory=transport(handle, []))
    records, refused = await check.existence(refs)
    assert calls == [[r.citation for r in refs]]
    assert [r["cluster_id"] for r in records[:5]] == [105221, 107252, 84759, 111722, 117990]
    assert len(refused) == 7
    assert {r["citation"] for r in records if r["name_mismatch"]} == {"905 F. Supp. 2d 121", "174 F.3d 366"}
    for ref in refs[5:]:
        assert any(ref.citation in name and ref.name in name for name in refused)


@pytest.mark.asyncio
async def test_verified_cluster_ingested_through_adapter(transport):
    lookup = rows("import-lookup.json")
    calls = []
    def handle(request):
        calls.append(request.url.path)
        if request.method == "POST":
            return httpx.Response(200, json=lookup)
        if request.url.path.endswith("/search/"):
            assert request.url.params["q"] == "cluster_id:9355648"
            return httpx.Response(200, content=(DATA.parent / "courtlistener/search-v4-page.json").read_bytes())
        assert request.url.path.endswith("/opinions/9351120/")
        return httpx.Response(200, json=rows("import-opinion.json"))

    store = MemoryStore(home_region="us-east")
    check = AnswerVerification(store, [], "us", lookup_factory=transport(handle, []))
    records, missing = await check.existence(references(lookup[0]["citation"]))
    assert missing == [] and records[0]["independent"] == "found"
    assert len(calls) == 3
    doc, = store.docs.values()
    assert doc.source_id == "courtlistener" and doc.licence and doc.url.startswith("https://www.courtlistener.com/opinion/")
    assert doc.text == rows("import-opinion.json")["plain_text"]
    assert check.passages[0]["doc_id"] == doc.id


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
async def test_outage_local_gate_and_backoff(transport, status):
    waits, calls = [], []
    def handle(request):
        calls.append(request.method)
        return httpx.Response(status, json={}, headers={"Retry-After": "2"})
    check = AnswerVerification(None, rows("opinions.json"), "us", lookup_factory=transport(handle, waits))
    refs = references(rows("holdout.json")[0]["authority"]) + references(rows("holdout.json")[5]["authority"])
    records, missing = await check.existence(refs)
    assert len(missing) == 1 and refs[1].citation in missing[0]
    assert all(r["independent"] == UNAVAILABLE for r in records)
    assert calls == ["POST"] * (3 if status == 429 else 1)
    assert waits.count(2) == (2 if status == 429 else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("score", "expected"), [(1, PASS), (.85, PASS), (.849, PART), (.5, PART), (.499, FAIL)])
async def test_tank_thresholds_and_passage(score, expected):
    row = rows("holdout.json")[0]
    async def entail(prompt):
        evidence = json.loads(prompt.split("Evidence:\n")[1])
        assert evidence["passages"] == [row["claim"]] and evidence["proposition"] == row["claim"]
        return json.dumps({"index": 0, "score": score})
    result = await support(references(row["authority"])[0], row["claim"], rows("opinions.json"), entail, row["quote"])
    assert (result["verdict"], result["passage"]) == (expected, row["quote"])


@pytest.mark.asyncio
async def test_pinpoint_quote_court_year_and_dicta():
    row = rows("holdout.json")[0]
    ref = references(row["authority"])[0]
    opinions = rows("opinions.json")
    for invalid, quote, reason in [(replace(ref, pin="499"), "", "pinpoint"),
                                   (replace(ref, year="1953"), "", "court/year"),
                                   (replace(ref, court="ca2"), "", "court/year"),
                                   (ref, row["quote"] + "?", "quote")]:
        result = await support(invalid, row["claim"], opinions, unexpected, quote)
        assert (result["verdict"], result["reason"]) == (FAIL, reason)

    async def high(_):
        return '{"score":1,"index":0}'
    result = await support(ref, "The court held " + row["claim"], [{**opinions[0], "dicta": True}], high)
    assert result["verdict"] == FAIL


@pytest.mark.asyncio
async def test_sa_paragraph_and_unrelated_claim_never_query_courtlistener():
    path = DATA.parent / "za/precedent/grancy-zacc-40.txt"
    citation = "[2026] ZACC 40"
    ref = references(citation + " para 14")[0]
    opinion = {"citation": citation, "text": path.read_text(), "court": "Constitutional Court"}
    check = AnswerVerification(None, [opinion], "za", lookup_factory=unexpected)
    records, missing = await check.existence([ref])
    assert not missing and records[0]["independent"] == "library"
    unrelated = rows("holdout.json")[1]["claim"]
    async def entail(prompt):
        evidence = json.loads(prompt.split("Evidence:\n")[1])
        assert evidence["proposition"] == unrelated
        assert "developing the common law" in evidence["passages"][0]
        assert "[15]" not in evidence["passages"][0]
        return '{"score":0,"index":0}'
    result = await support(ref, unrelated, [opinion], entail)
    assert result["verdict"] == FAIL and result["passage"]


@pytest.mark.asyncio
async def test_holdout_cannot_enter_training_or_unpinned_flp(monkeypatch):
    examples = evaluation.load_holdout(DATA / "charlotin.csv")
    ladder = LadderMemory()
    for example in examples:
        for store in (ladder, PgLadder(None)):
            with pytest.raises(ValueError, match="Holdout"):
                await store.add_pair(example)
    assert not ladder.pairs
    with pytest.raises(ValueError, match="pinned"):
        evaluation.load_flp(Path("unpublished"))
    monkeypatch.setattr(evaluation, "_tank_model", unexpected)
    result = await evaluation.evaluate(DATA / "charlotin.csv")
    assert result["extracted"] == result["examples"] == 14
    assert result["rates"]["misstated"] == {"refused": 1, "total": 2, "rate": .5}
    assert result["rates"]["correct"]["refused"] == 0 and result["rates"]["fabricated"]["refused"] == 7


def test_external_citator_setting(monkeypatch):
    monkeypatch.delenv("ZENAS_EXTERNAL_CITATOR_ENABLED", raising=False)
    citations = [rows("opinions.json")[0]["citation"]]
    assert asyncio.run(external_treatment(citations, unexpected)) == []
    monkeypatch.setenv("ZENAS_EXTERNAL_CITATOR_ENABLED", "true")
    async def provider(request):
        assert request == citations
        return [{"citation": request[0], "treatment": "affirmed"}]
    assert asyncio.run(external_treatment(citations, provider))[0]["treatment"] == "affirmed"



@pytest.mark.asyncio
@pytest.mark.parametrize(("score", "delivered"), [(0, False), (.6, True)])
async def test_answer_fetches_missing_opinion_and_gates_release(monkeypatch, transport, score, delivered):
    from agents.zenas.core import answer_verification
    from agents.zenas.core.service import answer_question
    from agents.zenas.core.store import MemoryStore as MatterStore

    lookup = rows("import-lookup.json")
    citation = lookup[0]["citation"]
    quote = rows("import-opinion.json")["plain_text"].split(". ")[0] + "."
    claim = rows("holdout.json")[1]["claim"] if not delivered else quote
    posted = []
    def handle(request):
        if request.method == "POST":
            posted.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json=lookup)
        if request.url.path.endswith("/search/"):
            return httpx.Response(200, content=(DATA.parent / "courtlistener/search-v4-page.json").read_bytes())
        return httpx.Response(200, json=rows("import-opinion.json"))

    monkeypatch.setattr(answer_verification, "open_lookup", transport(handle, []))

    class Route:
        async def complete(self, messages, *, task_type, provider):
            if task_type == "zenas.rule_card":
                assert quote in messages[0]["content"]
                data = {"elements": [{"id": "issue", "test": claim, "quote": quote, "citation": citation}],
                        "decision_table": [{"element_id": "issue", "when": {"asked": "yes"}, "finding": "met"}]}
            else:
                assert task_type == "zenas.apply"
                payload = json.loads(messages[0]["content"].split("Evidence:\n")[1])
                assert payload["proposition"] == claim and quote in payload["passages"][0]
                data = {"score": score, "index": 0}
            return {"content": json.dumps(data), "cost_usd": 0}

    tenant = "00000000-0000-0000-0000-000000000001"
    ladder, store = LadderMemory(), MatterStore()
    await ladder.register_tenant(tenant, "us-east")
    matter = await store.add_matter({"tenant_id": tenant, "title": citation})
    answer = await answer_question(store, ladder, Route(), tenant_id=tenant, home_region="us-east",
                                   box_region="us-east", jurisdiction="us", matter_id=matter["id"],
                                   question=f"What did {citation} decide about this commercial dispute in the United States?",
                                   passages=[], features={"asked": "yes"}, pool=MemoryStore(home_region="us-east"))
    assert posted == [{"text": [citation]}], answer
    assert answer["ok"] is delivered and answer["delivered"] is delivered, answer
    assert len(store.documents) == int(delivered)
    evidence = answer["memo" if delivered else "citation_verification"]
    results = evidence["citation_verification"]["support"] if delivered else evidence["support"]
    assert results[0]["verdict"] == (PART if delivered else FAIL)
    assert quote in results[0]["passage"]


def test_published_page_survives_opinion_ingestion():
    from agents.zenas.pool.adapters.cases import _paragraphs, opinion_payload_text
    from agents.zenas.core.case_support import deterministic
    row = rows("opinions.json")[0]
    html = f'<p><span class="page-label" data-label="{row["page"]}">*{row["page"]}</span>{row["text"]}</p>'
    text = opinion_payload_text({"plain_text": row["text"], "html_with_citations": html})
    section, = _paragraphs(text)
    assert section.path == f'p. {row["page"]}'
    stored = {k: v for k, v in row.items() if k != "page"}
    ref, = references(f'{row["citation"]} {section.path}')
    assert ref.pin == str(row["page"])
    passages, problem = deterministic(ref, row["text"], [{**stored, "path": section.path, "text": section.text}])
    assert not problem and passages[0]["passage"] == row["text"]
