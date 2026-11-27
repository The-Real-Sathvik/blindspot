"""Regression tests for the authoritative job-state projection and report agreement."""
from datetime import datetime, timedelta, timezone

from app.models.research import (AutomatedProvisionalGap, AutomatedSemanticAssessment, ClaimEvidence, DocumentProcessingAttempt, EvidenceChunk,
    ExtractedClaim, ModelRun, Paper, ResearchJob, ResearchJobPaper, SourceDocument)
from app.schemas.research import (AgentRole, CitationCheckStatus, ClaimType, ExtractionOutcomeStatus, JobStatus,
    ModelRunStatus, SemanticSupportStatus)
from app.services.job_state import project
from app.services.research_report import build_research_report

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


def _paper(session, job, index, *, selected=True, evidence=True):
    paper = Paper(title=f"Paper {index}", authors=[], openalex_id=f"W-state-{job.id}-{index}", open_access_metadata={})
    link = ResearchJobPaper(research_job=job, paper=paper, included=True, analysis_selected=selected, relevance_score=1 - index / 10)
    session.add(link)
    chunk = None
    if evidence:
        text = f"Paper {index} reports a measured result."
        doc = SourceDocument(paper=paper, document_type="pdf", status="available", content_hash=f"{job.topic}-{index}")
        chunk = EvidenceChunk(source_document=doc, page_number=3, chunk_index=0, start_offset=0, end_offset=len(text), text=text)
        session.add(chunk)
    session.flush()
    return paper, chunk, link


def _run(session, job, role, *, status=ModelRunStatus.SUCCESS, outcome=None, config=None, version="v", category=None, created=NOW):
    run = ModelRun(research_job=job, agent_role=role, model_tag="gemini-3.5-flash-lite", model_config=config or {},
                   prompt_template_version=version, status=status, outcome_status=outcome, error_category=category, created_at=created)
    session.add(run); session.flush()
    return run


def _claim(session, job, paper, chunk, *, assessment=None, assessed_at=NOW):
    run = _run(session, job, AgentRole.CLAIM_EXTRACTION, outcome=ExtractionOutcomeStatus.CLAIMS_EXTRACTED)
    claim = ExtractedClaim(paper=paper, model_run=run, claim_type=ClaimType.RESULT, claim_text=chunk.text)
    session.add(ClaimEvidence(claim=claim, evidence_chunk=chunk, quotation_text=chunk.text, quote_start_offset=0,
                              quote_end_offset=len(chunk.text), quotation_status=CitationCheckStatus.VALID,
                              source_location_status=CitationCheckStatus.VALID))
    session.flush()
    if assessment is not None:
        _assess(session, job, claim, assessment, assessed_at)
    return claim


def _assess(session, job, claim, status, assessed_at):
    review = _run(session, job, AgentRole.SEMANTIC_REVIEW, version="automated-semantic-assessment-v2")
    session.add(AutomatedSemanticAssessment(claim=claim, model_run_id=review.id, evidence_snapshot=f"snap-{claim.id}-{assessed_at}",
                                            assessment_status=status, rationale="Rationale.", uncertainty=None,
                                            assessment_version="automated-semantic-assessment-v2", assessed_at=assessed_at))
    session.flush()


def _job(session, topic, status=JobStatus.COMPLETED):
    job = ResearchJob(topic=topic, status=status)
    session.add(job); session.flush()
    return job


def _gap_run(session, job, **kwargs):
    return _run(session, job, AgentRole.GAP_DETECTION, version="automated-provisional-gap-v2", **kwargs)


def _supported_pair(session, topic):
    job = _job(session, topic)
    for index in range(2):
        paper, chunk, _ = _paper(session, job, index)
        _claim(session, job, paper, chunk, assessment=SemanticSupportStatus.SUPPORTED)
    return job


def test_read_does_not_select_papers_after_an_autonomous_run_finalized_none(session):
    # The run recorded insufficient evidence; the paper's evidence appeared later (e.g. from another job).
    job = _job(session, "finalized none", JobStatus.COMPLETED)
    _, _, link = _paper(session, job, 0, selected=False)
    session.commit()
    state = project(session, job.id)
    session.refresh(link)
    assert link.analysis_selected is False and state["analysis_paper_ids"] == []
    assert state["stages"]["preparation"]["status"] == "not_run"
    assert state["stages"]["gaps"]["status"] == "not_eligible"


