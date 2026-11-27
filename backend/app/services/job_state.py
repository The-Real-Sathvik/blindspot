"""Authoritative, deterministic job projection for the autonomous workspace.

Each stage reports a single ``status`` (what happened), a ``measure`` (counts
that show what any coverage statement is based on) and a ``detail`` (the
recorded reason). Frontend and report render these unchanged. A failed,
skipped or ineligible step is never described as a "no gap" result.
"""
from __future__ import annotations

from datetime import timezone
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.research import (AutomatedProvisionalGap, AutomatedSemanticAssessment, DocumentProcessingAttempt,
    EvidenceChunk, ExtractedClaim, ModelRun, ResearchJob, ResearchJobPaper, SourceDocument)
from app.schemas.research import AgentRole, ExtractionOutcomeStatus, JobStatus, SemanticSupportStatus

STATUS_LABELS = {
    "running": "Running",
    "not_started": "Not started",
    "not_run": "Not run",
    "completed": "Complete",
    "no_usable_full_text": "No usable full text",
    "not_eligible": "Not eligible",
    "found": "Findings saved",
    "abstained": "Abstained",
    "failed": "Failed",
    "gap_found": "Provisional gap found",
    "no_gap": "Completed · no gap saved",
}
_PRE_INFERENCE_FAILURE = re.compile(r"^\[claim-extraction\] (?:local_preflight_failed|source_validation)")


def synchronize_finalized_analysis_set(session: Session, job_id: str) -> list[str]:
    """Return the analysis set, deriving it only where no autonomous run finalized one.

    Only the autonomous orchestrator moves a job out of ``PENDING``. For such a
    job, the ``analysis_selected`` set it finalized is authoritative: a read
    never expands it and never invents one when the run finalized nothing. The
    single exception is a run that extracted claims before selections were
    recorded (legacy). Manual/legacy ``PENDING`` jobs keep the previous
    derivation from persisted evidence so the manual endpoints keep working.
    """
    links = session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job_id)).all()
    finalized = sorted(link.paper_id for link in links if link.analysis_selected)
    job = session.get(ResearchJob, job_id)
    if job is not None and job.status != JobStatus.PENDING:
        if finalized:
            return finalized
        ran_analysis = session.scalar(select(ModelRun.id).where(
            ModelRun.research_job_id == job_id, ModelRun.agent_role == AgentRole.CLAIM_EXTRACTION).limit(1))
        if ran_analysis is None:
            return []
    selected = []
    for link in links:
        has_evidence = bool(session.scalar(select(EvidenceChunk.id).join(SourceDocument).where(
            SourceDocument.paper_id == link.paper_id).limit(1)))
        # Never select an unavailable candidate; no cross-paper substitution.
        if has_evidence:
            link.analysis_selected = True
            selected.append(link.paper_id)
    if selected:
        session.commit()
    return sorted(selected)


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _stage(status: str, processing: str, measure: str, detail: str | None) -> dict:
    return {"status": status, "label": STATUS_LABELS[status], "processing": processing, "measure": measure, "detail": detail}


