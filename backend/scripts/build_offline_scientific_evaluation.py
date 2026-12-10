"""Build Phase 5A's read-only, reproducible scientific-evaluation package.

The builder copies SQLite using its online backup API and writes only under
``data/reports/offline_scientific_evaluation``.  It does not call providers,
download sources, score scientific meaning, or update historical records.

Run from ``backend``:
    ..\\.venv\\Scripts\\python.exe scripts\\build_offline_scientific_evaluation.py
"""
from __future__ import annotations

import csv
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services.offline_scientific_evaluation import (  # noqa: E402
    DEVELOPMENT, HELD_OUT, OBSERVATIONAL, evaluation_subset, frozen_sample, gap_case_id, metric, sampling_counts,
    aggregate_gap_missing_flags, gap_missing_evidence_flags, novelty_case_id, novelty_metric_ledger,
    validate_gap_packet, validate_novelty_packet,
)

OUT = ROOT / "data" / "reports" / "offline_scientific_evaluation"
SNAPSHOT = ROOT / "data" / "trial" / "offline_scientific_evaluation_snapshot.db"
ANNOTATIONS = BACKEND / "tests" / "fixtures" / "claim_extraction_reference_annotations_phase_4b_3a_v2.json"
VERSION = "phase-5a-offline-v1"


def snapshot(source: Path) -> Path:
    """Copy a database without mutating it; fail rather than use a live connection."""
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    target_connection = sqlite3.connect(SNAPSHOT)
    try:
        source_connection.backup(target_connection)
    finally:
        target_connection.close()
        source_connection.close()
    return SNAPSHOT


def write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def annotation_document_sets(path: Path) -> tuple[set[str], set[str]]:
    values = json.loads(path.read_text(encoding="utf-8"))
    development = {item["source_document_id"] for item in values if item["dataset_split"] == DEVELOPMENT}
    held_out = {item["source_document_id"] for item in values if item["dataset_split"] == HELD_OUT}
    if development & held_out:
        raise ValueError("annotation documents cannot appear in both development and held-out sets")
    return development, held_out