def test_manual_pending_job_keeps_evidence_derivation(session):
    job = _job(session, "manual flow", JobStatus.PENDING)
    paper, _, _ = _paper(session, job, 0, selected=False)
    session.commit()
    assert project(session, job.id)["analysis_paper_ids"] == [paper.id]


def test_read_never_expands_a_finalized_analysis_set(session):
    job = _job(session, "finalized")
    kept, _, _ = _paper(session, job, 0, selected=True)
    _, _, extra = _paper(session, job, 1, selected=False)
    session.commit()
    assert project(session, job.id)["analysis_paper_ids"] == [kept.id]
    session.refresh(extra)
    assert extra.analysis_selected is False


def test_legacy_job_with_claim_runs_but_no_selection_is_still_derived(session):
    job = _job(session, "legacy")
    paper, _, link = _paper(session, job, 0, selected=False)
    _run(session, job, AgentRole.CLAIM_EXTRACTION, outcome=ExtractionOutcomeStatus.NO_CLAIMS)
    session.commit()
    assert project(session, job.id)["analysis_paper_ids"] == [paper.id]


def test_findings_statuses_distinguish_not_run_failed_and_abstained(session):
    not_run = _job(session, "not run"); _paper(session, not_run, 0)
    failed = _job(session, "failed"); _paper(session, failed, 0)
    _run(session, failed, AgentRole.CLAIM_EXTRACTION, status=ModelRunStatus.FAILED, outcome=ExtractionOutcomeStatus.FAILED_INFERENCE, category="output_truncated")
    abstained = _job(session, "abstained"); _paper(session, abstained, 0)
    _run(session, abstained, AgentRole.CLAIM_EXTRACTION, outcome=ExtractionOutcomeStatus.NO_CLAIMS)
    session.commit()

    findings = project(session, not_run.id)["stages"]["findings"]
    assert findings["status"] == "not_run" and "No reason was recorded" in findings["detail"]

    state = project(session, failed.id)
    assert state["stages"]["findings"]["status"] == "failed" and "output_truncated" in state["stages"]["findings"]["detail"]
    assert state["stages"]["findings"]["attempts"] == {"accepted": 0, "abstained": 0, "failed": 1, "failure_categories": ["output_truncated"]}
    gaps = state["stages"]["gaps"]
    assert gaps["status"] == "not_eligible" and "claim extraction failed" in gaps["detail"] and "not a 'no gap' result" in gaps["detail"]

    state = project(session, abstained.id)
    assert state["stages"]["findings"]["status"] == "abstained"
    assert state["stages"]["gaps"]["status"] == "not_eligible" and "abstained" in state["stages"]["gaps"]["detail"]


def test_one_supported_paper_is_not_eligible_with_a_measured_explanation(session):
    job = _job(session, "one supported")
    for index, status in enumerate((SemanticSupportStatus.SUPPORTED, SemanticSupportStatus.PARTIALLY_SUPPORTED)):
        paper, chunk, _ = _paper(session, job, index)
        _claim(session, job, paper, chunk, assessment=status)
    session.commit()
    gaps = project(session, job.id)["stages"]["gaps"]
    assert gaps["status"] == "not_eligible"
    assert gaps["measure"] == "1 of 2 analyzed papers with a supported finding (2 required)"
    assert "1 of 2 analyzed papers has a supported finding" in gaps["detail"]


def test_gap_outcomes_failed_abstained_found_and_running(session):
    failed = _supported_pair(session, "gap failed")
    _gap_run(session, failed, status=ModelRunStatus.FAILED, category="output_truncated")
    abstained = _supported_pair(session, "gap abstained")
    _gap_run(session, abstained, config={"agent_outcome": "abstained"})
    found = _supported_pair(session, "gap found")
    run = _gap_run(session, found, config={"agent_outcome": "generated"})
    session.add(AutomatedProvisionalGap(research_job_id=found.id, model_run_id=run.id, identity_hash="h" * 64,
                                        statement="A provisional gap.", rationale="Because.", uncertainty="Small corpus."))
    running = _supported_pair(session, "gap running")
    running.status = JobStatus.PROCESSING
    session.commit()

    assert project(session, failed.id)["stages"]["gaps"]["status"] == "failed"
    assert "not a 'no gap' result" in project(session, failed.id)["stages"]["gaps"]["detail"]
    assert project(session, abstained.id)["stages"]["gaps"]["status"] == "abstained"
    assert project(session, found.id)["stages"]["gaps"]["status"] == "gap_found"
    assert project(session, running.id)["stages"]["gaps"]["status"] == "running"
    assert project(session, running.id)["running"] is True