def project(session: Session, job_id: str) -> dict:
    selected = synchronize_finalized_analysis_set(session, job_id)
    job = session.get(ResearchJob, job_id)
    running = job is not None and job.status == JobStatus.PROCESSING
    links = session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job_id)).all()
    candidates = len(links)
    n_selected = len(selected)
    evidence_chunks = session.scalar(select(func.count(EvidenceChunk.id)).join(SourceDocument).join(
        ResearchJobPaper, ResearchJobPaper.paper_id == SourceDocument.paper_id).where(
        ResearchJobPaper.research_job_id == job_id, ResearchJobPaper.analysis_selected.is_(True))) or 0
    claims = session.scalars(select(ExtractedClaim).join(ModelRun).join(
        ResearchJobPaper, ResearchJobPaper.paper_id == ExtractedClaim.paper_id).where(
        ModelRun.research_job_id == job_id, ResearchJobPaper.research_job_id == job_id,
        ResearchJobPaper.analysis_selected.is_(True))).all()
    assessments = session.scalars(select(AutomatedSemanticAssessment).join(ExtractedClaim).join(ModelRun).join(
        ResearchJobPaper, ResearchJobPaper.paper_id == ExtractedClaim.paper_id).where(
        ModelRun.research_job_id == job_id, ResearchJobPaper.research_job_id == job_id,
        ResearchJobPaper.analysis_selected.is_(True))).all()
    latest = {}
    for item in sorted(assessments, key=lambda value: (
        value.assessed_at.replace(tzinfo=timezone.utc) if value.assessed_at.tzinfo is None else value.assessed_at
    ).timestamp(), reverse=True):
        latest.setdefault(item.claim_id, item)
    status_counts = {status.value: 0 for status in SemanticSupportStatus}
    for item in latest.values(): status_counts[item.assessment_status.value] += 1
    supported_papers = {claim.paper_id for claim in claims if latest.get(claim.id) and latest[claim.id].assessment_status is SemanticSupportStatus.SUPPORTED}
    papers_with_claims = {claim.paper_id for claim in claims}
    gaps = session.scalar(select(func.count(AutomatedProvisionalGap.id)).where(AutomatedProvisionalGap.research_job_id == job_id)) or 0
    semantic_runs = session.scalar(select(func.count(ModelRun.id)).where(ModelRun.research_job_id == job_id, ModelRun.agent_role == AgentRole.SEMANTIC_REVIEW)) or 0
    latest_gap_run = session.scalars(select(ModelRun).where(
        ModelRun.research_job_id == job_id,
        ModelRun.agent_role == AgentRole.GAP_DETECTION,
        ModelRun.prompt_template_version.like("automated-provisional-gap-%"),
    ).order_by(ModelRun.created_at.desc()).limit(1)).first()
    document_attempts = session.scalar(select(func.count(DocumentProcessingAttempt.id)).where(
        DocumentProcessingAttempt.research_job_id == job_id)) or 0

    # --- Claim-extraction attempts (Agent 1) -------------------------------
    claim_runs = session.scalars(select(ModelRun).where(
        ModelRun.research_job_id == job_id, ModelRun.agent_role == AgentRole.CLAIM_EXTRACTION)).all()
    accepted_runs = sum(run.outcome_status == ExtractionOutcomeStatus.CLAIMS_EXTRACTED for run in claim_runs)
    abstained_runs = sum(run.outcome_status == ExtractionOutcomeStatus.NO_CLAIMS for run in claim_runs)
    failed_runs = [run for run in claim_runs if run.outcome_status in {ExtractionOutcomeStatus.FAILED_INFERENCE, ExtractionOutcomeStatus.PARTIAL_ERROR}
                   or (run.outcome_status is None and run.status.value == "failed")]
    pre_inference_failures = sum(bool(link.error_info and _PRE_INFERENCE_FAILURE.match(link.error_info))
                                 for link in links if link.analysis_selected)
    failure_categories = sorted({run.error_category or "inference_failed" for run in failed_runs}
                                | ({"local_preflight_failed"} if pre_inference_failures else set()))
    attempts = {"accepted": accepted_runs, "abstained": abstained_runs,
                "failed": len(failed_runs) + pre_inference_failures, "failure_categories": failure_categories}

    # --- Stage 2: discovery and full-text preparation ------------------------
    prep_measure = f"{n_selected} of {_plural(candidates, 'discovered paper')} analyzed"
    if candidates == 0:
        preparation = _stage("running" if running else "not_started", "running" if running else "pending",
                             "No candidates discovered", "Paper discovery has not saved any candidates for this job.")
    elif n_selected:
        preparation = _stage("completed", "finished", prep_measure,
                             f"{_plural(candidates, 'candidate')} discovered; {_plural(n_selected, 'paper')} with source-verified full text finalized for analysis.")
    elif running:
        preparation = _stage("running", "running", prep_measure, "Full-text preparation is in progress.")
    elif document_attempts:
        preparation = _stage("no_usable_full_text", "finished", prep_measure,
                             f"{_plural(candidates, 'candidate')} discovered, but no attempted paper yielded legally accessible, source-verified full text.")
    else:
        preparation = _stage("not_run", "finished", prep_measure,
                             f"{_plural(candidates, 'candidate')} discovered; full-text preparation was not run for this job. No reason was recorded.")

    # --- Stage 3: evidence --------------------------------------------------
    evidence_measure = f"{_plural(evidence_chunks, 'passage')} from {_plural(n_selected, 'analyzed paper')}"
    if n_selected:
        evidence = _stage("completed", "finished", evidence_measure,
                          f"{_plural(evidence_chunks, 'page-linked evidence passage')} across {_plural(n_selected, 'analyzed paper')}.")
    else:
        evidence = _stage("running" if running else "not_eligible", "running" if running else "blocked", evidence_measure,
                          "No analyzed paper has page-linked evidence.")

    # --- Stage 4: findings (Agent 1 + automated assessment) -----------------
    findings_measure = (f"{len(papers_with_claims)} of {_plural(n_selected, 'analyzed paper')} with a saved finding; "
                        f"{len(supported_papers)} with a supported finding")
    upstream_reason = None
    if not n_selected:
        findings = _stage("running" if running else "not_eligible", "running" if running else "blocked", findings_measure,
                          "No analyzed paper has page-linked evidence, so claim extraction could not run.")
        upstream_reason = "no analyzed paper has page-linked evidence"
    elif claims:
        findings = _stage("found", "finished", findings_measure,
                          f"{_plural(len(claims), 'source-grounded finding')}; {len(latest)} automatically assessed.")
    elif running:
        findings = _stage("running", "running", findings_measure, "Claim extraction is in progress.")
    elif not (accepted_runs or abstained_runs or attempts["failed"]):
        findings = _stage("not_run", "pending", findings_measure,
                          "Claim extraction was not run for this job. No reason was recorded.")
        upstream_reason = "claim extraction was not run"
    elif attempts["failed"]:
        mixed = f" and {_plural(abstained_runs, 'abstention')}" if abstained_runs else ""
        findings = _stage("failed", "failed", findings_measure,
                          f"Claim extraction failed on {_plural(attempts['failed'], 'attempt')} ({', '.join(failure_categories)}){mixed}; "
                          "no finding was saved. No automatic retry was made.")
        upstream_reason = "claim extraction failed"
    else:
        findings = _stage("abstained", "finished", findings_measure,
                          f"Agent 1 abstained on {_plural(abstained_runs, 'attempt')}: the supplied evidence did not support a source-grounded claim.")
        upstream_reason = "claim extraction abstained"
    findings["attempts"] = attempts

    # --- Stage 5: provisional gaps (Agent 2) --------------------------------
    gap_measure = f"{len(supported_papers)} of {_plural(n_selected, 'analyzed paper')} with a supported finding (2 required)"
    not_a_no_gap = " This is not a 'no gap' result."
    if gaps:
        gaps_state = _stage("gap_found", "finished", gap_measure,
                            f"{_plural(gaps, 'provisional gap')} saved. Provisional — not globally validated.")
    elif upstream_reason is not None:
        gaps_state = _stage("not_eligible", "blocked", gap_measure,
                            f"Not eligible for gap analysis: {upstream_reason}, so no findings were available.{not_a_no_gap}")
    elif running and latest_gap_run is None:
        gaps_state = _stage("running", "running", gap_measure, "Gap analysis has not finished yet.")
    elif not latest:
        gaps_state = _stage("not_eligible", "blocked", gap_measure,
                            "Not eligible for gap analysis: automated semantic assessment has not run for the saved findings (legacy run)." + not_a_no_gap)
    elif len(supported_papers) < 2:
        verb = "has" if len(supported_papers) == 1 else "have"
        gaps_state = _stage("not_eligible", "blocked", gap_measure,
                            f"Not eligible for gap analysis: {len(supported_papers)} of {_plural(n_selected, 'analyzed paper')} {verb} a supported finding; "
                            f"supported findings from two distinct papers are required.{not_a_no_gap}")
    elif latest_gap_run is None:
        gaps_state = _stage("not_run", "pending", gap_measure, "Eligible findings exist, but provisional gap detection has not run.")
    elif latest_gap_run.status.value == "failed":
        category = latest_gap_run.error_category
        if category == "output_truncated":
            reason = "Agent 2's response was truncated at its output limit; no provisional gap was saved. No automatic retry was made."
        elif category in {"invalid_plain_text_contract", "invalid_gap_response"}:
            reason = "Agent 2 returned a malformed or unauthorized response; no provisional gap was saved. No automatic retry was made."
        else:
            reason = f"Agent 2 failed ({category or 'inference_failed'}); no provisional gap was saved. No automatic retry was made."
        gaps_state = _stage("failed", "failed", gap_measure, reason + not_a_no_gap)
    elif latest_gap_run.model_config.get("agent_outcome") == "abstained":
        gaps_state = _stage("abstained", "finished", gap_measure,
                            "Agent 2 abstained because the saved evidence did not support a defensible provisional gap.")
    else:
        gaps_state = _stage("no_gap", "finished", gap_measure, "Agent 2 completed without a saved provisional gap.")

    stages = {"preparation": preparation, "evidence": evidence, "findings": findings, "gaps": gaps_state}
    return {"analysis_paper_ids": selected, "candidate_count": candidates, "unavailable_candidate_count": candidates - n_selected,
            "outcome": overall_outcome(stages, running),
            "evidence_chunk_count": evidence_chunks, "claim_count": len(claims), "assessment_count": len(latest),
            "assessment_statuses": status_counts, "supported_paper_count": len(supported_papers), "provisional_gap_count": gaps,
            "running": running, "legacy": bool(claims and not semantic_runs),
            "stages": stages}


OUTCOMES = ("running", "gap_found", "abstained", "failed", "not_started", "no_usable_full_text",
            "not_run", "not_eligible", "no_gap")


def overall_outcome(stages: dict, running: bool) -> str:
    """One job-level outcome derived only from the stage statuses above.

    A failure anywhere outranks ineligibility, and an incomplete (not run)
    stage outranks ineligibility, so neither is ever reported as a no-gap result.
    """
    status = {key: stage["status"] for key, stage in stages.items()}
    if running:
        return "running"
    if status["gaps"] in {"gap_found", "abstained"}:
        return status["gaps"]
    if "failed" in status.values():
        return "failed"
    if status["preparation"] in {"not_started", "no_usable_full_text"}:
        return status["preparation"]
    if "not_run" in status.values():
        return "not_run"
    if status["gaps"] == "not_eligible":
        return "not_eligible"
    return "no_gap" if status["gaps"] == "no_gap" else "not_run"
