"""Reads never write, and an orphaned "processing" job is shown as interrupted."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text, update

from app.db.base import Base
from app.db.session import create_session_factory, create_sqlite_engine
from app.main import create_app
from app.models.research import (ClaimEvidence, DocumentProcessingAttempt, EvidenceChunk, ExtractedClaim, ModelRun, Paper,
    ResearchJob, ResearchJobPaper, SourceDocument)
from app.schemas.research import AgentRole, CitationCheckStatus, ClaimType, ExtractionOutcomeStatus, JobStatus, ModelRunStatus
from app.services import job_state
from app.services.job_state import project, run_state

OLD = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def api(tmp_path):
    engine = create_sqlite_engine("sqlite:///" + (tmp_path / "reads.db").as_posix())
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with TestClient(create_app(session_factory=factory), headers={"X-Blindspot-Request": "1"}) as client:
        yield client, factory, engine
    engine.dispose()


def snapshot(engine) -> dict:
    """Row count and content hash of every table (selection tables included)."""
    result = {}
    with engine.connect() as connection:
        for table in sorted(inspect(engine).get_table_names()):
            rows = sorted(repr(tuple(row)) for row in connection.execute(text(f'SELECT * FROM "{table}"')))
            result[table] = (len(rows), sha256("\n".join(rows).encode()).hexdigest())
    return result


def _paper(session, job, key, *, selected=False, evidence=True, upload=False):
    paper = Paper(title=f"Paper {key}", authors=[], openalex_id=f"W-read-{key}", open_access_metadata={})
    session.add(ResearchJobPaper(research_job=job, paper=paper, included=True, analysis_selected=selected, relevance_score=0.5))
    chunk = None
    if evidence:
        source = "user-upload:unverified" if upload else None
        doc = SourceDocument(paper=paper, document_type="pdf", status="available", content_hash=f"hash-{key}", source_url=source)
        body = f"Paper {key} reports a result."
        chunk = EvidenceChunk(source_document=doc, page_number=1, chunk_index=0, start_offset=0, end_offset=len(body), text=body)
        session.add(chunk)
    session.flush()
    return paper, chunk


def _claim(session, job, paper, chunk):
    run = ModelRun(research_job=job, agent_role=AgentRole.CLAIM_EXTRACTION, model_tag="gemini-3.5-flash-lite", model_config={},
                   prompt_template_version="claim-extraction-v3", status=ModelRunStatus.SUCCESS, outcome_status=ExtractionOutcomeStatus.CLAIMS_EXTRACTED)
    claim = ExtractedClaim(paper=paper, model_run=run, claim_type=ClaimType.RESULT, claim_text=chunk.text)
    session.add(ClaimEvidence(claim=claim, evidence_chunk=chunk, quotation_text=chunk.text, quote_start_offset=0, quote_end_offset=len(chunk.text),
                              quotation_status=CitationCheckStatus.VALID, source_location_status=CitationCheckStatus.VALID))
    session.flush()


def build_every_kind_of_job(factory) -> dict:
    with factory() as session:
        jobs = {}
        # Manual PENDING job with evidence but no saved selection: the read path used to save a derived one.
        jobs["manual_pending"] = ResearchJob(topic="Manual pending with evidence", status=JobStatus.PENDING)
        # PENDING job with no evidence at all.
        jobs["never_run"] = ResearchJob(topic="Never run", status=JobStatus.PENDING)
        # Autonomous run with a finalized selection, an extra candidate with evidence, and a claim.
        jobs["finalized"] = ResearchJob(topic="Finalized run", status=JobStatus.COMPLETED)
        # Autonomous run that finalized nothing; a candidate's evidence appeared later.
        jobs["finalized_none"] = ResearchJob(topic="Run finalized nothing", status=JobStatus.COMPLETED)
        # Legacy run: claim extraction ran before selections were recorded.
        jobs["legacy"] = ResearchJob(topic="Legacy run", status=JobStatus.COMPLETED)
        # Orphaned run: stored as processing long ago.
        jobs["orphaned"] = ResearchJob(topic="Orphaned run", status=JobStatus.PROCESSING)
        # Manual job with an unverified upload (identity-review read path).
        jobs["upload"] = ResearchJob(topic="Unverified upload", status=JobStatus.PENDING)
        session.add_all(jobs.values()); session.flush()
        _paper(session, jobs["manual_pending"], "mp")
        _paper(session, jobs["never_run"], "nr", evidence=False)
        paper, chunk = _paper(session, jobs["finalized"], "f1", selected=True)
        _claim(session, jobs["finalized"], paper, chunk)
        _paper(session, jobs["finalized"], "f2")
        _paper(session, jobs["finalized_none"], "fn")
        paper, chunk = _paper(session, jobs["legacy"], "lg")
        _claim(session, jobs["legacy"], paper, chunk)
        _paper(session, jobs["orphaned"], "or", selected=True)
        _paper(session, jobs["upload"], "up", upload=True)
        session.flush()
        session.execute(update(ResearchJob).where(ResearchJob.id == jobs["orphaned"].id).values(updated_at=OLD, created_at=OLD))
        session.commit()
        return {name: job.id for name, job in jobs.items()}


# Expected report status per fixture: only settled, evidence-backed jobs have a report; the rest are refused with 409.
REPORT_STATUS = {"manual_pending": 409, "never_run": 409, "finalized": 200, "finalized_none": 409, "legacy": 200,
                 "orphaned": 409, "upload": 409}


def read_everything(client, job_id, report_status):
    for path in ["", "/papers", "/evidence", "/claims", "/gaps"]:
        assert client.get(f"/api/jobs/{job_id}{path}").status_code == 200, path
    for path in ["/report", "/report.pdf", "/report.pdf?download=1"]:  # both outcomes must be write-free
        assert client.get(f"/api/jobs/{job_id}{path}").status_code == report_status, path
    for paper in client.get(f"/api/jobs/{job_id}/papers").json():
        assert client.get(f"/api/jobs/{job_id}/papers/{paper['id']}/document").status_code == 200
        document_id = paper["document"].get("document_id")
        if document_id and paper["document"].get("source", "").startswith("User-uploaded"):
            client.get(f"/api/jobs/{job_id}/papers/{paper['id']}/documents/{document_id}/identity")  # may be 409; must not write


def test_no_read_endpoint_writes_for_any_kind_of_job(api):
    client, factory, engine = api
    jobs = build_every_kind_of_job(factory)
    before = snapshot(engine)
    assert client.get("/api/jobs?limit=100").status_code == 200
    for name, job_id in jobs.items():
        read_everything(client, job_id, REPORT_STATUS[name])
    read_everything(client, jobs["manual_pending"], 409)  # repeated reads too
    read_everything(client, jobs["finalized"], 200)
    assert snapshot(engine) == before


def test_manual_pending_selection_is_shown_but_not_saved(api):
    client, factory, engine = api
    jobs = build_every_kind_of_job(factory)
    job_id = jobs["manual_pending"]
    workflow = client.get(f"/api/jobs/{job_id}").json()["workflow"]
    papers = client.get(f"/api/jobs/{job_id}/papers").json()
    evidence = client.get(f"/api/jobs/{job_id}/evidence").json()
    assert len(workflow["analysis_paper_ids"]) == 1 and workflow["evidence_chunk_count"] == 1
    assert [p["analysis_selected"] for p in papers] == [True] and len(evidence) == 1
    with factory() as session:
        stored = session.query(ResearchJobPaper).filter_by(research_job_id=job_id).one()
        assert stored.analysis_selected is False


def test_finalized_selection_is_never_expanded_by_reads(api):
    client, factory, _ = api
    jobs = build_every_kind_of_job(factory)
    shown = client.get(f"/api/jobs/{jobs['finalized']}").json()["workflow"]["analysis_paper_ids"]
    papers = {p["title"]: p["analysis_selected"] for p in client.get(f"/api/jobs/{jobs['finalized']}/papers").json()}
    assert len(shown) == 1 and papers == {"Paper f1": True, "Paper f2": False}
    assert client.get(f"/api/jobs/{jobs['finalized_none']}").json()["workflow"]["analysis_paper_ids"] == []


def test_orphaned_run_is_shown_as_interrupted_without_changing_stored_status(api):
    client, factory, _ = api
    jobs = build_every_kind_of_job(factory)
    job_id = jobs["orphaned"]
    workflow = client.get(f"/api/jobs/{job_id}").json()["workflow"]
    assert workflow["running"] is False and workflow["run_state"]["state"] == "interrupted"
    assert workflow["run_state"]["last_update"].startswith("2026-01-01")
    statuses = {key: stage["status"] for key, stage in workflow["stages"].items()}
    assert "running" not in statuses.values() and "interrupted" in statuses.values()
    interrupted = next(stage for stage in workflow["stages"].values() if stage["status"] == "interrupted")
    assert interrupted["label"] == "Interrupted" and "stopped unexpectedly" in interrupted["detail"] and "2026-01-01" in interrupted["detail"]
    listed = next(job for job in client.get("/api/jobs?limit=100").json() if job["id"] == job_id)
    assert listed["status"] == "processing" and listed["run_state"] == "interrupted" and listed["last_update"].startswith("2026-01-01")
    assert "stopped unexpectedly" in listed["run_message"]
    with factory() as session:
        assert session.get(ResearchJob, job_id).status == JobStatus.PROCESSING


def test_live_run_in_this_process_is_shown_as_running(api):
    client, factory, _ = api
    jobs = build_every_kind_of_job(factory)
    job_id = jobs["orphaned"]
    with job_state.track_run(job_id):
        workflow = client.get(f"/api/jobs/{job_id}").json()["workflow"]
        listed = next(job for job in client.get("/api/jobs?limit=100").json() if job["id"] == job_id)
        assert workflow["running"] is True and workflow["run_state"]["state"] == "running"
        assert "interrupted" not in {stage["status"] for stage in workflow["stages"].values()}
        assert listed["run_state"] == "running" and listed["run_message"] is None
    assert job_id not in job_state.ACTIVE_RUNS


def test_recent_activity_from_another_process_is_not_called_interrupted(session):
    job = ResearchJob(topic="Another process", status=JobStatus.PROCESSING)
    session.add(job); session.flush()
    session.add(DocumentProcessingAttempt(research_job_id=job.id, paper_id=_paper(session, job, "ap")[0].id, operation="acquire",
                                          outcome="started", stage="download", started_at=OLD))
    session.commit()
    session.execute(update(ResearchJob).where(ResearchJob.id == job.id).values(updated_at=OLD, created_at=OLD)); session.commit()
    assert run_state(session, job, now=OLD + timedelta(minutes=5))["state"] == "running"
    assert run_state(session, job, now=OLD + timedelta(minutes=11))["state"] == "interrupted"
    session.add(ModelRun(research_job=job, agent_role=AgentRole.CLAIM_EXTRACTION, model_tag="m", model_config={}, prompt_template_version="v",
                         status=ModelRunStatus.SUCCESS, created_at=OLD + timedelta(minutes=9), updated_at=OLD + timedelta(minutes=9)))
    session.commit()
    assert run_state(session, job, now=OLD + timedelta(minutes=11))["state"] == "running"
    assert run_state(session, ResearchJob(topic="done", status=JobStatus.COMPLETED)) is None


def test_projection_has_no_write_side_effects_in_the_session(session):
    job = ResearchJob(topic="Session check", status=JobStatus.PENDING)
    session.add(job); session.flush()
    _paper(session, job, "sc")
    session.commit()
    project(session, job.id)
    assert not session.dirty and not session.new and not session.deleted