def test_overall_outcome_keeps_failure_not_run_ineligible_and_abstained_distinct(session):
    found = _supported_pair(session, "outcome found")
    run = _gap_run(session, found, config={"agent_outcome": "generated"})
    session.add(AutomatedProvisionalGap(research_job_id=found.id, model_run_id=run.id, identity_hash="o" * 64,
                                        statement="Gap.", rationale="Why.", uncertainty="Small corpus."))
    abstained = _supported_pair(session, "outcome abstained"); _gap_run(session, abstained, config={"agent_outcome": "abstained"})
    gap_failed = _supported_pair(session, "outcome gap failed"); _gap_run(session, gap_failed, status=ModelRunStatus.FAILED, category="output_truncated")
    findings_failed = _job(session, "outcome findings failed"); _paper(session, findings_failed, 0)
    _run(session, findings_failed, AgentRole.CLAIM_EXTRACTION, status=ModelRunStatus.FAILED, outcome=ExtractionOutcomeStatus.FAILED_INFERENCE)
    not_run = _job(session, "outcome not run"); _paper(session, not_run, 0)
    ineligible = _job(session, "outcome ineligible")
    paper, chunk, _ = _paper(session, ineligible, 0)
    _claim(session, ineligible, paper, chunk, assessment=SemanticSupportStatus.SUPPORTED)
    running = _supported_pair(session, "outcome running"); running.status = JobStatus.PROCESSING
    no_text = _job(session, "outcome no text")
    unavailable, _, _ = _paper(session, no_text, 0, selected=False, evidence=False)
    session.add(DocumentProcessingAttempt(research_job_id=no_text.id, paper_id=unavailable.id,
                                          operation="acquire", outcome="failed", stage="download", started_at=NOW))
    nothing = _job(session, "outcome nothing", JobStatus.PENDING)
    session.commit()
    expected = {found: "gap_found", abstained: "abstained", gap_failed: "failed", findings_failed: "failed",
                not_run: "not_run", ineligible: "not_eligible", running: "running", no_text: "no_usable_full_text", nothing: "not_started"}
    assert {job.topic: project(session, job.id)["outcome"] for job in expected} == {job.topic: value for job, value in expected.items()}


def test_job_list_includes_the_projected_outcome(tmp_path):
    from fastapi.testclient import TestClient
    from app.db.base import Base
    from app.db.session import create_session_factory, create_sqlite_engine
    from app.main import create_app
    engine = create_sqlite_engine("sqlite:///" + (tmp_path / "list.db").as_posix()); Base.metadata.create_all(engine)
    with TestClient(create_app(session_factory=create_session_factory(engine)), headers={"X-Blindspot-Request": "1"}) as client:
        job = client.post("/api/jobs", json={"topic": "Outcome in list"}).json()
        listed = client.get("/api/jobs").json()[0]
        assert listed["id"] == job["id"] and listed["outcome"] == client.get(f"/api/jobs/{job['id']}").json()["workflow"]["outcome"] == "not_started"
    engine.dispose()


def test_no_stage_claims_sufficient_coverage(session):
    job = _supported_pair(session, "no adjective")
    session.commit()
    for stage in project(session, job.id)["stages"].values():
        assert "coverage" not in stage
        assert "sufficient" not in f"{stage['label']} {stage['measure']} {stage['detail']}".lower()


def test_report_states_the_same_workflow_status_and_uses_latest_assessment(session):
    job = _job(session, "report agreement")
    paper, chunk, _ = _paper(session, job, 0)
    claim = _claim(session, job, paper, chunk, assessment=SemanticSupportStatus.INSUFFICIENT_EVIDENCE, assessed_at=NOW - timedelta(days=1))
    _assess(session, job, claim, SemanticSupportStatus.SUPPORTED, NOW)  # newer assessment must win
    session.commit()
    state = project(session, job.id)
    report = build_research_report(session, job.id)
    for name, key in (("Evidence", "evidence"), ("Findings", "findings"), ("Research gaps", "gaps")):
        stage = state["stages"][key]
        assert f"- {name}: {stage['label']} — {stage['measure']}." in report
    assert "Automated semantic assessment: supported" in report
    assert state["assessment_statuses"]["supported"] == 1
    # The gap reason appears in the workflow section and once in the gaps section, not more.
    assert report.count(state["stages"]["gaps"]["detail"]) == 2
