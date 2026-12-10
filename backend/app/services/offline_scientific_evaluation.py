"""Pure helpers for the read-only Phase 5A scientific evaluation package.

This module deliberately does not score scientific meaning.  It makes the
selection and denominator rules reproducible, leaving semantic, type,
relevance, and gap judgements blank for an independent reviewer.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Iterable
from collections import Counter


DEVELOPMENT = "development"
HELD_OUT = "held_out"
OBSERVATIONAL = "historical_observational"


@dataclass(frozen=True)
class EvaluationMetric:
    name: str
    numerator: int | None
    denominator: int | None
    label_source: str
    subset: str
    note: str = ""

    def as_dict(self) -> dict:
        value = None if not self.denominator else round((self.numerator or 0) / self.denominator, 4)
        return {**asdict(self), "value": value,
                "measured": self.numerator is not None and self.denominator is not None}


def stable_order(identifier: str) -> str:
    """Stable pseudo-random ordering without a mutable RNG or model call."""
    return sha256(identifier.encode("utf-8")).hexdigest()


def evaluation_subset(source_document_id: str, development_document_ids: set[str], held_out_document_ids: set[str]) -> str:
    """Never upgrade an old record into independent held-out evaluation."""
    if source_document_id in held_out_document_ids:
        return HELD_OUT
    if source_document_id in development_document_ids:
        return DEVELOPMENT
    return OBSERVATIONAL


def frozen_sample(rows: Iterable[dict], *, per_job_limit: int = 3, include_flagged: bool = True) -> list[dict]:
    """Select a bounded, repeatable review sample without using outcome scores.

    Rows must include ``job_id``, ``case_id`` and optionally ``flagged``.  A
    flagged row (for example non-supported automated assessment) is retained
    in addition to the per-job quota, so the packet contains hard negatives.
    """
    if per_job_limit < 1:
        raise ValueError("per_job_limit must be positive")
    rows = list(rows)
    ids = [row["case_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("evaluation case identifiers must be unique")
    # Flagged rows are an audited hard-negative oversample.  They must not
    # consume the ordinary per-job quota merely because their hash sorts first.
    flagged = [row for row in rows if include_flagged and bool(row.get("flagged"))]
    ordinary = [row for row in rows if not (include_flagged and bool(row.get("flagged")))]
    selected: list[dict] = list(flagged)
    counts: dict[str, int] = {}
    for row in sorted(ordinary, key=lambda row: (row["job_id"], stable_order(row["case_id"]))):
        job_id = row["job_id"]
        if counts.get(job_id, 0) < per_job_limit:
            selected.append(row)
            counts[job_id] = counts.get(job_id, 0) + 1
    return sorted(selected, key=lambda row: (row["job_id"], stable_order(row["case_id"])))


def sampling_counts(rows: Iterable[dict], selected: Iterable[dict]) -> dict[str, int]:
    """Expose ordinary/flagged denominators so oversampling is never hidden."""
    rows, selected = list(rows), list(selected)
    return {
        "eligible_total": len(rows),
        "eligible_flagged": sum(bool(row.get("flagged")) for row in rows),
        "eligible_ordinary": sum(not bool(row.get("flagged")) for row in rows),
        "selected_total": len(selected),
        "selected_flagged": sum(bool(row.get("flagged")) for row in selected),
        "selected_ordinary": sum(not bool(row.get("flagged")) for row in selected),
    }


def gap_case_id(gap_id: str) -> str:
    """The stable public identifier used by every offline gap-review export."""
    if not gap_id:
        raise ValueError("gap id is required")
    return f"gap:{gap_id}"


def validate_gap_packet(cases: Iterable[dict]) -> None:
    """Fail closed on duplicate or silently incomplete review cases.

    A missing historical record is valid only when declared in
    ``missing_evidence_flags``; an exporter must not silently omit it.
    """
    cases = list(cases)
    ids = [case["gap_case_id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("gap review case identifiers must be unique")
    for case in cases:
        if case["gap_case_id"] != gap_case_id(case["gap_id"]):
            raise ValueError("gap review case identity mismatch")
        if not case.get("references") and "no_saved_references" not in case.get("missing_evidence_flags", []):
            raise ValueError("gap with no references must declare missing evidence")
        for reference in case.get("references", []):
            flags = reference.get("missing_evidence_flags", [])
            if "missing_saved_reference" in flags:
                continue
            if not reference.get("quote_matches_chunk") and "quotation_mismatch" not in flags:
                raise ValueError("quotation mismatch must remain explicit")


def gap_missing_evidence_flags(*, recorded_comparability: dict | None, novelty_challenges: Iterable[dict]) -> list[str]:
    """Describe missing validation stages without changing a gap's scientific status.

    A completed bounded search with ``no_clear_match`` is evidence of a search
    outcome, not missing novelty evaluation.  Legacy v1 comparison diagnostics
    are retained but cannot be represented as a current structured-v2 record.
    """
    flags: list[str] = []
    challenges = list(novelty_challenges)
    if not challenges:
        flags.append("novelty_not_evaluated")
    if recorded_comparability is None:
        flags.append("comparability_not_recorded")
    elif recorded_comparability.get("version") == "comparability-v1":
        flags.append("legacy_comparability_only")
    return flags


def aggregate_gap_missing_flags(cases: Iterable[dict]) -> dict[str, int]:
    """Deterministic flag counts across case and reference-level evidence."""
    counts: Counter[str] = Counter()
    for case in sorted(cases, key=lambda item: item["gap_case_id"]):
        counts.update(case.get("missing_evidence_flags", []))
        for reference in case.get("references", case.get("supporting_evidence", [])):
            counts.update(reference.get("missing_evidence_flags", []))
    return dict(sorted(counts.items()))


def novelty_case_id(candidate_id: str) -> str:
    """Stable reviewer identity for a persisted novelty candidate."""
    if not candidate_id:
        raise ValueError("novelty candidate id is required")
    return f"novelty:{candidate_id}"


def validate_novelty_packet(cases: Iterable[dict]) -> None:
    """Check identity and parent-gap provenance before a blinded export."""
    cases = list(cases)
    ids = [case["novelty_case_id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("novelty review case identifiers must be unique")
    for case in cases:
        if case["novelty_case_id"] != novelty_case_id(case["candidate_id"]):
            raise ValueError("novelty review case identity mismatch")
        if not case.get("parent_gap_id") or not case.get("research_topic") or not case.get("proposed_gap_statement"):
            raise ValueError("novelty review case is missing parent-gap provenance")


def novelty_metric_ledger(cases: Iterable[dict]) -> list[dict]:
    """Compute only reviewer-labelled metrics; blank packets remain unmeasured."""
    cases = list(cases)
    labels = [case.get("reviewer_labels", {}) for case in cases]
    relevance = [label.get("prior_work_relevance") for label in labels if label.get("prior_work_relevance")]
    coverage = [label.get("gap_coverage") for label in labels if label.get("gap_coverage")]
    predicted_addressed = [case for case in cases if case.get("system_screening_outcome") == "addressed"]
    labelled_predicted = [case for case in predicted_addressed if case.get("reviewer_labels", {}).get("gap_coverage")]
    relevant = sum(value in {"directly_relevant", "partially_relevant"} for value in relevance)
    false_positive = sum(case["reviewer_labels"]["gap_coverage"] == "not_addressed" for case in labelled_predicted)
    return [
        metric("relevant_candidate_precision", relevant if relevance else None, len(relevance) if relevance else None,
               label_source="independent reviewer labels" if relevance else "independent reviewer labels absent", subset="saved novelty candidates"),
        metric("false_positive_rate_among_predicted_addressed", false_positive if labelled_predicted else None,
               len(labelled_predicted) if labelled_predicted else None,
               label_source="independent reviewer labels" if labelled_predicted else "independent reviewer labels absent",
               subset="system candidates labelled addressed"),
        metric("gap_coverage_labelled_fraction", len(coverage) if coverage else None, len(cases) if coverage else None,
               label_source="independent reviewer labels" if coverage else "independent reviewer labels absent", subset="saved novelty candidates"),
        metric("gap_coverage_agreement", None, None, label_source="independent reviewer labels absent",
               subset="saved novelty candidates"),
        metric("missing_metadata_rate", sum(bool(case.get("missing_metadata_flags")) for case in cases), len(cases),
               label_source="persisted novelty metadata", subset="saved novelty candidates"),
    ]


def metric(name: str, numerator: int | None, denominator: int | None, *, label_source: str, subset: str, note: str = "") -> dict:
    """Represent unavailable labels explicitly rather than manufacturing accuracy."""
    if (numerator is None) != (denominator is None):
        raise ValueError("metric numerator and denominator must both be present or absent")
    if denominator is not None and denominator < 0:
        raise ValueError("metric denominator cannot be negative")
    return EvaluationMetric(name, numerator, denominator, label_source, subset, note).as_dict()
