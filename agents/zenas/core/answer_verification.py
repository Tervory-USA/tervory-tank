"""Existence and support checks shared by Ask and memo composition."""
from __future__ import annotations

import re

import httpx

from agents.zenas.core.case_support import FAIL, metadata_matches, support
from agents.zenas.core.engine import citation_hits
from agents.zenas.core.precedent import external_treatment, unverified_note
from agents.zenas.pool.case_references import CaseReference, case_name_matches, references
from agents.zenas.pool.citation_lookup import LookupUnavailable, UNAVAILABLE, ingest_opinion, open_lookup

_NETWORK = (LookupUnavailable, httpx.HTTPError, ValueError, TypeError, KeyError)


def sentences(text):
    """Keep reporter periods and pin cites inside their sentence."""
    refs = references(text)
    protected = [(r.start, r.end) for r in refs]
    cuts = [0]
    for match in re.finditer(r'(?:[!?]|\.(?=\s+[A-Z“"]|\s*$))\s*|\n+', text):
        if not any(start <= match.start() < end for start, end in protected):
            cuts.append(match.end())
    cuts.append(len(text))
    for left, right in zip(cuts, cuts[1:]):
        sentence = text[left:right].strip()
        if sentence:
            yield sentence, [r for r in refs if left <= r.start < right]


def propositions(text):
    previous = ""
    for sentence, refs in sentences(text):
        for ref in refs:
            claim = sentence
            if previous and re.match(r"^(?:See\b|Id\.|Ibid\.)", sentence):
                claim = previous + " " + sentence
            yield ref, claim
        previous = sentence


