"""Run one explicitly authorised, cloud-free preparation validation.

This creates a new job and runs only discovery, reviewed-source resolution,
bounded PDF acquisition/extraction, topic screening, and final analysis-paper
selection.  It does not construct a cloud client or invoke Agent 1, semantic
assessment, Agent 2, or novelty screening.

Example (CMD, from D:\\Blindspot):
  D:\\Blindspot\\.venv\\Scripts\\python.exe backend\\scripts\\run_preparation_stage.py ^
    "graph neural networks for misinformation detection" --authorize-live-preparation
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from sqlalchemy import func, select  # noqa: E402

from app.core.config import ConfigurationError, load_openalex_settings  # noqa: E402
from app.db.session import create_session_factory, create_sqlite_engine  # noqa: E402
import app.models.research  # noqa: F401,E402
from app.models.research import ModelRun, ResearchJob, ResearchJobPaper, SourceDocument  # noqa: E402
from app.services.autonomous_research import AutonomousResearchOrchestrator  # noqa: E402
from app.services.discovery_quality import OpenAlexSourceAdapter, QualityDiscoveryService  # noqa: E402
from app.services.document_attempts import job_document_state  # noqa: E402
from app.services.openalex import OpenAlexClient  # noqa: E402
from app.services.source_resolution import resolve_paper_source  # noqa: E402
from app.services.web_fulltext import PROCESSING_LOCK  # noqa: E402

DEFAULT_ANALYSIS_PAPERS = 3
DEFAULT_RECOVERY_ATTEMPTS = 3
DEFAULT_DISCOVERY_BUDGET = 30
DEFAULT_DB = BACKEND / "blindspot.db"


def _diagnostic(session, job, corpus) -> dict[str, object]:
    """Return public, persisted preparation facts without local paths or secrets."""
    selected = set(corpus.selected_paper_ids)
    records = []
    links = session.scalars(select(ResearchJobPaper).where(
        ResearchJobPaper.research_job_id == job.id,
    ).order_by(ResearchJobPaper.relevance_score.desc(), ResearchJobPaper.paper_id)).all()
    for link in links:
        paper = link.paper
        state = job_document_state(session, job.id, paper)
        document = session.scalar(select(SourceDocument).where(
            SourceDocument.paper_id == paper.id,
        ).order_by(SourceDocument.created_at, SourceDocument.id).limit(1))
        decision = resolve_paper_source(paper)
        source_url = document.source_url if document and document.source_url else decision.normalized_url
        if paper.id in selected:
            reason = "Selected after verified full-text preparation and topic screening."
        elif state.get("attempt", {}).get("outcome") == "failed":
            reason = state.get("message") or "Recorded preparation attempt failed."
        elif state["status"] in {"unavailable", "unsupported"}:
            reason = state.get("message") or decision.reason
        elif state.get("can_acquire") or state.get("can_extract"):
            reason = "Approved source remained unprepared within the bounded recovery plan."
        else:
            reason = link.decision_reason or "Not selected by bounded preparation."
        records.append({
            "paper_id": paper.id,
            "title": paper.title,
            "selected": paper.id in selected,
            "source_url": source_url,
            "source_status": state["status"],
            "topic_relevance": ("confirmed_mismatch" if "confirmed_mismatch" in (link.decision_reason or "")
                                else "uncertain" if "classification: uncertain" in (link.decision_reason or "")
                                else "confirmed_match"),
            "exclusion_or_selection_reason": reason,
        })
    return {
        "job_id": job.id,
        "topic": job.topic,
        "mode": "preparation_only",
        "cloud_requests": 0,
        "limits": {
            "analysis_papers": DEFAULT_ANALYSIS_PAPERS,
            "recovery_attempts": DEFAULT_RECOVERY_ATTEMPTS,
            "discovery_budget": DEFAULT_DISCOVERY_BUDGET,
        },
        "prepared_corpus": {
            "fingerprint": corpus.fingerprint,
            "selected_paper_ids": list(corpus.selected_paper_ids),
            "papers": [item.__dict__ for item in corpus.papers],
            "coverage": corpus.coverage,
        },
        "papers": records,
        "model_runs_created": session.scalar(select(func.count(ModelRun.id)).where(ModelRun.research_job_id == job.id)) or 0,
    }


def main(argv=None, *, session_factory=None, discovery_factory=None, downloader_factory=None,
         orchestrator_class=AutonomousResearchOrchestrator, out=print) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("topic", help="Research topic for a new isolated preparation-only job.")
    parser.add_argument("--authorize-live-preparation", action="store_true",
                        help="Required acknowledgement that this will call discovery and approved PDF sources.")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="SQLite database path (defaults to backend/blindspot.db).")
    args = parser.parse_args(argv)
    if not args.authorize_live_preparation:
        out("Refused: --authorize-live-preparation is required; no job or network activity was created.")
        return 2
    topic = " ".join(args.topic.split())
    if not topic:
        out("Refused: a non-empty topic is required.")
        return 2
    database = Path(args.db).resolve()
    if session_factory is None and not database.is_file():
        out("Refused: the requested SQLite database does not exist.")
        return 2
    if not PROCESSING_LOCK.acquire(blocking=False):
        out("Refused: another local document workflow is in progress.")
        return 3
    try:
        factory = session_factory or create_session_factory(create_sqlite_engine(f"sqlite:///{database.as_posix()}"))
        with factory() as session:
            job = ResearchJob(topic=topic)
            session.add(job)
            session.commit()
            try:
                discover = discovery_factory or (lambda: QualityDiscoveryService(
                    OpenAlexSourceAdapter(OpenAlexClient(load_openalex_settings()))))
                orchestrator = orchestrator_class(discover, downloader_factory=downloader_factory,
                                                  shortlist_limit=DEFAULT_ANALYSIS_PAPERS,
                                                  max_recovery_papers=DEFAULT_RECOVERY_ATTEMPTS)
                corpus = orchestrator.prepare_only(session, job)
                session.commit()
            except (ConfigurationError, RuntimeError) as error:
                session.rollback()
                out(f"Preparation blocked for job {job.id}: {type(error).__name__}.")
                return 3
            except Exception:
                session.rollback()
                out(f"Preparation failed for job {job.id}; inspect persisted sanitized attempt outcomes.")
                return 1
            out(json.dumps(_diagnostic(session, job, corpus), indent=2, default=str))
            return 0
    finally:
        PROCESSING_LOCK.release()


if __name__ == "__main__":
    raise SystemExit(main())
