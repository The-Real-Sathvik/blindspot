"""Read-only, bounded counterevidence screening for provisional gap candidates.

This is intentionally not a novelty validator.  It prepares targeted search
queries and classifies only what candidate metadata explicitly supports.  No
network calls, model calls, or database writes occur in this module.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.models.research import (AutomatedProvisionalGap, AutomatedProvisionalGapReference,
    ClaimEvidence, ExtractedClaim, NoveltyChallenge, NoveltyChallengeCandidate, Paper, ResearchJob)
from app.services.openalex import NormalizedWork


MAX_QUERIES = 3
MAX_RESULTS_PER_QUERY = 10
MAX_SCREENED_CANDIDATES = 20
VERSION = "novelty-challenge-v1"
SCREENING_EVIDENCE_VERSION = "novelty-screening-evidence-v1"
OUTCOMES = frozenset({"addressed", "partially_addressed", "no_clear_match", "inconclusive"})
_STOP = frozenset("the a an and or of for in on to with from by this that these those study studies research gap limitation method methods approach approaches model models evaluation".split())
_SOLUTION = re.compile(r"\b(?:address(?:es|ed|ing)?|mitigat(?:e|es|ed|ing)|overcom(?:e|es|ing)|improv(?:e|es|ed|ing)|"
                       r"reduc(?:e|es|ed|ing)|solv(?:e|es|ed|ing)|achiev(?:e|es|ed|ing)|evaluat(?:e|es|ed|ing)|"
                       r"demonstrat(?:e|es|ed|ing))\b", re.I)
_SYNONYMS = {
    "lora": ("lora", "low-rank adaptation", "low rank adaptation"),
    "non-iid": ("non-iid", "non iid", "nonidentically distributed"),
    "heterogeneous": ("heterogeneous", "non-uniform", "nonuniform"),
    "graph": ("graph", "graph neural network", "graph-based"),
}


@dataclass(frozen=True)
class SupportingSource:
    paper_id: str
    title: str
    publication_year: int | None
    doi: str | None
    arxiv_id: str | None
    openalex_id: str | None
    claim_id: str
    evidence_id: str
    quotation: str


@dataclass(frozen=True)
class NoveltyChallengeInput:
    gap_id: str
    gap_statement: str
    topic: str
    supporting_sources: tuple[SupportingSource, ...]


@dataclass(frozen=True)
class ScreenedCandidate:
    title: str
    doi: str | None
    arxiv_id: str | None
    openalex_id: str | None
    publication_year: int | None
    source_url: str | None
    matched_concepts: tuple[str, ...]
    evidence_kind: str  # abstract or metadata_only
    reason: str
    evidence_limitations: str
    outcome: str
    published_after_sources: bool | None
    screening_evidence: dict[str, Any]


@dataclass(frozen=True)
class NoveltyChallengeResult:
    queries: tuple[str, ...]
    candidates: tuple[ScreenedCandidate, ...]
    outcome: str
    limitation: str
    search_error: str | None = None


class NoveltySearchSource(Protocol):
    """Existing OpenAlex/arXiv adapters can implement this small read-only API."""

    def search(self, query: str, *, limit: int) -> list[NormalizedWork]: ...


class ExistingDiscoveryNoveltySource:
    """Read-only adapter over the existing bounded OpenAlex and arXiv clients."""
    def __init__(self, openalex_source, arxiv_client) -> None:
        self._openalex_source, self._arxiv_client = openalex_source, arxiv_client
        self.last_partial_failure = False

    def search(self, query: str, *, limit: int) -> list[NormalizedWork]:
        # The per-query budget is shared across sources, not multiplied by
        # them: five records from each keeps the total at the advertised ten.
        openalex_limit = (limit + 1) // 2
        arxiv_limit = limit - openalex_limit
        self.last_partial_failure = False
        works = []
        try:
            works.extend(record.work for record in self._openalex_source.search(query, limit=openalex_limit))
        except Exception:
            self.last_partial_failure = True
        try:
            arxiv = self._arxiv_client.search(query, limit=arxiv_limit)
        except Exception:
            self.last_partial_failure = True
            arxiv = []
        for item in arxiv:
            year = int(item.published_at[:4]) if item.published_at and item.published_at[:4].isdigit() else None
            works.append(NormalizedWork(f"arxiv:{item.canonical_id}", item.title, item.doi, year, item.authors,
                                        item.abstract, item.abstract_url,
                                        {"arxiv_id": item.canonical_id, "arxiv_pdf_link": item.pdf_url}, "preprint"))
        if not works and self.last_partial_failure:
            raise RuntimeError("all novelty metadata sources failed")
        return works


def load_input(session: Session, gap_id: str) -> NoveltyChallengeInput:
    """Load immutable source references for a saved provisional gap; never writes."""
    gap = session.get(AutomatedProvisionalGap, gap_id)
    if gap is None:
        raise ValueError("Unknown provisional gap.")
    job = session.get(ResearchJob, gap.research_job_id)
    if job is None:
        raise ValueError("Gap has no research job.")
    rows = (session.query(AutomatedProvisionalGapReference, Paper, ExtractedClaim, ClaimEvidence)
            .join(Paper, Paper.id == AutomatedProvisionalGapReference.paper_id)
            .join(ExtractedClaim, ExtractedClaim.id == AutomatedProvisionalGapReference.claim_id)
            .join(ClaimEvidence, ClaimEvidence.id == AutomatedProvisionalGapReference.claim_evidence_id)
            .filter(AutomatedProvisionalGapReference.gap_id == gap.id,
                    AutomatedProvisionalGapReference.role == "supporting").all())
    sources = tuple(SupportingSource(paper.id, paper.title, paper.publication_year, paper.doi, paper.arxiv_id, paper.openalex_id, claim.id, evidence.id,
                                    evidence.quotation_text) for _reference, paper, claim, evidence in rows)
    if len({source.paper_id for source in sources}) < 2:
        raise ValueError("A novelty challenge needs the gap's two-paper supporting provenance.")
    return NoveltyChallengeInput(gap.id, gap.statement, job.topic, sources)


def build_queries(item: NoveltyChallengeInput) -> tuple[str, ...]:
    """Produce at most three targeted queries without replacing required concepts."""
    gap = _clean(item.gap_statement)
    topic = _clean(item.topic)
    concepts = _concepts(f"{gap} {topic}")
    queries = [gap]
    if topic:
        queries.append(_clean(f"{topic} {' '.join(concepts[:4])}"))
    synonym = _synonym_query(gap)
    if synonym != gap:
        queries.append(synonym)
    elif concepts:
        queries.append(_clean(f"{' '.join(concepts[:6])} empirical evaluation"))
    seen: set[str] = set()
    result: list[str] = []
    for query in queries:
        key = query.casefold()
        if query and key not in seen:
            result.append(query); seen.add(key)
        if len(result) == MAX_QUERIES:
            break
    return tuple(result)


def challenge(item: NoveltyChallengeInput, source: NoveltySearchSource) -> NoveltyChallengeResult:
    """Bounded, read-only search and conservative metadata screening."""
    queries = build_queries(item)
    found: list[NormalizedWork] = []
    errors = []
    for query in queries:
        try:
            found.extend(source.search(query, limit=MAX_RESULTS_PER_QUERY))
            if getattr(source, "last_partial_failure", False):
                errors.append(query)
        except Exception:
            errors.append(query)
    if errors and not found:
        return NoveltyChallengeResult(queries, (), "inconclusive",
                                      "The bounded counterevidence search failed; absence of results is not novelty evidence.",
                                      "search_unavailable")
    originals = {source.openalex_id for source in item.supporting_sources if source.openalex_id}
    original_keys = {_key_from_source(source) for source in item.supporting_sources}
    unique: list[NormalizedWork] = []
    seen: set[tuple[str, str]] = set()
    for work in found:
        key = _work_key(work)
        if key in seen or key in original_keys or work.openalex_id in originals:
            continue
        seen.add(key); unique.append(work)
        if len(unique) == MAX_SCREENED_CANDIDATES:
            break
    screened = tuple(_screen(work, item) for work in unique)
    if not screened:
        outcome = "inconclusive" if errors else "no_clear_match"
        limitation = ("The bounded counterevidence search was incomplete; absence of retained results is not novelty evidence."
                      if errors else "No sufficiently close evidence was found within the bounded metadata search; this is not proof of novelty.")
        return NoveltyChallengeResult(queries, (), outcome, limitation, "search_incomplete" if errors else None)
    outcomes = {candidate.outcome for candidate in screened}
    if "addressed" in outcomes:
        overall = "addressed"
    elif "partially_addressed" in outcomes:
        overall = "partially_addressed"
    elif outcomes == {"inconclusive"}:
        overall = "inconclusive"
    else:
        overall = "no_clear_match"
    limitation = "Screening uses bounded title/abstract metadata; full-text review is required before any novelty conclusion."
    if errors:
        limitation = "The bounded search was incomplete; " + limitation
    return NoveltyChallengeResult(queries, screened, overall, limitation, "search_incomplete" if errors else None)


def persist(session: Session, gap_id: str, result: NoveltyChallengeResult) -> NoveltyChallenge:
    """Persist a screening record once, without changing the provisional gap itself."""
    existing = (session.query(NoveltyChallenge).filter(NoveltyChallenge.gap_id == gap_id,
                NoveltyChallenge.challenge_version == VERSION).one_or_none())
    if existing is not None:
        return existing
    status = "failed" if result.search_error == "search_unavailable" else ("incomplete" if result.search_error else "completed")
    row = NoveltyChallenge(gap_id=gap_id, challenge_version=VERSION, search_status=status, outcome=result.outcome,
                           queries=list(result.queries), limitation=result.limitation, error_code=result.search_error)
    session.add(row); session.flush()
    for candidate in result.candidates:
        session.add(NoveltyChallengeCandidate(challenge=row, identity_key=_candidate_key(candidate), title=candidate.title,
            doi=candidate.doi, arxiv_id=candidate.arxiv_id, openalex_id=candidate.openalex_id,
            publication_year=candidate.publication_year, source_url=candidate.source_url,
            matched_concepts=list(candidate.matched_concepts), evidence_kind=candidate.evidence_kind,
            screening_reason=candidate.reason, evidence_limitations=candidate.evidence_limitations,
            screening_evidence=candidate.screening_evidence, screening_evidence_version=SCREENING_EVIDENCE_VERSION,
            outcome=candidate.outcome, published_after_sources=candidate.published_after_sources))
    return row


def _screen(work: NormalizedWork, item: NoveltyChallengeInput) -> ScreenedCandidate:
    raw_abstract = work.abstract
    abstract = (raw_abstract or "").strip()
    concepts = _concepts(f"{item.gap_statement} {item.topic}")
    text = f"{work.title} {abstract}".casefold()
    matched = tuple(concept for concept in concepts if _matches_concept(concept, text))
    latest_source_year = max((source.publication_year for source in item.supporting_sources if source.publication_year), default=None)
    after = None if work.publication_year is None or latest_source_year is None else work.publication_year > latest_source_year
    if not abstract:
        outcome, reason = "inconclusive", "Only title/identifier metadata is available; it cannot demonstrate experimental coverage."
    # Two broad tokens (for example, "federated" and "LoRA") are not enough
    # to establish that a constrained gap is addressed. Require several
    # preserved concepts plus explicit intervention/evaluation language.
    elif len(matched) >= 4 and _SOLUTION.search(abstract):
        outcome, reason = "addressed", "The abstract matches multiple gap concepts and explicitly reports an intervention or evaluation."
    elif matched and _SOLUTION.search(abstract):
        outcome, reason = "partially_addressed", "The abstract explicitly addresses one matching concept, but does not establish coverage of the complete gap."
    elif matched:
        outcome, reason = "inconclusive", "Concept overlap exists, but the abstract does not demonstrate a solution or experimental coverage."
    else:
        outcome, reason = "no_clear_match", "No essential gap concept is present in the available metadata."
    abstract_state = ("missing" if raw_abstract is None else "empty" if not abstract else "complete_as_returned")
    provenance = {"source": "arxiv" if work.openalex_id.startswith("arxiv:") else "openalex",
                  "source_record_id": work.openalex_id, "landing_page_url": work.landing_page_url,
                  "abstract_state": abstract_state, "abstract_text": raw_abstract,
                  "abstract_truncated": None,
                  "note": "The source adapter does not expose truncation metadata; null means unknown."}
    return ScreenedCandidate(work.title, work.doi, _arxiv_id(work), work.openalex_id, work.publication_year,
                             work.landing_page_url, matched, "abstract" if abstract else "metadata_only", reason,
                             "Abstract-level screening cannot establish full experimental scope." if abstract else "No abstract was available.",
                             outcome, after, provenance)


def _concepts(text: str) -> tuple[str, ...]:
    words = [word for word in re.findall(r"[a-z][a-z0-9-]{2,}", text.casefold()) if word not in _STOP]
    # Ordered single concepts are intentionally conservative.  They preserve
    # the user's vocabulary rather than creating broad topical substitutes.
    return tuple(dict.fromkeys(words))


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def _matches_concept(concept: str, text: str) -> bool:
    return any(alias in text for alias in _SYNONYMS.get(concept, (concept,)))


def _synonym_query(gap: str) -> str:
    result = gap
    # One explicit alternative preserves all other constraints, avoiding a
    # broad query expansion that could turn a counterexample search into topic drift.
    if re.search(r"\blora\b", result, re.I):
        result = re.sub(r"\blora\b", "low-rank adaptation", result, count=1, flags=re.I)
    return _clean(result)


def _work_key(work: NormalizedWork) -> tuple[str, str]:
    if work.doi:
        return ("doi", work.doi.casefold().removeprefix("https://doi.org/"))
    arxiv = _arxiv_id(work)
    if arxiv:
        return ("arxiv", arxiv.casefold())
    return ("openalex", work.openalex_id.casefold())


def _key_from_source(source: SupportingSource) -> tuple[str, str]:
    if source.doi:
        return ("doi", source.doi.casefold().removeprefix("https://doi.org/"))
    if source.arxiv_id:
        return ("arxiv", source.arxiv_id.casefold())
    if source.openalex_id:
        return ("openalex", source.openalex_id.casefold())
    # Title matching is deliberately not used as an identity assertion.
    return ("local", source.paper_id.casefold())


def _arxiv_id(work: NormalizedWork) -> str | None:
    value = work.open_access_metadata.get("arxiv_id") if isinstance(work.open_access_metadata, dict) else None
    return value if isinstance(value, str) and value else None


def _candidate_key(candidate: ScreenedCandidate) -> str:
    if candidate.doi:
        return "doi:" + candidate.doi.casefold().removeprefix("https://doi.org/")
    if candidate.arxiv_id:
        return "arxiv:" + candidate.arxiv_id.casefold()
    return "openalex:" + (candidate.openalex_id or candidate.title).casefold()