class AnswerVerification:
    def __init__(self, pool, passages, jurisdiction, *, lookup_factory=None):
        self.pool = pool
        self.passages = list(passages)
        self.jurisdiction = jurisdiction
        self.lookup_factory = lookup_factory or open_lookup
        self.read = set()
        self.lookups = {}

    async def _local(self, citation):
        from agents.zenas.core.service import _passages_from_pool
        rows = await _passages_from_pool(self.pool, citation=citation, jurisdiction=self.jurisdiction,
                                         query="", as_at=None, level=None, kind=None)
        existing = {(r.get("doc_id"), r.get("version_id"), r.get("text")) for r in self.passages}
        self.passages.extend(row for row in rows if (row["doc_id"], row["version_id"], row["text"]) not in existing)

    async def _import(self, client, ref, cluster_id):
        if self.pool is None or getattr(self.pool, "home_region", "") not in {"us", "us-east"}:
            return
        blob = await client.opinion(cluster_id, ref.citation, ref.name)
        if blob:
            if hasattr(self.pool, "ingest_opinion"):
                await self.pool.ingest_opinion(blob)
            else:
                await ingest_opinion(self.pool, blob)
            await self._local(ref.citation)

    async def prepare(self, refs):
        """Retrieve inputs for drafting. Reserve the batch POST for the composed answer."""
        missing = []
        for ref in refs:
            if ref.jurisdiction != self.jurisdiction or ref.citation in self.read:
                continue
            self.read.add(ref.citation)
            if self.pool is not None:
                await self._local(ref.citation)
                if ref.jurisdiction == "us" and not citation_hits(ref.citation, self.passages):
                    missing.append(ref)
        if missing:
            try:
                async with self.lookup_factory() as client:
                    if client:
                        for ref in missing:
                            await self._import(client, ref, None)
            except _NETWORK:
                return

    async def prepare_card(self, question, elements):
        cited = [str(e.get("citation") or "") for e in elements if isinstance(e, dict)]
        refs = [r for cite in cited for r in references(cite)]
        await self.prepare(refs)
        if any(r.jurisdiction == self.jurisdiction == "us" and not citation_hits(r.citation, self.passages)
               for r in refs):
            assertions = [r for item in elements if isinstance(item, dict)
                          for key in ("test", "quote") for r in references(str(item.get(key) or ""))]
            await self.existence(references(question) + refs + assertions)
        # The existing verbatim quote gate accepts an exact library citation.
        # Bind a fully written caption or page to that same source/version.
        for cite in set(cited):
            parsed = references(cite)
            if len(parsed) == 1 and not citation_hits(cite, self.passages):
                ref = parsed[0]
                self.passages.extend([{**row, "citation": cite} for row in citation_hits(ref.citation, self.passages)
                                      if not ref.name or case_name_matches(ref.name, row.get("title") or "")])

    async def existence(self, refs, *, final=False):
        refs = list(dict.fromkeys(refs))
        us = [r for r in refs if r.jurisdiction == self.jurisdiction == "us"]
        pending = list(dict.fromkeys(r.citation for r in us if r.citation not in self.lookups))
        if pending:
            if final:
                pending = list(dict.fromkeys(r.citation for r in us))
            self.lookups.update(dict.fromkeys(pending, {}))
            try:
                async with self.lookup_factory() as client:
                    if client:
                        rows = await client.lookup(pending)
                        self.lookups.update({row["citation"]: row for row in rows
                                             if isinstance(row, dict) and row.get("citation") in pending})
                        for ref in us:
                            cluster = matched_cluster(ref, self.lookups.get(ref.citation, {}))
                            if cluster and not citation_hits(ref.citation, self.passages):
                                await self._import(client, ref, cluster["id"])
            except _NETWORK:
                pass
        records = []
        missing = []
        for ref in refs:
            hits = citation_hits(ref.citation, self.passages)
            row = self.lookups.get(ref.citation, {})
            cluster = matched_cluster(ref, row)
            status = "library"
            if ref in us:
                status = {200: "found", 300: "ambiguous", 400: "invalid", 404: "not found"}.get(
                    row.get("status"), UNAVAILABLE)
            wrong_name = row.get("status") in {200, 300} and not cluster
            if ref.name:
                titles = [hit["title"] for hit in hits if hit.get("title")]
                wrong_name |= bool(titles) and not any(case_name_matches(ref.name, title) for title in titles)
            metadata_ok = any(metadata_matches(ref, hit) for hit in hits)
            if cluster and ref.year and cluster.get("date_filed"):
                metadata_ok &= str(cluster["date_filed"])[:4] == ref.year
            verified = bool(hits) and metadata_ok and not wrong_name
            records.append({"citation": ref.citation, "name": ref.name, "independent": status,
                            "cluster_id": (cluster or {}).get("id"), "name_mismatch": wrong_name,
                            "verified": verified})
            if not verified:
                missing.append(" ".join(filter(None, [ref.name, ref.citation])))
        return records, list(dict.fromkeys(missing))

    async def check(self, card, applied, memo, entail, citator=None):
        claims = []
        for item in card.get("elements", []):
            claim = str(item.get("test") or "")
            cite = str(item.get("citation") or "")
            parsed = references(cite)
            if not parsed and any(p.get("kind") == "case" for p in citation_hits(cite, self.passages)):
                parsed = [CaseReference(cite, self.jurisdiction, 0, len(cite))]
            for ref in parsed:
                for sentence, _ in sentences(claim):
                    claims.append((ref, sentence, item.get("quote", ""), item))
            for text in (claim, str(item.get("quote") or "")):
                claims.extend((ref, sentence, "", {}) for ref, sentence in propositions(text))
        for item in applied:
            for key in ("support", "missing"):
                claims.extend((ref, sentence, "", {}) for ref, sentence in propositions(str(item.get(key) or "")))
        refs = [r for r, *_ in claims] + references(memo["text"])
        records, missing = await self.existence(refs, final=True)
        checked = {"existence": records, "support": []}
        if missing:
            return checked, missing
        if claims and hasattr(self.pool, "opinion_issues"):
            issues = await self.pool.opinion_issues([r["version_id"] for r in self.passages if r.get("version_id")],
                                                    self.jurisdiction)
            for row in self.passages:
                row["issues"] = issues.get(row.get("version_id"), [])
        for ref, claim, quote, proof in claims:
            result = await support(ref, claim, self.passages, entail, quote, proof)
            checked["support"].append(result)
            if result["verdict"] == FAIL:
                missing.append(ref.citation)
        treatments = await external_treatment(list(dict.fromkeys(r.citation for r in refs)), citator)
        if treatments:
            checked["external_treatment"] = treatments
        return checked, list(dict.fromkeys(missing))


def matched_cluster(ref, row):
    clusters = row.get("clusters") or []
    if row.get("status") not in (200, 300):
        return None
    matches = [cluster for cluster in clusters if isinstance(cluster, dict) and cluster.get("id")
               and any(case_name_matches(ref.name, cluster.get(key) or "")
                       for key in ("case_name", "case_name_full") if cluster.get(key))]
    return matches[0] if len(matches) == 1 else None


def refusal(missing, checked):
    unsupported = {r["citation"] for r in checked.get("support", []) if r["verdict"] == FAIL}
    reasons = [cite if cite in unsupported else unverified_note(cite) for cite in missing]
    return {"ok": False, "delivered": False, "citation_verification": checked,
            "reason": " ".join(["could not verify", *reasons])}
