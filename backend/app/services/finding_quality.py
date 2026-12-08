"""Deterministic, read-only quality gate for cross-paper gap inputs.

This gate is deliberately narrower than semantic review.  It preserves every
source-valid claim, but distinguishes a valid quotation from a sufficiently
self-contained finding for automated cross-paper reasoning.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

from app.models.research import ClaimEvidence, EvidenceChunk, ExtractedClaim
from app.schemas.research import CitationCheckStatus, ClaimType
from app.services.claim_extraction_v4 import type_context_is_plausible


_REFERENT = re.compile(r"^\s*(?:it|this|that|these|those|our\s+(?:approach|method|model)|the\s+(?:model|dataset))\b", re.I)
_GENERIC_RESULT = re.compile(r"\b(?:better|improved?|higher|stronger)\s+(?:generalization|performance|results?)\b", re.I)
_NUMBER_OR_METRIC = re.compile(r"\b\d+(?:\.\d+)?%?\b|\b(?:accuracy|f1|precision|recall|auc|bleu|rouge|bertscore|latency|throughput)\b", re.I)
_PDF_ARTIFACT = re.compile(r"\b(?:ACM\s+Trans\.|IEEE\s+Trans\.|Publication\s+date:|Vol\.\s*\d+\s*,\s*No\.\s*\d+|Article\s+\d+)", re.I)
_NEGATION = re.compile(r"\b(?:without|no|not|lacking|absence\s+of)\s+$", re.I)


@dataclass(frozen=True)
class TopicRelevance:
    """A deterministic, local relevance label; never a semantic-support verdict."""
    status: str  # directly_relevant, partially_relevant, off_topic, uncertain
    matched_concepts: tuple[str, ...]
    missing_concepts: tuple[str, ...]


_TOPIC_FAMILIES = (
    ("graph-based methods", ("graph neural", "graph convolution", "graph attention", "graphsage", "heterographsage", "gnn")),
    ("misinformation", ("misinformation", "fake news", "disinformation")),
    ("multilingual", ("multilingual", "cross lingual", "cross-lingual")),
    ("social media", ("social media", "social network", "social platform", "twitter", "reddit", "tweet")),
    ("detection", ("detection", "detect", "classification", "classifier")),
    ("federated learning", ("federated learning", "federated")),
    ("lora", ("lora", "low rank adaptation", "low-rank adaptation")),
    ("non-iid / heterogeneous clients", ("non iid", "non-iid", "heterogeneous client", "client heterogeneity")),
    ("retrieval-augmented generation", ("retrieval augmented generation", "retrieval-augmented generation", "rag")),
    ("citation faithfulness", ("citation faithfulness", "citation attribution", "citation consistency")),
)


def _normal(text: str) -> str:
    return " " + re.sub(r"[-_/]+", " ", text.casefold()) + " "


def _contains_positive(text: str, aliases: tuple[str, ...]) -> bool:
    normalized = _normal(text)
    for alias in aliases:
        expression = re.compile(r"(?<![a-z0-9])" + re.escape(_normal(alias).strip()) + r"(?![a-z0-9])")
        for match in expression.finditer(normalized):
            if not _NEGATION.search(normalized[max(0, match.start() - 36):match.start()]):
                return True
    return False


def _topic_families(topic: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    families = tuple((name, aliases) for name, aliases in _TOPIC_FAMILIES if _contains_positive(topic, aliases))
    if families:
        return families
    # Broad or unfamiliar topics remain uncertain rather than being silently
    # treated as mismatches.  The fallback is intentionally small and literal.
    words = tuple(dict.fromkeys(re.findall(r"[a-z][a-z0-9]{3,}", topic.casefold())))[:4]
    return tuple((word, (word,)) for word in words)


def classify_topic_relevance(topic: str, paper_title: str | None, paper_abstract: str | None,
                             claim_text: str, quotation_text: str) -> TopicRelevance:
    """Classify one finding against the original question without rewriting it.

    A direct finding need not repeat every topic word: its paper metadata may
    establish stable scope while the exact cited passage supplies a particular
    result, method, limitation, or dataset.  It must nevertheless cover every
    detected critical facet across those two sources and touch at least one
    facet in the finding itself.  This keeps unrelated in-paper background out
    of cross-paper reasoning.
    """
    families = _topic_families(topic)
    if not families:
        return TopicRelevance("uncertain", (), ())
    context = " ".join(part for part in (paper_title, paper_abstract) if isinstance(part, str))
    finding = " ".join((claim_text or "", quotation_text or ""))
    in_context = {name for name, aliases in families if _contains_positive(context, aliases)}
    in_finding = {name for name, aliases in families if _contains_positive(finding, aliases)}
    covered = in_context | in_finding
    names = tuple(name for name, _aliases in families)
    missing = tuple(name for name in names if name not in covered)
    if not in_finding:
        status = "off_topic"
    elif not missing:
        status = "directly_relevant"
    elif len(covered) >= 2:
        status = "partially_relevant"
    else:
        status = "uncertain"
    return TopicRelevance(status, tuple(name for name in names if name in covered), missing)


@dataclass(frozen=True)
class FindingQuality:
    provenance_valid: bool
    gap_eligible: bool
    codes: tuple[str, ...]
    context_available: bool
    context_page: int | None
    context_excerpt: str | None


def evaluate(claim: ExtractedClaim, evidence: ClaimEvidence, chunk: EvidenceChunk,
             same_page_chunks: Iterable[EvidenceChunk] = ()) -> FindingQuality:
    """Assess deterministic usability without changing a claim or quotation.

    Adjacent stored page text is examined only to record whether context is
    available.  It never rewrites the claim, quotation, or source offsets.
    """
    exact_quote = chunk.text[evidence.quote_start_offset:evidence.quote_end_offset]
    provenance = (
        evidence.evidence_chunk_id == chunk.id
        and evidence.quotation_text == exact_quote
        and evidence.quotation_status is CitationCheckStatus.VALID
        and evidence.source_location_status is CitationCheckStatus.VALID
        and chunk.source_document_id == chunk.source_document.id
        and claim.paper_id == chunk.source_document.paper_id
    )
    page_parts = [item.text for item in same_page_chunks if item.source_document_id == chunk.source_document_id
                  and item.page_number == chunk.page_number]
    page_context = "\n".join(page_parts)
    excerpt = page_context[:1200] if page_context else None
    codes: list[str] = []
    statement = claim.claim_text.strip()
    if not provenance:
        codes.append("provenance_invalid")
    if _PDF_ARTIFACT.search(statement) or _PDF_ARTIFACT.search(evidence.quotation_text):
        codes.append("pdf_layout_artifact")
    if claim.claim_type is ClaimType.FUTURE_DIRECTION and not type_context_is_plausible(claim.claim_type, statement):
        codes.append("finding_type_context_mismatch")
    if claim.claim_type in {ClaimType.DATASET, ClaimType.RESULT} and _REFERENT.search(statement):
        codes.append("missing_referent")
    if claim.claim_type is ClaimType.RESULT and _GENERIC_RESULT.search(statement) and not _NUMBER_OR_METRIC.search(statement):
        codes.append("vague_result_context")
    return FindingQuality(
        provenance_valid=provenance,
        gap_eligible=not codes,
        codes=tuple(codes),
        context_available=bool(page_context),
        context_page=chunk.page_number if page_context else None,
        context_excerpt=excerpt,
    )
