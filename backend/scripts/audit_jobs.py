"""Read-only audit of every saved research job.

Snapshots the database (SQLite online backup) to data/trial/job_audit_snapshot.db, reads only the copy, and writes
data/reports/job_audit/job_audit.csv and job_audit.md (git-ignored). No model calls, no network, no writes to the real DB.

Each job gets one primary outcome class plus independent flags:
  outcome    never_started | incomplete_or_interrupted | failed | completed_insufficient_evidence |
             completed_findings_and_gap | completed_findings_no_gap
  pipeline   current (V4 typed extraction) | legacy (V1-V3) | none (no extraction run)
  repeat     repeat_topic_distinct_execution | exact_redundant_record | (blank)
A repeated topic is never treated as a duplicate execution, and a no-gap outcome is never treated as a failure.
"exact_redundant_record" is used only when it can be proven: the job has no searches, papers, model runs or
evidence at all, and another job with the same normalised topic exists.

Run from backend/:  ..\\.venv\\Scripts\\python.exe scripts\\audit_jobs.py
"""
from __future__ import annotations

import argparse
import csv
import re
import sqlite3
import sys
import warnings
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

warnings.filterwarnings("ignore")
BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
OUT = ROOT / "data" / "reports" / "job_audit"
SNAPSHOT = ROOT / "data" / "trial" / "job_audit_snapshot.db"

OUTCOME_LABELS = {
    "never_started": "Never started / empty",
    "incomplete_or_interrupted": "Incomplete or interrupted",
    "failed": "Failed",
    "completed_insufficient_evidence": "Completed with insufficient evidence",
    "completed_findings_and_gap": "Completed with findings and gaps",
    "completed_findings_no_gap": "Completed with findings but no gap",
}


def snapshot(source: Path, target: Path = SNAPSHOT) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    src.backup(dst)
    dst.close(); src.close()
    return target


