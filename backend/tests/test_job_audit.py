import importlib.util
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.base import Base
from app.db.session import create_session_factory, create_sqlite_engine
from app.main import create_app
from app.models.research import Paper, ResearchJob, ResearchJobPaper, SearchRun
from app.schemas.research import JobStatus

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_jobs.py"
spec = importlib.util.spec_from_file_location("audit_jobs", SCRIPT)
audit_jobs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit_jobs)


def _row(**values):
    base = {"stored_status": "completed", "searches": 5, "papers": 20, "model_runs": 6, "findings": 4, "gaps": 0,
            "gap_stage": "abstained", "report_kind": "research", "report_reason": "", "error_info": "", "run_state": "",
            "run_message": "", "topic": "Some topic", "status_note": ""}
    base.update(values)
    return base


def test_no_gap_is_not_failure_and_empty_is_not_incomplete():
    assert audit_jobs.classify(_row())[0] == "completed_findings_no_gap"
    assert audit_jobs.classify(_row(gaps=1, gap_stage="gap_found"))[0] == "completed_findings_and_gap"
    outcome, reason = audit_jobs.classify(_row(gaps=1, gap_stage="not_eligible"))
    assert outcome == "completed_findings_no_gap" and "earlier run" in reason
    assert audit_jobs.classify(_row(stored_status="pending", searches=0, papers=0, model_runs=0, findings=0))[0] == "never_started"
    assert audit_jobs.classify(_row(stored_status="pending", searches=0, papers=10, model_runs=0, findings=0,
                                    report_kind="blocked"))[0] == "incomplete_or_interrupted"
    assert audit_jobs.classify(_row(stored_status="failed", error_info="boom"))[0] == "failed"


def test_manual_workflow_job_with_report_is_classified_by_evidence_and_noted():
    row = _row(stored_status="pending", findings=1, gap_stage="not_eligible")
    assert audit_jobs.classify(row)[0] == "completed_findings_no_gap"
    assert "never set to completed" in row["status_note"]


def test_audit_reads_a_snapshot_and_never_writes_the_source(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    engine = create_sqlite_engine("sqlite:///" + source.as_posix())
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with factory() as session:
        done = ResearchJob(topic="Topic A", status=JobStatus.COMPLETED)
        empty = ResearchJob(topic="topic a!", status=JobStatus.PENDING)
        other = ResearchJob(topic="Topic B", status=JobStatus.PENDING)
        session.add_all([done, empty, other]); session.flush()
        session.add(SearchRun(research_job_id=other.id, source_name="openalex", query_text="b", requested_limit=5, retrieved_count=0))
        session.commit()
        ids = {"done": done.id, "empty": empty.id, "other": other.id}
    engine.dispose()
    before = source.read_bytes()
    monkeypatch.setattr(audit_jobs, "SNAPSHOT", tmp_path / "snap.db")
    rows = {r["job_id"]: r for r in audit_jobs.audit(source)}
    assert source.read_bytes() == before
    assert rows[ids["empty"]]["outcome"] == "never_started"
    assert rows[ids["empty"]]["repeat"] == "exact_redundant_record"          # same normalised topic, provably empty
    assert rows[ids["done"]]["repeat"] == "repeat_topic_distinct_execution"
    assert rows[ids["empty"]]["sidebar_default"] == "hidden"
    assert rows[ids["other"]]["sidebar_default"] == "visible"               # a search was recorded
    assert rows[ids["done"]]["sidebar_default"] == "visible"


@pytest.fixture
def web(tmp_path):
    engine = create_sqlite_engine("sqlite:///" + (tmp_path / "web.db").as_posix())
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with TestClient(create_app(session_factory=factory), headers={"X-Blindspot-Request": "1"}) as client:
        yield client, factory
    engine.dispose()


def test_job_list_reports_read_only_activity_counts(web, tmp_path):
    client, factory = web
    empty = client.post("/api/jobs", json={"topic": "Empty"}).json()["id"]
    used = client.post("/api/jobs", json={"topic": "Used"}).json()["id"]
    with factory() as session:
        paper = Paper(title="P", openalex_id="W1")
        session.add(paper); session.flush()
        session.add(ResearchJobPaper(research_job_id=used, paper_id=paper.id))
        session.add(SearchRun(research_job_id=used, source_name="openalex", query_text="q", requested_limit=5, retrieved_count=1))
        session.commit()
    db = tmp_path / "web.db"
    before = sqlite3.connect(db).execute("select count(*) from research_jobs").fetchone()
    listed = {j["id"]: j for j in client.get("/api/jobs?limit=100").json()}
    assert listed[empty]["activity"] == {"searches": 0, "papers": 0, "model_runs": 0}
    assert listed[used]["activity"] == {"searches": 1, "papers": 1, "model_runs": 0}
    assert sqlite3.connect(db).execute("select count(*) from research_jobs").fetchone() == before
