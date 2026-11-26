"""Case references with the identity and pinpoint actually supplied by the writer."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from eyecite import get_citations, resolve_citations
from eyecite.models import FullCaseCitation, IdCitation, ShortCaseCitation, SupraCitation

from agents.zenas.pool.citations import _NEUTRAL_CITE

_SA_REPORT = re.compile(r"\b(\d{4})\s+\(\d+\)\s+SA\s+\d+\s+\(([A-Za-z]{2,6})\)", re.I)
_SA_PIN = re.compile(r"\s*,?\s*(?:at\s+)?(?:para(?:graph)?\.?\s*|\[)(\d+)\]?", re.I)


@dataclass(frozen=True)
class CaseReference:
    citation: str
    jurisdiction: str
    start: int = field(compare=False)
    end: int = field(compare=False)
    name: str = ""
    pin: str = ""
    year: str = ""
    court: str = ""


def references(text: str) -> list[CaseReference]:
    if not text.strip():
        return []
    found = []
    parsed = get_citations(text)
    parents = {}
    for group in resolve_citations(parsed).values():
        parent = next((c for c in group if isinstance(c, FullCaseCitation)), None)
        for item in group:
            parents[id(item)] = parent
    for cite in parsed:
        if not isinstance(cite, (FullCaseCitation, ShortCaseCitation, IdCitation, SupraCitation)):
            continue
        parent = cite if isinstance(cite, FullCaseCitation) else parents.get(id(cite))
        if parent is None and isinstance(cite, IdCitation):
            # An unresolved Id. can also refer to a statute.
            continue
        meta = (parent or cite).metadata
        parties = [getattr(meta, key, "") for key in ("plaintiff", "defendant")]
        name = " v. ".join(parties) if all(parties) else ""
        if not name and parties[1] and parent:
            label_start = parent.full_span()[0]
            if re.search(r"\b(?:In re|Ex parte)\s+$", text[:label_start], re.I):
                name = parties[1]
        start, end = cite.full_span()
        pin = re.sub(r"^p{1,2}\.\s*", "", cite.metadata.pin_cite or "")
        if not pin:
            printed = re.match(r"\s*,?\s*p\.\s*(\d+)\b", text[end:], re.I)
            if printed:
                end += printed.end()
                pin = printed[1]
        found.append(CaseReference((parent or cite).matched_text(), "us", start, end, name,
                                   pin, meta.year or "", meta.court or ""))
    for pattern in (_NEUTRAL_CITE, _SA_REPORT):
        for match in pattern.finditer(text):
            pin = _SA_PIN.match(text, match.end())
            found.append(CaseReference(match[0], "za", match.start(), pin.end() if pin else match.end(),
                                       pin=pin[1] if pin else "", year=match[1], court=match[2].upper()))
    return sorted(found, key=lambda ref: ref.start)


def case_name_matches(cited: str, official: str) -> bool:
    """Compare both parties; allow trailing corporate forms and short official captions."""
    if not cited:
        return True

    def parties(name):
        parts = re.split(r"\s+v(?:s)?\.?\s+", name.casefold())
        aliases = {"bd": "board", "educ": "education", "corp": "corporation", "co": "company",
                   "assn": "association", "dept": "department", "intl": "international"}
        return [[aliases.get(w, w) for w in re.findall(r"[^\W_]+", p)
                 if w not in {"the", "of", "and", "et", "al"}] for p in parts]

    a, b = parties(cited), parties(official)
    if len(a) == len(b) == 1:
        return parties(re.sub(r"^(?:In re|Ex parte)\s+", "", official, flags=re.I)) == a
    return len(a) == len(b) == 2 and all(
        x and y and (x == y[:len(x)] or y == x[:len(y)]) for x, y in zip(a, b, strict=True)
    )
