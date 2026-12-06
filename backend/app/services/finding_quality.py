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
