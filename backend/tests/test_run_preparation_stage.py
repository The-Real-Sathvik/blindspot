"""Offline safety checks for the explicitly invoked preparation diagnostic."""
from __future__ import annotations

import json

from sqlalchemy import select

from app.db.base import Base
from app.db.session import create_session_factory, create_sqlite_engine
from app.models.research import ModelRun, Paper, ResearchJob, ResearchJobPaper
from scripts import run_preparation_stage as diagnostic


def _factory(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{(tmp_path / 'preparation.db').as_posix()}")
    Base.metadata.create_all(engine)
    return create_session_factory(engine), engine


def test_refuses_without_explicit_live_preparation_authorization(tmp_path):
    factory, engine = _factory(tmp_path)
    discovered, lines = [], []
    class Discovery:
        def discover(self, *_args, **_kwargs):
            discovered.append(True)
    try:
        result = diagnostic.main(["a topic"], session_factory=factory,
                                 discovery_factory=lambda: Discovery(), out=lines.append)
        assert result == 2 and not discovered
        with factory() as session:
            assert session.scalars(select(ResearchJob)).all() == []
    finally:
        engine.dispose()


def test_preparation_diagnostic_is_cloud_free_and_reports_unprepared_reason(tmp_path):
    factory, engine = _factory(tmp_path)
    lines = []
    class Discovery:
        def discover(self, session, job, **_kwargs):
            paper = Paper(title="Metadata-only candidate", authors=[], openalex_id="W-preparation-cli", open_access_metadata={})
            session.add(ResearchJobPaper(research_job=job, paper=paper, included=True, relevance_score=1.0))
    try:
        result = diagnostic.main(["Preparation test topic", "--authorize-live-preparation"],
                                 session_factory=factory, discovery_factory=lambda: Discovery(), out=lines.append)
        report = json.loads(lines[-1])
        assert result == 0
        assert report["mode"] == "preparation_only" and report["cloud_requests"] == 0
        assert report["model_runs_created"] == 0 and report["prepared_corpus"]["selected_paper_ids"] == []
        assert report["papers"][0]["source_status"] == "unavailable"
        assert report["papers"][0]["exclusion_or_selection_reason"]
        with factory() as session:
            assert session.scalars(select(ModelRun)).all() == []
    finally:
        engine.dispose()


def test_preparation_diagnostic_enforces_three_recovery_attempts(tmp_path, monkeypatch):
    factory, engine = _factory(tmp_path)
    lines, states, calls = [], {}, []
    class Discovery:
        def discover(self, session, job, **_kwargs):
            shortlist = Paper(title="No source", authors=[], openalex_id="W-cli-short", open_access_metadata={})
            session.add(ResearchJobPaper(research_job=job, paper=shortlist, included=True, relevance_score=1.0))
            session.flush(); states[shortlist.id] = {"status": "unavailable", "can_acquire": False, "can_extract": False}
            for index in range(4):
                paper = Paper(title=f"Approved candidate {index}", authors=[], openalex_id=f"W-cli-{index}", open_access_metadata={})
                session.add(ResearchJobPaper(research_job=job, paper=paper, included=False, relevance_score=.9 - index / 100))
                session.flush(); states[paper.id] = {"status": "available_for_acquisition", "can_acquire": True, "can_extract": False}
    def state(_session, _job_id, paper):
        return states[paper.id]
    def attempt(_session, _job_id, paper, operation, **_kwargs):
        calls.append((paper.id, operation))
        states[paper.id] = ({"status": "downloaded", "can_acquire": False, "can_extract": True}
                            if operation == "acquire" else {"status": "extracted", "can_acquire": False, "can_extract": False})
        return states[paper.id]
    monkeypatch.setattr("app.services.autonomous_research.job_document_state", state)
    monkeypatch.setattr("app.services.autonomous_research.perform_attempt", attempt)
    monkeypatch.setattr(diagnostic, "job_document_state", state)
    try:
        result = diagnostic.main(["Bounded preparation", "--authorize-live-preparation"],
                                 session_factory=factory, discovery_factory=lambda: Discovery(), out=lines.append)
        report = json.loads(lines[-1])
        assert result == 0 and len(calls) == 6  # three recovery papers: acquire + extract each
        assert report["limits"]["recovery_attempts"] == 3
        with factory() as session:
            assert session.scalars(select(ModelRun)).all() == []
    finally:
        engine.dispose()
