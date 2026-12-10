"""Authoritative, deterministic job projection for the autonomous workspace.

Each stage reports a single ``status`` (what happened), a ``measure`` (counts
that show what any coverage statement is based on) and a ``detail`` (the
recorded reason). Frontend and report render these unchanged. A failed,
skipped or ineligible step is never described as a "no gap" result.
"""
from __future__ import annotations

from contextlib import contextmanager
from collections import Counter
from datetime import datetime, timedelta, timezone
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.research import (AutomatedProvisionalGap, AutomatedSemanticAssessment, DocumentProcessingAttempt,
    EvidenceChunk, ExtractedClaim, ModelRun, ResearchJob, ResearchJobPaper, SourceDocument)
from app.schemas.research import AgentRole, ExtractionOutcomeStatus, JobStatus, SemanticSupportStatus
from app.services.gap_rules import NOT_ANCHORED, anchors, qualifies
from app.services.document_attempts import job_document_state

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
    "interrupted": "Interrupted",
    "not_comparable": "Not comparable",
}
_PRE_INFERENCE_FAILURE = re.compile(r"^\[claim-extraction\] (?:local_preflight_failed|source_validation)")


def analysis_paper_ids(session: Session, job_id: str) -> list[str]:
    """Return the analysis set without writing anything.

    Only the autonomous orchestrator moves a job out of ``PENDING``. For such a
    job, the ``analysis_selected`` set it finalized is authoritative: a read
    never expands it and never invents one when the run finalized nothing. The
    single exception is a run that extracted claims before selections were
    recorded (legacy). Manual/legacy ``PENDING`` jobs derive the set from
    persisted evidence. A derived set is computed for display only and is never
    saved: reads must not change stored selections.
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
    derived = set(finalized)
    for link in links:
        # Never select an unavailable candidate; no cross-paper substitution.
        if session.scalar(select(EvidenceChunk.id).join(SourceDocument).where(
                SourceDocument.paper_id == link.paper_id).limit(1)) is not None:
            derived.add(link.paper_id)
    return sorted(derived)


# --- Run liveness ------------------------------------------------------------
# Job ids with a live autonomous run in THIS process. In-memory only: it is
# empty after a restart, which is exactly when a stored "processing" status
# can be orphaned.
ACTIVE_RUNS: set[str] = set()
# A run in another process (for example a script) records model runs or
# document attempts as it goes, so recent activity still counts as live.
LIVE_ACTIVITY_WINDOW = timedelta(minutes=10)


@contextmanager
def track_run(job_id: str):
    ACTIVE_RUNS.add(job_id)
    try:
        yield
    finally:
        ACTIVE_RUNS.discard(job_id)


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def last_activity(session: Session, job: ResearchJob):
    """Newest recorded timestamp of the job, its model runs and its document attempts."""
    stamps = [job.updated_at, job.created_at]
    stamps += list(session.execute(select(func.max(ModelRun.created_at), func.max(ModelRun.updated_at),
                                          func.max(ModelRun.started_at), func.max(ModelRun.completed_at))
                                   .where(ModelRun.research_job_id == job.id)).one())
    stamps += list(session.execute(select(func.max(DocumentProcessingAttempt.started_at), func.max(DocumentProcessingAttempt.completed_at))
                                   .where(DocumentProcessingAttempt.research_job_id == job.id)).one())
    stamps = [_utc(value) for value in stamps if value is not None]
    return max(stamps) if stamps else None


def run_state(session: Session, job: ResearchJob | None, now: datetime | None = None) -> dict | None:
    """Liveness of a job whose stored status is processing (None otherwise). Never writes.

    "interrupted" means: this process has no active run for the job and nothing
    has been recorded for it within LIVE_ACTIVITY_WINDOW.
    """
    if job is None or job.status != JobStatus.PROCESSING:
        return None
    last = last_activity(session, job)
    now = _utc(now) if now is not None else datetime.now(timezone.utc)
    last_iso = last.isoformat() if last else None
    if job.id in ACTIVE_RUNS:
        return {"state": "running", "last_update": last_iso, "message": None}
    if last is not None and now - last < LIVE_ACTIVITY_WINDOW:
        return {"state": "running", "last_update": last_iso, "message": None}
    last_text = last.strftime("%Y-%m-%d %H:%M UTC") if last else "an unknown time"
    return {"state": "interrupted", "last_update": last_iso,
            "message": (f"The run stopped unexpectedly: this server has no active run for this job and nothing has "
                        f"been recorded since {last_text}. Saved work is kept; the run was not resumed or retried "
                        "automatically.")}


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _stage(status: str, processing: str, measure: str, detail: str | None) -> dict:
    return {"status": status, "label": STATUS_LABELS[status], "processing": processing, "measure": measure, "detail": detail}


def _selection_funnel(session: Session, job_id: str, links: list[ResearchJobPaper], selected: set[str], claims: list[ExtractedClaim]) -> dict:
    """Counts based solely on persisted job links and document checkpoints."""
    states = {link.paper_id: job_document_state(session, job_id, link.paper) for link in links}
    attempts = session.scalars(select(DocumentProcessingAttempt).where(
        DocumentProcessingAttempt.research_job_id == job_id,
    )).all()
    attempted_download_papers = {attempt.paper_id for attempt in attempts if attempt.operation == "acquire"}
    eligible = sum(bool(state.get("can_acquire") or state.get("can_extract") or state.get("status") in {"downloaded", "extracted"}
                        or paper_id in attempted_download_papers) for paper_id, state in states.items())
    prepared = sum(state.get("status") == "extracted" for state in states.values())
    analyzed = len({claim.paper_id for claim in claims})
    rejection_reasons: Counter[str] = Counter()
    for link in links:
        state = states[link.paper_id]
        decision = link.decision_reason or ""
        if "Topic coverage classification: confirmed_mismatch" in decision:
            rejection_reasons["topic_mismatch"] += 1
        elif state.get("attempt", {}).get("outcome") == "failed":
            rejection_reasons[f"acquisition_failed:{state['attempt'].get('code') or 'unknown'}"] += 1
        elif state.get("status") == "unsupported":
            resolution = state.get("source_resolution") if isinstance(state.get("source_resolution"), dict) else {}
            category = {"unsafe_url": "invalid_or_unsafe_url", "unsupported_adapter": "unsupported_source_adapter"}.get(
                resolution.get("eligibility"), "unsupported_source_route")
            rejection_reasons[category] += 1
        elif state.get("status") == "unavailable":
            rejection_reasons["no_oa_location"] += 1
    remaining = sum(
        paper_id not in attempted_download_papers
        and bool(state.get("can_acquire") or state.get("can_extract"))
        and state.get("status") not in {"extracted", "failed"}
        for paper_id, state in states.items()
    )
    return {"discovered": len(links), "screened": sum(link.status.value != "discovered" for link in links),
            "eligible_for_full_text": eligible, "successfully_prepared": prepared,
            "attempted_downloads": len(attempted_download_papers),
            "valid_pdfs": sum(state.get("status") in {"downloaded", "extracted"} for state in states.values()),
            "remaining_unattempted_eligible": remaining,
            "rejection_reasons": dict(sorted(rejection_reasons.items())),
            "finalized_for_analysis": len(selected), "actually_analyzed": analyzed}


def report_readiness(workflow: dict, job: ResearchJob) -> tuple[bool, str | None]:
    """Normal PDF reports require a settled, evidence-backed analysis outcome."""
    if job.status == JobStatus.PROCESSING or workflow.get("running"):
        return False, "Report available after analysis completes."
    if not workflow.get("analysis_paper_ids") or not workflow.get("evidence_chunk_count"):
        return False, "Report available after source-verified evidence is prepared."
    findings = workflow["stages"]["findings"]["status"]
    if findings not in {"found", "abstained", "failed"}:
        return False, "Report available after findings reach a recorded outcome."
    return True, None


# The terminal outcome the autonomous orchestrator persists (status COMPLETED plus this error_info prefix)
# when a run concluded without any page-linked full-text evidence.
INSUFFICIENT_EVIDENCE_OUTCOME = "Automatic collection completed with insufficient full-text evidence."
RESEARCH_REPORT, LIMITATIONS_REPORT = "research", "limitations"


def report_kind(workflow: dict, job: ResearchJob) -> tuple[str | None, str | None]:
    """Which report a job may have: a normal research report, a Research Limitations Report, or none (with the reason).

    A limitations report is an explicit category, not a relaxed gate: it requires a stored COMPLETED status, no live
    run, the orchestrator's recorded terminal insufficient-evidence outcome, and a saved state that still agrees with
    it (no finalized paper with page-linked evidence). If evidence was added after the run ended, findings can still
    be produced, so the job is incomplete rather than terminal. Pending, queued, running, failed, interrupted or
    otherwise incomplete jobs stay blocked.
    """
    ready, reason = report_readiness(workflow, job)
    if ready:
        return RESEARCH_REPORT, None
    still_without_evidence = not (workflow.get("analysis_paper_ids") and workflow.get("evidence_chunk_count"))
    if (job.status == JobStatus.COMPLETED and not workflow.get("running") and still_without_evidence
            and (job.error_info or "").startswith(INSUFFICIENT_EVIDENCE_OUTCOME)):
        return LIMITATIONS_REPORT, None
    return None, reason


def project(session: Session, job_id: str) -> dict:
    selected = analysis_paper_ids(session, job_id)
    selected_set = set(selected)
    job = session.get(ResearchJob, job_id)
    run = run_state(session, job)
    # Stages below are worded for a stored "processing" status; an orphaned run is relabelled at the end.
    running = run is not None
    links = session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job_id)).all()
    candidates = len(links)
    n_selected = len(selected)
    evidence_chunks = session.scalar(select(func.count(EvidenceChunk.id)).join(SourceDocument).join(
        ResearchJobPaper, ResearchJobPaper.paper_id == SourceDocument.paper_id).where(
        ResearchJobPaper.research_job_id == job_id, ResearchJobPaper.paper_id.in_(selected))) or 0
    claims = session.scalars(select(ExtractedClaim).join(ModelRun).join(
        ResearchJobPaper, ResearchJobPaper.paper_id == ExtractedClaim.paper_id).where(
        ModelRun.research_job_id == job_id, ResearchJobPaper.research_job_id == job_id,
        ResearchJobPaper.paper_id.in_(selected))).all()
    assessments = session.scalars(select(AutomatedSemanticAssessment).join(ExtractedClaim).join(ModelRun).join(
        ResearchJobPaper, ResearchJobPaper.paper_id == ExtractedClaim.paper_id).where(
        ModelRun.research_job_id == job_id, ResearchJobPaper.research_job_id == job_id,
        ResearchJobPaper.paper_id.in_(selected))).all()
    latest = {}
    for item in sorted(assessments, key=lambda value: (
        value.assessed_at.replace(tzinfo=timezone.utc) if value.assessed_at.tzinfo is None else value.assessed_at
    ).timestamp(), reverse=True):
        latest.setdefault(item.claim_id, item)
    status_counts = {status.value: 0 for status in SemanticSupportStatus}
    for item in latest.values(): status_counts[item.assessment_status.value] += 1
    supported_papers = {claim.paper_id for claim in claims if latest.get(claim.id) and latest[claim.id].assessment_status is SemanticSupportStatus.SUPPORTED}
    supported_claims = [claim for claim in claims if latest.get(claim.id) and latest[claim.id].assessment_status is SemanticSupportStatus.SUPPORTED]
    # Only supported claims of a model-chosen, non-background type qualify a paper (V3 types are untyped).
    qualifying_papers = {claim.paper_id for claim in supported_claims if qualifies(claim, claim.model_run)}
    anchor_available = any(anchors(claim, claim.model_run) for claim in supported_claims)
    papers_with_claims = {claim.paper_id for claim in claims}
    gaps = session.scalar(select(func.count(AutomatedProvisionalGap.id)).where(AutomatedProvisionalGap.research_job_id == job_id)) or 0
    # Saved gaps count as findings only if they cite a supported limitation or future direction (anchoring rule).
    anchored_gaps = 0
    for saved_gap in session.scalars(select(AutomatedProvisionalGap).where(AutomatedProvisionalGap.research_job_id == job_id)):
        cited = [session.get(ExtractedClaim, ref.claim_id) for ref in saved_gap.references if ref.role == "supporting"]
        anchored_gaps += any(claim is not None and anchors(claim, claim.model_run) for claim in cited)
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
                                 for link in links if link.paper_id in selected_set)
    failure_categories = sorted({run.error_category or "inference_failed" for run in failed_runs}
                                | ({"local_preflight_failed"} if pre_inference_failures else set()))
    attempts = {"accepted": accepted_runs, "abstained": abstained_runs,
                "failed": len(failed_runs) + pre_inference_failures, "failure_categories": failure_categories}

    # --- Stage 2: discovery and full-text preparation ------------------------
    prep_measure = f"{n_selected} of {_plural(candidates, 'candidate')} analyzed"
    coverage_failures = sorted({reason.split("Topic coverage classification: confirmed_mismatch; ", 1)[1].rstrip(".")
                                for link in links for reason in [link.decision_reason or ""]
                                if "Topic coverage classification: confirmed_mismatch; " in reason})
    uncertain_selected = sum("Topic coverage classification: uncertain" in (link.decision_reason or "")
                             for link in links if link.paper_id in selected_set)
    uncertain_prepared = sum("Full-text second screening classification: uncertain" in (link.decision_reason or "")
                             for link in links)
    if candidates == 0:
        preparation = _stage("running" if running else "not_started", "running" if running else "pending",
                             "No candidates discovered", "Paper discovery has not saved any candidates for this job.")
    elif n_selected:
        preparation = _stage("completed", "finished", prep_measure,
                             f"{_plural(candidates, 'candidate')} discovered; {_plural(n_selected, 'paper')} with source-verified full text finalized for analysis."
                             + (f" {_plural(uncertain_selected, 'selected paper')} has uncertain topic coverage from metadata and remains explicitly labelled."
                                if uncertain_selected else ""))
    elif coverage_failures:
        preparation = _stage("not_eligible", "blocked", prep_measure,
                             "Insufficient topic coverage for source preparation: required concepts were not jointly "
                             f"present in candidate title/abstract metadata ({'; '.join(coverage_failures)}). No paper was selected for analysis.")
    elif uncertain_prepared:
        preparation = _stage("not_eligible", "finished", prep_measure,
                             f"{_plural(candidates, 'candidate')} discovered, but {_plural(uncertain_prepared, 'prepared paper')} remained "
                             "uncertain after deterministic full-text topic screening. No paper was selected for analysis.")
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
    gap_measure = f"{len(qualifying_papers)} of {_plural(n_selected, 'analyzed paper')} with a qualifying supported finding (2 required)"
    not_a_no_gap = " This is not a 'no gap' result."
    qualifying_job = len(qualifying_papers) >= 2 and anchor_available
    saved_note = (f" {_plural(gaps, 'provisional gap')} saved under earlier rules {'is' if gaps == 1 else 'are'} kept for reference "
                  "but not presented as a finding." if gaps else "")
    if gaps and qualifying_job and anchored_gaps:
        gaps_state = _stage("gap_found", "finished", gap_measure,
                            f"{_plural(gaps, 'provisional gap')} saved. Provisional — not globally validated.")
    elif upstream_reason is not None:
        gaps_state = _stage("not_eligible", "blocked", gap_measure,
                            f"Not eligible for gap analysis: {upstream_reason}, so no findings were available.{saved_note}{not_a_no_gap}")
    elif running and latest_gap_run is None:
        gaps_state = _stage("running", "running", gap_measure, "Gap analysis has not finished yet.")
    elif not latest:
        gaps_state = _stage("not_eligible", "blocked", gap_measure,
                            "Not eligible for gap analysis: automated semantic assessment has not run for the saved findings (legacy run)." + saved_note + not_a_no_gap)
    elif len(supported_papers) < 2:
        verb = "has" if len(supported_papers) == 1 else "have"
        gaps_state = _stage("not_eligible", "blocked", gap_measure,
                            f"Not eligible for gap analysis: {len(supported_papers)} of {_plural(n_selected, 'analyzed paper')} {verb} a supported finding; "
                            f"supported findings from two distinct papers are required.{saved_note}{not_a_no_gap}")
    elif len(qualifying_papers) < 2:
        verb = "has" if len(qualifying_papers) == 1 else "have"
        gaps_state = _stage("not_eligible", "blocked", gap_measure,
                            f"Not eligible for gap analysis: only {len(qualifying_papers)} of {_plural(n_selected, 'analyzed paper')} {verb} a supported "
                            "result, method, dataset, limitation or future-direction finding; the other supported findings have no recorded "
                            f"type (the older single-claim extractor did not record one).{saved_note}{not_a_no_gap}")
    elif not anchor_available:
        # A legitimate rule skipped the request: shown as an abstention with its reason, never as "Not run".
        gaps_state = _stage("abstained", "finished", gap_measure,
                            f"No supported limitation or future direction to anchor a gap: {len(qualifying_papers)} papers have qualifying "
                            "findings, but none is a supported limitation or future-direction finding, so no gap request was made."
                            + saved_note + not_a_no_gap)
    elif gaps and not anchored_gaps:
        gaps_state = _stage("abstained", "finished", gap_measure,
                            "The provisional gap saved earlier is not presented as a finding: it was not anchored to a stated "
                            "limitation or future direction.")
    elif latest_gap_run is None:
        gaps_state = _stage("not_run", "pending", gap_measure, "Eligible findings exist, but provisional gap detection has not run.")
    elif latest_gap_run.model_config.get("agent_outcome") == "packet_capacity_exceeded":
        gaps_state = _stage("abstained", "finished", gap_measure,
                            "Gap analysis was not sent: fitting all eligible analyzed papers would exceed the bounded Agent 2 input limit, "
                            "so no paper was silently omitted." + not_a_no_gap)
    elif latest_gap_run.model_config.get("agent_outcome") == "not_comparable":
        verdict = latest_gap_run.model_config.get("comparability") or {}
        pairs = verdict.get("pairs", [])
        classifications = sorted({str(pair.get("classification") or "insufficient_information") for pair in pairs})
        classification = ", ".join(item.replace("_", " ") for item in classifications) or "insufficient information"
        gaps_state = _stage("abstained", "finished", gap_measure,
                            "Not directly comparable: the structured comparison found insufficient documented task, method, dataset, "
                            f"or metric evidence ({classification}), so no gap request was made."
                            + not_a_no_gap)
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
        if latest_gap_run.model_config.get("abstain_reason") == NOT_ANCHORED:
            reason = "Agent 2 proposed a gap, but it was not saved: it was not anchored to a stated limitation or future direction."
        else:
            reason = "Agent 2 abstained because the saved evidence did not support a defensible provisional gap."
        gaps_state = _stage("abstained", "finished", gap_measure, reason)
    else:
        gaps_state = _stage("no_gap", "finished", gap_measure, "Agent 2 completed without a saved provisional gap.")

    stages = {"preparation": preparation, "evidence": evidence, "findings": findings, "gaps": gaps_state}
    if run is not None and run["state"] == "interrupted":
        # The stored status is unchanged; only the shown state says the run is no longer alive.
        for key, stage in stages.items():
            if stage["status"] == "running":
                stages[key] = _stage("interrupted", "interrupted", stage["measure"], run["message"])
    if job.status == JobStatus.PENDING:
        progress = {"state": "not_started", "message": "Research has not been submitted for processing."}
    elif run is not None and run["state"] == "interrupted":
        progress = {"state": "failed", "message": run["message"]}
    elif running and candidates == 0:
        progress = {"state": "discovering", "message": "Searching scholarly sources."}
    elif running and n_selected == 0 and document_attempts == 0:
        progress = {"state": "screening", "message": "Ranking and screening discovered papers."}
    elif running and n_selected == 0:
        progress = {"state": "preparing_full_text", "message": "Preparing permitted full text and source passages."}
    elif running:
        progress = {"state": "finalizing", "message": "Finalizing the verified analysis set and recorded outcomes."}
    elif job.status in {JobStatus.FAILED, JobStatus.RETRIABLE_ERROR}:
        progress = {"state": "failed", "message": job.error_info or "Research processing did not complete."}
    else:
        progress = {"state": "completed", "message": "Discovery and analysis preparation reached a recorded outcome."}
    funnel = _selection_funnel(session, job_id, links, selected_set, claims)
    readiness_input = {"analysis_paper_ids": selected, "evidence_chunk_count": evidence_chunks,
                       "stages": stages, "running": bool(run and run["state"] == "running")}
    ready, report_reason = report_readiness(readiness_input, job)
    kind, _ = report_kind(readiness_input, job)
    return {"analysis_paper_ids": selected, "candidate_count": candidates, "unavailable_candidate_count": candidates - n_selected,
            "evidence_chunk_count": evidence_chunks, "claim_count": len(claims), "assessment_count": len(latest),
            "assessment_statuses": status_counts, "supported_paper_count": len(supported_papers), "qualifying_paper_count": len(qualifying_papers), "provisional_gap_count": gaps,
            "running": bool(run and run["state"] == "running"), "run_state": run,
            "legacy": bool(claims and not semantic_runs), "selection_funnel": funnel,
            "report_ready": ready, "report_reason": report_reason, "report_kind": kind,
            "report_filename": report_filename(job.topic, job.id) if kind else None, "progress": progress, "stages": stages}


def report_filename(topic: str | None, job_id: str) -> str:
    """Readable topic plus a short stable job identifier, so same-topic jobs never share a name."""
    stem = re.sub(r"[^A-Za-z0-9]+", "-", str(topic or "Blindspot-Research")).strip("-")[:96].strip("-") or "Blindspot-Research"
    short = re.sub(r"[^A-Za-z0-9]", "", str(job_id))[:8] or "job"
    return f"{stem}-{short}-Report.pdf"