def normalise(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", topic.lower()).strip()


def classify(row: dict) -> tuple[str, str]:
    """Primary outcome and the recorded reason. Uses only stored facts; never infers success from a topic."""
    if row["stored_status"] == "pending" and not (row["searches"] or row["papers"] or row["model_runs"]):
        return "never_started", "Stored status pending; no search, paper or model run was ever recorded."
    if row["stored_status"] == "failed" or row["stored_status"] == "retriable_error":
        return "failed", f"Stored status {row['stored_status']}: {row['error_info'] or 'no error text recorded'}"
    if row["stored_status"] == "pending" and row["findings"] and row["report_kind"] == "research":
        row["status_note"] = ("Step-by-step (manual) workflow: the stored status was never set to completed, but findings "
                              "and a research report exist.")
    elif row["stored_status"] in {"pending", "processing"}:
        why = row["run_message"] or "Stored status is not terminal."
        dev = " Development/test record (topic names a controlled development phase)." if re.match(r"phase \d", row["topic"].lower()) else ""
        return "incomplete_or_interrupted", f"Stored status {row['stored_status']} ({row['run_state'] or 'no live run'}). {why}{dev}"
    # stored status completed, or a manual-workflow job with a report
    if row["report_kind"] == "limitations":
        return "completed_insufficient_evidence", row["error_info"] or "Completed without analyzable full-text evidence."
    if row["findings"] == 0:
        if (row["error_info"] or "").startswith("Automatic collection completed with insufficient"):
            return "completed_insufficient_evidence", row["error_info"]
        return "incomplete_or_interrupted", f"Stored status completed but no findings were saved; report blocked: {row['report_reason']}"
    if row["gaps"] > 0 and row["gap_stage"] == "gap_found":
        return "completed_findings_and_gap", "Findings saved and the gap stage recorded a provisional gap."
    note = {"not_eligible": "the eligibility gate found the findings insufficient for gap reasoning",
            "abstained": "the gap agent abstained", "failed": "the gap request failed (findings are intact)",
            "not_started": "the gap stage was not run"}.get(row["gap_stage"], f"gap stage {row['gap_stage']}")
    extra = f" A gap saved by an earlier run is still stored ({row['gaps']})." if row["gaps"] else ""
    return "completed_findings_no_gap", f"Findings saved; no current gap because {note}.{extra}"


def audit(db_path: Path) -> list[dict]:
    from sqlalchemy import func, select
    from app.db.session import create_session_factory, create_sqlite_engine
    from app.models.research import (AutomatedProvisionalGap, CandidateGap, ExtractedClaim, ModelRun, ResearchJob,
                                     ResearchJobPaper, SearchRun)
    from app.schemas.research import AgentRole
    from app.services.job_state import project, run_state

    factory = create_session_factory(create_sqlite_engine(f"sqlite:///{snapshot(db_path)}"))
    rows = []
    with factory() as session:
        for job in session.scalars(select(ResearchJob).order_by(ResearchJob.created_at)).all():
            workflow = project(session, job.id)
            selected = set(workflow["analysis_paper_ids"])
            runs = session.scalars(select(ModelRun).where(ModelRun.research_job_id == job.id)).all()
            extraction = sorted({r.prompt_template_version for r in runs if r.agent_role == AgentRole.CLAIM_EXTRACTION})
            claims = session.scalar(select(func.count(ExtractedClaim.id)).join(ModelRun).where(
                ModelRun.research_job_id == job.id, ModelRun.agent_role == AgentRole.CLAIM_EXTRACTION,
                ExtractedClaim.paper_id.in_(selected))) if selected else 0
            gaps = (session.scalar(select(func.count()).select_from(AutomatedProvisionalGap).where(AutomatedProvisionalGap.research_job_id == job.id))
                    + session.scalar(select(func.count()).select_from(CandidateGap).where(CandidateGap.research_job_id == job.id)))
            live = run_state(session, job)
            pipeline = ("current" if any("v4" in v for v in extraction) else "legacy" if extraction else "none")
            rows.append({
                "job_id": job.id, "short_id": job.id[:8], "topic": job.topic,
                "created_utc": job.created_at.strftime("%Y-%m-%d %H:%M"), "stored_status": job.status.value,
                "error_info": job.error_info or "", "run_state": live["state"] if live else "", "run_message": live["message"] if live else "",
                "searches": session.scalar(select(func.count()).select_from(SearchRun).where(SearchRun.research_job_id == job.id)),
                "papers": session.scalar(select(func.count()).select_from(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)),
                "analyzed_papers": len(selected), "evidence_passages": workflow["evidence_chunk_count"], "findings": claims, "gaps": gaps,
                "model_runs": len(runs), "extraction_contracts": " ".join(extraction), "pipeline": pipeline,
                "gap_stage": workflow["stages"]["gaps"]["status"], "report_kind": workflow["report_kind"] or "blocked",
                "report_reason": workflow.get("report_reason") or "", "status_note": ""})
    groups = defaultdict(list)
    for row in rows:
        row["outcome"], row["reason"] = classify(row)
        groups[normalise(row["topic"])].append(row)
    for members in groups.values():
        for row in members:
            others = [m for m in members if m is not row]
            row["same_topic_jobs"] = " ".join(m["short_id"] for m in others)
            row["repeat"] = ""
            if others:
                row["repeat"] = ("exact_redundant_record" if row["outcome"] == "never_started"
                                 else "repeat_topic_distinct_execution")
    for row in rows:
        # Same rule as frontend/src/workspace-filter.js neverStarted(): pending, not running, no search, no papers.
        row["sidebar_default"] = ("hidden" if row["stored_status"] == "pending" and not row["run_state"] and not row["searches"]
                                  and not row["papers"] else "visible")
        row["evaluation_use"] = evaluation_use(row)
    return rows


def evaluation_use(row: dict) -> str:
    """Pre-registered inclusion rule for the paper (docs/EVALUATION_INCLUSION_RULES.md). Independent of sidebar hiding."""
    if row["outcome"] == "never_started":
        return "excluded: no execution (counted in totals)"
    if re.match(r"phase \d", row["topic"].lower()):
        return "excluded: development fixture, not a research request (counted in totals)"
    if row["outcome"] == "incomplete_or_interrupted":
        return "reported as incomplete (counted in totals and failure rates)"
    if row["outcome"] == "failed":
        return "reported as failed (counted in totals and failure rates)"
    if row["pipeline"] == "current":
        return "primary set (current pipeline)"
    return "secondary set (legacy pipeline)"


FIELDS = ["short_id", "job_id", "topic", "created_utc", "stored_status", "outcome", "pipeline", "extraction_contracts", "repeat",
          "same_topic_jobs", "searches", "papers", "analyzed_papers", "evidence_passages", "findings", "gaps", "model_runs",
          "gap_stage", "report_kind", "reason", "status_note", "sidebar_default", "evaluation_use"]


def write(rows: list[dict]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "job_audit.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, FIELDS, extrasaction="ignore")
        writer.writeheader(); writer.writerows(rows)
    outcomes, pipelines = Counter(r["outcome"] for r in rows), Counter(r["pipeline"] for r in rows)
    hidden = [r for r in rows if r["sidebar_default"] == "hidden"]
    md = ["# Blindspot job audit", "",
          f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC} from a read-only snapshot. {len(rows)} jobs. "
          "Nothing was deleted or modified.", "", "## Outcomes", "", "| Outcome | Jobs |", "|---|---|"]
    md += [f"| {OUTCOME_LABELS[k]} | {outcomes.get(k, 0)} |" for k in OUTCOME_LABELS]
    md += ["", f"Pipeline: current (V4) {pipelines.get('current', 0)}, legacy (V1-V3) {pipelines.get('legacy', 0)}, "
           f"no extraction run {pipelines.get('none', 0)}.",
           f"Repeated topics: {sum(1 for r in rows if r['repeat'] == 'repeat_topic_distinct_execution')} distinct executions; "
           f"{sum(1 for r in rows if r['repeat'] == 'exact_redundant_record')} provably redundant empty records.", "",
           "## All jobs", "", "| Job | Created | Topic | Status | Outcome | Pipeline | Analyzed | Findings | Gaps | Repeat | Sidebar | Reason |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    md += [f"| {r['short_id']} | {r['created_utc']} | {r['topic']} | {r['stored_status']} | {OUTCOME_LABELS[r['outcome']]} | {r['pipeline']} "
           f"{r['extraction_contracts']} | {r['analyzed_papers']} | {r['findings']} | {r['gaps']} | {r['repeat'].replace('_', ' ')} | "
           f"{r['sidebar_default']} | {r['reason'].replace('|', '/')} |" for r in rows]
    md += ["", "## Hidden from the sidebar by default", ""]
    md += [f"- `{r['short_id']}` {r['topic']}: {OUTCOME_LABELS[r['outcome']]}" + (" (redundant: same topic as "
           f"{r['same_topic_jobs']})" if r["repeat"] == "exact_redundant_record" else "") for r in hidden] or ["- none"]
    (OUT / "job_audit.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} | jobs {len(rows)} | " + ", ".join(f"{k} {v}" for k, v in outcomes.items()) + f" | hidden {len(hidden)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=str(BACKEND / "blindspot.db"))
    write(audit(Path(parser.parse_args().db)))
