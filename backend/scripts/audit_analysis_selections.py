"""Read-only audit of saved analyzed-paper selections against each run's own record.

For every job it compares:
  saved     ResearchJobPaper.analysis_selected (what is stored now)
  run       papers the autonomous run marked JobPaperStatus.ANALYZED when it
            finalized its set (recorded only since commit e7881b7)
  outcome   the run's recorded result; "insufficient full-text evidence" means
            the run finalized no papers

Verdicts:
  match          saved == run record
  mismatch       saved differs from the run record or contradicts the outcome
  cannot_verify  no run record exists (never run autonomously, or run before
                 selections were recorded)

The database is opened read-only (SQLite mode=ro); nothing is written to it.
Output goes only to data/reports/selection_audit/ (git-ignored).

Usage (PowerShell, from D:\\Blindspot\\backend):
  ..\\.venv\\Scripts\\python.exe scripts\\audit_analysis_selections.py [--db <path-to-copy.db>]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

import app.models.research  # noqa: F401,E402
from app.models.research import (DocumentProcessingAttempt, ModelRun, ResearchJob, ResearchJobPaper)  # noqa: E402
from app.schemas.research import JobPaperStatus, JobStatus  # noqa: E402
from app.services.job_state import analysis_paper_ids  # noqa: E402  (read-only)

OUT = BACKEND.parent / "data" / "reports" / "selection_audit"
# Commit e7881b7 ("finalize source-verified analysis paper sets") introduced the
# ANALYZED marking; runs that finished before it left no run record.
SELECTION_RECORDING_SINCE = datetime(2026, 11, 26, 16, 38, 30, tzinfo=timezone.utc)
INSUFFICIENT = "insufficient full-text evidence"


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def audit(session: Session) -> list[dict]:
    rows = []
    for job in session.scalars(select(ResearchJob).order_by(ResearchJob.created_at)):
        links = session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)).all()
        saved = sorted(link.paper_id for link in links if link.analysis_selected)
        run_marked = sorted(link.paper_id for link in links if link.status == JobPaperStatus.ANALYZED)
        own_extracts = set(session.scalars(select(DocumentProcessingAttempt.paper_id).where(
            DocumentProcessingAttempt.research_job_id == job.id, DocumentProcessingAttempt.operation == "extract",
            DocumentProcessingAttempt.outcome == "succeeded")))
        model_runs = session.scalar(select(ModelRun.id).where(ModelRun.research_job_id == job.id).limit(1)) is not None
        ran_autonomously = job.status != JobStatus.PENDING
        insufficient = bool(job.error_info and INSUFFICIENT in job.error_info)
        updated = _utc(job.updated_at)
        recorded_era = updated is not None and updated >= SELECTION_RECORDING_SINCE
        reasons = []
        if run_marked:
            verdict = "match" if saved == run_marked else "mismatch"
            if verdict == "mismatch":
                reasons.append(f"saved {len(saved)} paper(s) but the run marked {len(run_marked)} as analyzed")
        elif ran_autonomously and insufficient:
            verdict = "match" if not saved else "mismatch"
            if saved:
                reasons.append(f"the run recorded '{INSUFFICIENT}' (it finalized no papers), yet {len(saved)} paper(s) are saved as analyzed")
        elif ran_autonomously and recorded_era and saved:
            # A commit time does not prove which code the server was running, so this is not called a mismatch.
            verdict = "cannot_verify"
            reasons.append("the run finished after selection recording was committed but marked no paper as analyzed; "
                           "the server may still have been running older code")
        else:
            verdict = "cannot_verify"
            if not ran_autonomously:
                reasons.append("never run autonomously (pending); any saved selection came from a manual flow or an older read-time derivation")
            else:
                reasons.append("run finished before run selections were recorded (commit e7881b7)")
        borrowed = [paper for paper in saved if paper not in own_extracts]
        rows.append({
            "job_id": job.id, "topic": job.topic, "status": job.status.value, "updated_at": updated.isoformat() if updated else None,
            "recorded_outcome": job.error_info, "model_runs": model_runs,
            "saved_selection": saved, "run_marked_analyzed": run_marked,
            "shown_now": analysis_paper_ids(session, job.id),
            "saved_without_own_extraction": borrowed,
            "verdict": verdict, "reasons": reasons,
        })
    return rows


def markdown(rows: list[dict], db: str) -> str:
    counts = {verdict: sum(row["verdict"] == verdict for row in rows) for verdict in ("match", "mismatch", "cannot_verify")}
    lines = [f"# Analysis-selection audit", "", f"Database (read-only): `{db}`", f"Generated: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", "",
             f"match: {counts['match']} · mismatch: {counts['mismatch']} · cannot verify: {counts['cannot_verify']}", "",
             "| Job | Topic | Status | Saved | Run-marked | Shown now | Borrowed evidence | Verdict | Reason |", "|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        lines.append(f"| {row['job_id'][:8]} | {row['topic'][:40]} | {row['status']} | {len(row['saved_selection'])} | {len(row['run_marked_analyzed'])} | "
                     f"{len(row['shown_now'])} | {len(row['saved_without_own_extraction'])} | {row['verdict']} | {'; '.join(row['reasons'])} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=str(BACKEND / "blindspot.db"))
    args = parser.parse_args()
    db = Path(args.db).resolve()
    engine = create_engine(f"sqlite:///file:{db.as_posix()}?mode=ro&uri=true")
    with Session(engine) as session:
        rows = audit(session)
        if session.new or session.dirty or session.deleted:
            raise RuntimeError("Audit attempted a write; aborting without output.")
    engine.dispose()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "selection_audit.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    (OUT / "selection_audit.md").write_text(markdown(rows, str(db)), encoding="utf-8")
    print(markdown(rows, str(db)))
    print(f"Wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