def build(db_path: Path) -> dict:
    from sqlalchemy import func, inspect, select
    from app.db.session import create_session_factory, create_sqlite_engine
    from app.models.research import (AutomatedProvisionalGap, AutomatedSemanticAssessment, ClaimEvidence,
                                     EvidenceChunk, ExtractedClaim, ModelRun, NoveltyChallenge,
                                     NoveltyChallengeCandidate, Paper, ResearchJob, ResearchJobPaper, SourceDocument)
    from app.schemas.research import AgentRole, CitationCheckStatus

    OUT.mkdir(parents=True, exist_ok=True)
    development_documents, held_out_documents = annotation_document_sets(ANNOTATIONS)
    copy = snapshot(db_path)
    factory = create_session_factory(create_sqlite_engine(f"sqlite:///{copy}"))
    claims: list[dict] = []
    gaps: list[dict] = []
    coverage_rows: list[dict] = []
    provider_runs: list[ModelRun] = []
    novelty_challenges_by_gap: dict[str, list[dict]] = defaultdict(list)
    with factory() as session:
        candidate_columns = {column["name"] for column in inspect(session.bind).get_columns("novelty_challenge_candidates")}
        has_retained_novelty_evidence = "screening_evidence" in candidate_columns
        jobs = session.scalars(select(ResearchJob).order_by(ResearchJob.created_at, ResearchJob.id)).all()
        for job in jobs:
            selected = session.scalars(select(ResearchJobPaper).where(
                ResearchJobPaper.research_job_id == job.id,
                ResearchJobPaper.analysis_selected.is_(True),
            )).all()
            selected_ids = {link.paper_id for link in selected}
            candidate_count = session.scalar(select(func.count(ResearchJobPaper.id)).where(
                ResearchJobPaper.research_job_id == job.id)) or 0
            evidence_count = session.scalar(select(func.count(EvidenceChunk.id)).join(SourceDocument).where(
                SourceDocument.paper_id.in_(selected_ids))) or 0
            coverage_rows.append({"job_id": job.id, "topic": job.topic, "candidates": candidate_count,
                                  "analysis_papers": len(selected_ids), "evidence_chunks": evidence_count})
            job_claims = [] if not selected_ids else session.scalars(select(ExtractedClaim).join(ModelRun).where(
                ModelRun.research_job_id == job.id,
                ExtractedClaim.paper_id.in_(selected_ids),
            ).order_by(ExtractedClaim.created_at, ExtractedClaim.id)).all()
            latest_assessment: dict[str, AutomatedSemanticAssessment] = {}
            for assessment in session.scalars(select(AutomatedSemanticAssessment).join(ExtractedClaim).join(ModelRun).where(
                ModelRun.research_job_id == job.id).order_by(AutomatedSemanticAssessment.assessed_at.desc(),
                                                               AutomatedSemanticAssessment.id.desc())).all():
                latest_assessment.setdefault(assessment.claim_id, assessment)
            for claim in job_claims:
                paper = session.get(Paper, claim.paper_id)
                assessment = latest_assessment.get(claim.id)
                for evidence in sorted(claim.evidence_links, key=lambda item: item.id):
                    chunk = evidence.evidence_chunk
                    document = session.get(SourceDocument, chunk.source_document_id)
                    subset = evaluation_subset(document.id, development_documents, held_out_documents)
                    claims.append({
                        "case_id": f"claim:{claim.id}:evidence:{evidence.id}", "job_id": job.id,
                        "job_topic": job.topic, "subset": subset, "inclusion_rationale": "source-grounded finding in finalized analysis set",
                        "claim_id": claim.id, "claim_evidence_id": evidence.id, "paper_id": claim.paper_id,
                        "paper_title": paper.title if paper else "[missing paper]", "doi": paper.doi if paper else None,
                        "arxiv_id": paper.arxiv_id if paper else None, "source_document_id": document.id,
                        "evidence_chunk_id": chunk.id, "page": chunk.page_number,
                        "quote_start_offset": evidence.quote_start_offset, "quote_end_offset": evidence.quote_end_offset,
                        "finding": claim.claim_text, "quotation": evidence.quotation_text,
                        "recorded_type": claim.claim_type.value, "assessment_status": assessment.assessment_status.value if assessment else None,
                        "assessment_id": assessment.id if assessment else None,
                        "provenance_valid": evidence.quotation_status == CitationCheckStatus.VALID and evidence.source_location_status == CitationCheckStatus.VALID,
                        "pipeline_version": claim.model_run.prompt_template_version if claim.model_run else None,
                        "flagged": (assessment is not None and assessment.assessment_status.value != "supported"),
                    })
            saved_gaps = session.scalars(select(AutomatedProvisionalGap).where(
                AutomatedProvisionalGap.research_job_id == job.id).order_by(AutomatedProvisionalGap.created_at, AutomatedProvisionalGap.id)).all()
            for gap in saved_gaps:
                references = sorted(gap.references, key=lambda ref: (ref.role, ref.paper_id, ref.id))
                gap_run = session.get(ModelRun, gap.model_run_id)
                rendered_references = []
                missing = []
                for reference in references:
                    claim = session.get(ExtractedClaim, reference.claim_id)
                    evidence = session.get(ClaimEvidence, reference.claim_evidence_id)
                    assessment = session.get(AutomatedSemanticAssessment, reference.automated_assessment_id)
                    paper = session.get(Paper, reference.paper_id)
                    if claim is None or evidence is None or paper is None:
                        missing.append("missing_saved_reference")
                        rendered_references.append({"reference_id": reference.id, "role": reference.role,
                                                    "claim_id": reference.claim_id, "claim_evidence_id": reference.claim_evidence_id,
                                                    "paper_id": reference.paper_id, "missing_evidence_flags": ["missing_saved_reference"]})
                        continue
                    chunk = evidence.evidence_chunk
                    document = session.get(SourceDocument, chunk.source_document_id)
                    quote_matches = (0 <= evidence.quote_start_offset <= evidence.quote_end_offset <= len(chunk.text)
                                     and chunk.text[evidence.quote_start_offset:evidence.quote_end_offset] == evidence.quotation_text)
                    ref_missing = [] if quote_matches else ["quotation_mismatch"]
                    if document is None:
                        ref_missing.append("missing_source_document")
                    rendered_references.append({
                        "reference_id": reference.id, "role": reference.role, "paper_id": reference.paper_id,
                        "paper_title": paper.title, "doi": paper.doi, "arxiv_id": paper.arxiv_id,
                        "claim_id": claim.id, "finding": claim.claim_text, "recorded_finding_type": claim.claim_type.value,
                        "claim_evidence_id": evidence.id, "source_document_id": document.id if document else None,
                        "evidence_chunk_id": chunk.id, "pdf_page": chunk.page_number,
                        "quote_start_offset": evidence.quote_start_offset, "quote_end_offset": evidence.quote_end_offset,
                        "exact_quotation": evidence.quotation_text, "quote_matches_chunk": quote_matches,
                        "literal_status": evidence.quotation_status.value, "location_status": evidence.source_location_status.value,
                        "limitation_or_future_anchor": claim.claim_type.value in {"limitation", "future_direction"},
                        "missing_evidence_flags": ref_missing,
                        # System output stays nested so reviewers can work from the evidence above first.
                        "system_assessment": None if assessment is None else {"assessment_id": assessment.id,
                            "status": assessment.assessment_status.value, "rationale": assessment.rationale,
                            "uncertainty": assessment.uncertainty, "evidence_snapshot": assessment.evidence_snapshot,
                            "assessment_version": assessment.assessment_version, "model_run_id": assessment.model_run_id},
                    })
                if not references:
                    missing.append("no_saved_references")
                gaps.append({"case_id": gap_case_id(gap.id), "gap_case_id": gap_case_id(gap.id), "job_id": job.id, "job_topic": job.topic,
                             "gap_id": gap.id, "statement": gap.statement, "rationale": gap.rationale,
                             "uncertainty": gap.uncertainty, "validation_status": gap.validation_status,
                             "reference_ids": [ref.id for ref in references], "claim_ids": [ref.claim_id for ref in references],
                             "assessment_ids": [ref.automated_assessment_id for ref in references],
                             "paper_ids": sorted({ref.paper_id for ref in references}),
                             "pipeline_version": gap_run.prompt_template_version if gap_run else None,
                             "references": rendered_references, "missing_evidence_flags": sorted(set(missing)),
                             "recorded_comparability": ((gap_run.model_config or {}).get("comparability") if gap_run else None)})
        provider_runs = session.scalars(select(ModelRun).where(ModelRun.research_job_id.is_not(None))).all()
        challenges = session.scalars(select(NoveltyChallenge).order_by(NoveltyChallenge.searched_at, NoveltyChallenge.id)).all()
        novelty = []
        for challenge in challenges:
            novelty_challenges_by_gap[challenge.gap_id].append({
                "challenge_id": challenge.id, "search_status": challenge.search_status,
                "challenge_outcome": challenge.outcome, "queries": challenge.queries,
                "limitation": challenge.limitation, "error_code": challenge.error_code,
                "searched_at": challenge.searched_at.isoformat() if challenge.searched_at else None,
            })
            for candidate in sorted(challenge.candidates, key=lambda item: item.id):
                evidence = candidate.screening_evidence if has_retained_novelty_evidence else None
                if evidence is None:
                    abstract, abstract_state, metadata_flags = None, "screening_evidence_not_retained", ["screening_evidence_not_retained"]
                else:
                    abstract = evidence.get("abstract_text")
                    source_state = evidence.get("abstract_state")
                    abstract_state = {"complete_as_returned": "abstract_complete_as_returned", "missing": "abstract_missing",
                                      "empty": "abstract_empty"}.get(source_state, "abstract_state_unknown")
                    if evidence.get("abstract_truncated") is True:
                        abstract_state = "abstract_truncated"
                    metadata_flags = [] if abstract_state == "abstract_complete_as_returned" else [abstract_state]
                novelty.append({"challenge_id": challenge.id, "gap_id": challenge.gap_id, "search_status": challenge.search_status,
                                "challenge_outcome": challenge.outcome, "candidate_id": candidate.id, "title": candidate.title,
                                "doi": candidate.doi, "arxiv_id": candidate.arxiv_id, "source_url": candidate.source_url,
                                "screening_outcome": candidate.outcome, "evidence_kind": candidate.evidence_kind,
                                "reason": candidate.screening_reason, "limitations": candidate.evidence_limitations,
                                "abstract": abstract, "abstract_state": abstract_state,
                                "screening_evidence": evidence, "missing_metadata_flags": metadata_flags})

    novelty_by_gap: dict[str, list[dict]] = defaultdict(list)
    for candidate in novelty:
        novelty_by_gap[candidate["gap_id"]].append(candidate)
    for gap in gaps:
        gap["novelty_challenge_candidates"] = novelty_by_gap.get(gap["gap_id"], [])
        gap["novelty_challenges"] = novelty_challenges_by_gap.get(gap["gap_id"], [])
        gap["missing_evidence_flags"] = sorted(set(gap["missing_evidence_flags"] + gap_missing_evidence_flags(
            recorded_comparability=gap["recorded_comparability"],
            novelty_challenges=gap["novelty_challenges"],
        )))
    validate_gap_packet(gaps)

    sample = frozen_sample(claims, per_job_limit=3)
    sample_counts = sampling_counts(claims, sample)
    metrics = [
        metric("discovery_to_analysis_coverage", sum(row["analysis_papers"] for row in coverage_rows),
               sum(row["candidates"] for row in coverage_rows), label_source="persisted ResearchJobPaper records",
               subset="all saved jobs", note="Measures finalized analysis papers over discovered candidates; it is coverage, not relevance accuracy."),
        metric("valid_citation_fraction", sum(row["provenance_valid"] for row in claims), len(claims),
               label_source="deterministic quotation and location checks", subset="selected saved finding evidence"),
        metric("semantic_support_precision", None, None, label_source="independent human labels absent", subset="frozen claim sample"),
        metric("finding_type_agreement", None, None, label_source="independent human labels absent", subset="frozen claim sample"),
        metric("topic_relevance_precision", None, None, label_source="independent human labels absent", subset="frozen claim sample"),
        metric("supported_provisional_gap_fraction", None, None, label_source="independent human labels absent", subset="saved provisional gaps"),
        metric("duplicate_gap_fraction", None, None, label_source="independent human labels absent", subset="saved provisional gaps"),
        metric("novelty_candidate_relevance", None, None, label_source="independent human labels absent", subset="saved novelty candidates"),
        metric("correct_abstention_rate", None, None, label_source="independent human labels absent", subset="completed jobs"),
        metric("provider_calls_per_completed_job", len(provider_runs), len(coverage_rows),
               label_source="persisted ModelRun records", subset="all saved jobs"),
    ]
    manifest = {"version": VERSION, "generated_at": datetime.now(timezone.utc).isoformat(),
                "database_snapshot": str(copy.relative_to(ROOT)), "cases": sample,
                "gaps": gaps, "novelty_candidates": novelty,
                "sampling": {"per_job_ordinary_limit": 3, "flagged_policy": "included in addition to ordinary quota",
                             "counts": sample_counts},
                "subset_definitions": {DEVELOPMENT: "previously used for development; not independent validation",
                                       HELD_OUT: "reference-annotation held-out document; never used for tuning",
                                       OBSERVATIONAL: "saved historical record without an independent label assignment"},
                "required_human_fields": ["exact_quotation_validity", "correct_source_paper_and_page", "semantic_support",
                                          "finding_type", "topic_relevance", "scientific_informativeness"],
                "metrics": metrics}
    (OUT / "evaluation_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    review_cases, system_key = [], []
    for gap in gaps:
        references = []
        system_references = []
        for reference in gap["references"]:
            system_references.append({"reference_id": reference["reference_id"],
                                      "system_assessment": reference.get("system_assessment")})
            references.append({key: value for key, value in reference.items() if key != "system_assessment"})
        review_cases.append({
            "gap_case_id": gap["gap_case_id"], "research_topic": gap["job_topic"],
            "proposed_gap_statement": gap["statement"], "recorded_rationale": gap["rationale"],
            "recorded_uncertainty": gap["uncertainty"], "supporting_evidence": references,
            "recorded_comparability": gap["recorded_comparability"],
            "novelty_challenges": gap["novelty_challenges"],
            "novelty_challenge_candidates": gap["novelty_challenge_candidates"],
            "missing_evidence_flags": gap["missing_evidence_flags"],
            "reviewer_labels": {"source_attribution": "", "cross_paper_comparability": "",
                                "limitation_or_future_anchor": "", "logical_gap_support": "",
                                "distinct_from_other_candidates": "", "relevant_prior_work": "",
                                "overall_provisional_gap_support": "", "reviewer_notes": ""},
        })
        system_key.append({"gap_case_id": gap["gap_case_id"], "gap_id": gap["gap_id"],
                           "automated_assessments": system_references,
                           "validation_status": gap["validation_status"], "pipeline_version": gap["pipeline_version"]})
    (OUT / "gap_evidence_review_packet.json").write_text(json.dumps({"version": VERSION, "cases": review_cases}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (OUT / "gap_evidence_system_key.json").write_text(json.dumps({"version": VERSION, "cases": system_key}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    gaps_by_id = {gap["gap_id"]: gap for gap in gaps}
    novelty_review_cases, novelty_system_key = [], []
    for candidate in sorted(novelty, key=lambda item: (item["challenge_id"], item["candidate_id"])):
        gap = gaps_by_id.get(candidate["gap_id"])
        if gap is None:
            raise ValueError("saved novelty candidate has no exported parent gap")
        case = {"novelty_case_id": novelty_case_id(candidate["candidate_id"]), "candidate_id": candidate["candidate_id"],
                "challenge_id": candidate["challenge_id"], "parent_gap_id": gap["gap_id"],
                "research_topic": gap["job_topic"], "proposed_gap_statement": gap["statement"],
                "candidate_title": candidate["title"], "doi": candidate["doi"], "arxiv_id": candidate["arxiv_id"],
                "source_url": candidate["source_url"], "available_abstract": candidate["abstract"],
                "abstract_state": candidate["abstract_state"], "evidence_kind": candidate["evidence_kind"],
                "screening_evidence_provenance": (None if candidate["screening_evidence"] is None else {
                    key: candidate["screening_evidence"].get(key) for key in ("source", "source_record_id", "landing_page_url", "abstract_truncated", "note")}),
                "missing_metadata_flags": candidate["missing_metadata_flags"],
                "reviewer_labels": {"prior_work_relevance": "", "gap_coverage": "", "research_task_match": "",
                                    "intervention_or_method_match": "", "evaluation_context_match": "",
                                    "experimental_coverage_evidence": "", "reviewer_notes": ""}}
        novelty_review_cases.append(case)
        novelty_system_key.append({"novelty_case_id": case["novelty_case_id"], "candidate_id": candidate["candidate_id"],
                                   "challenge_id": candidate["challenge_id"], "parent_gap_id": candidate["gap_id"],
                                   "search_status": candidate["search_status"], "challenge_outcome": candidate["challenge_outcome"],
                                   "system_screening_outcome": candidate["screening_outcome"], "system_rationale": candidate["reason"],
                                   "system_limitations": candidate["limitations"]})
    validate_novelty_packet(novelty_review_cases)
    # Keep system outcomes outside the blind packet. The metric ledger receives
    # empty reviewer labels here, so all subjective accuracy metrics remain unmeasured.
    novelty_metrics = novelty_metric_ledger([{**case, "system_screening_outcome": key["system_screening_outcome"]}
                                              for case, key in zip(novelty_review_cases, novelty_system_key)])
    novelty_metrics.append(metric("per_gap_screening_coverage", len(novelty_challenges_by_gap), len(gaps),
                                  label_source="persisted novelty challenge records", subset="saved provisional gaps",
                                  note="Completed, incomplete, and failed saved searches count as attempted coverage; outcome quality remains separately unmeasured."))
    (OUT / "blinded_novelty_review_packet.json").write_text(json.dumps({"version": VERSION, "cases": novelty_review_cases}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (OUT / "novelty_review_system_key.json").write_text(json.dumps({"version": VERSION, "cases": novelty_system_key}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (OUT / "novelty_evaluation_report.json").write_text(json.dumps({"version": VERSION,
        "candidate_count": len(novelty_review_cases), "challenged_gap_count": len({case["parent_gap_id"] for case in novelty_review_cases}),
        "metrics": novelty_metrics,
        "limitation": "Screening records are title/abstract metadata only. Independent labels and full-text review are required before scientific novelty conclusions."}, indent=2) + "\n", encoding="utf-8")
    def _review_target(case: dict, phrase: str) -> bool:
        return phrase in " ".join((case["candidate_title"], case.get("available_abstract") or "")).casefold()
    failure_analysis = {
        "relevant_prior_work_correctly_retrieved": "not_yet_measured_without_independent_reviewer_labels",
        "potential_general_field_overlap": [case["novelty_case_id"] for case in novelty_review_cases
                                            if any(_review_target(case, phrase) for phrase in ("reinforcement learning", "robot", "foundation model"))],
        "potential_broad_survey": [case["novelty_case_id"] for case in novelty_review_cases
                                   if any(_review_target(case, phrase) for phrase in ("survey", "review of", "overview"))],
        "missing_or_unretained_abstract": [case["novelty_case_id"] for case in novelty_review_cases
                                            if case["abstract_state"] != "abstract_available"],
        "abstract_only_or_ambiguous": [case["novelty_case_id"] for case in novelty_review_cases
                                        if case["evidence_kind"] == "abstract"],
        "note": "These are reproducible reviewer-target groups, not correctness judgements. Only independent labels can establish relevance or coverage.",
    }
    (OUT / "novelty_failure_analysis.json").write_text(json.dumps(failure_analysis, indent=2) + "\n", encoding="utf-8")
    (OUT / "gap_evidence_missing_summary.json").write_text(json.dumps({"version": VERSION,
        "gap_case_count": len(review_cases), "missing_evidence_counts": aggregate_gap_missing_flags(review_cases)}, indent=2) + "\n", encoding="utf-8")
    write_csv(OUT / "blinded_claim_annotation_packet.csv",
              ["review_id", "research_question", "paper_title", "doi_or_arxiv", "pdf_page", "source_excerpt", "finding",
               "R_quote_valid (yes|no|insufficient_information)", "R_source_page (correct|incorrect|insufficient_information)",
               "R_semantic_support (supported|partially_supported|unsupported|insufficient_information)",
               "R_finding_type", "R_topic_relevance (directly_relevant|partially_relevant|off_topic|uncertain)",
               "R_informativeness (substantive|contextual|vague_or_noninformative)", "reviewer_notes"],
              [[f"C{index:03d}", item["job_topic"], item["paper_title"], item["doi"] or item["arxiv_id"] or "", item["page"],
                item["quotation"], item["finding"], "", "", "", "", "", "", ""]
               for index, item in enumerate(sample, start=1)])
    write_csv(OUT / "claim_annotation_key.csv",
              ["review_id", "case_id", "job_id", "subset", "claim_id", "claim_evidence_id", "paper_id", "source_document_id",
               "evidence_chunk_id", "quote_start_offset", "quote_end_offset", "recorded_type", "automated_assessment", "provenance_valid"],
              [[f"C{index:03d}", item["case_id"], item["job_id"], item["subset"], item["claim_id"], item["claim_evidence_id"],
                item["paper_id"], item["source_document_id"], item["evidence_chunk_id"], item["quote_start_offset"],
                item["quote_end_offset"], item["recorded_type"], item["assessment_status"] or "not_assessed", item["provenance_valid"]]
               for index, item in enumerate(sample, start=1)])
    write_csv(OUT / "blinded_gap_annotation_packet.csv",
              ["review_id", "research_question", "candidate_gap", "supporting_paper_count", "R_gap_validity (well_supported_provisional|partially_supported|unsupported|insufficient_information)",
               "R_uncertainty_explicit (yes|no)", "R_duplicate_gap (yes|no|uncertain)", "reviewer_notes"],
              [[f"G{index:03d}", item["job_topic"], item["statement"], len(item["paper_ids"]), "", "", "", ""]
               for index, item in enumerate(gaps, start=1)])
    lines = ["# Blindspot Phase 5A offline scientific evaluation", "",
             f"Generated `{manifest['generated_at']}` from a read-only SQLite backup. No provider, network, or database write occurred.", "",
             "## What this package measures", "",
             "The manifest preserves source identifiers and deterministic provenance. The blinded packets deliberately omit Blindspot's finding type, automated semantic assessment, relevance decision, and gap outcome so a reviewer can label evidence independently.", "",
             "## Preliminary offline results", ""]
    for item in metrics:
        rendered = ("not yet measured" if not item["measured"] else
                    "n/a (zero denominator)" if not item["denominator"] else
                    f"{item['numerator']}/{item['denominator']} ({item['value']:.1%})")
        lines.append(f"- **{item['name']}**: {rendered}; label source: {item['label_source']}; subset: {item['subset']}. {item['note']}")
    lines += ["", "## Coverage and limitations", "",
              f"- Frozen claim sample: {len(sample)} cases ({sample_counts['selected_ordinary']} ordinary quota cases and {sample_counts['selected_flagged']} flagged oversample); development: {sum(item['subset'] == DEVELOPMENT for item in sample)}, held-out: {sum(item['subset'] == HELD_OUT for item in sample)}, historical observational: {sum(item['subset'] == OBSERVATIONAL for item in sample)}.",
              f"- Saved provisional gaps included for review: {len(gaps)}. A saved gap remains provisional and does not establish global novelty.",
              f"- Novelty-screening candidates exported: {len(novelty)}. Metadata screening is not full-text confirmation of prior coverage.",
              "- Human semantic, type, relevance, informativeness, comparability, gap-validity, duplicate, novelty relevance, and abstention labels are required before accuracy metrics can be claimed.",
              "- Development cases must not be described as independent validation. Historical records are observational and may reflect earlier pipeline versions.", "",
              "## Next scientific acceptance criteria", "",
              "Obtain blinded labels from at least one independent reviewer, retain the key separately until labels are frozen, report numerator/denominator and subset for every metric, and do not claim novelty from bounded metadata search."]
    (OUT / "offline_evaluation_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=BACKEND / "blindspot.db")
    args = parser.parse_args()
    manifest = build(args.db)
    print(f"Wrote {OUT} | frozen cases: {len(manifest['cases'])} | gaps: {len(manifest['gaps'])}")
