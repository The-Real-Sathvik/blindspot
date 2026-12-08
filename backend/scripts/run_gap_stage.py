"""Run ONLY the gap stage (Agent 2) for an existing job.

Usage (PowerShell, from D:\\Blindspot\\backend):
  ..\\.venv\\Scripts\\python.exe scripts\\run_gap_stage.py <job_id> --consent [--db <path>]

- Refuses without --consent (cloud inference), for an unknown job, for a job
  stored as processing, and when the job's remaining shared budget is below
  one request (or 512 output tokens).
- Prints the planned request count (0 or 1) before any call.
- Calls the same orchestrator gap stage a normal run uses, so it records
  exactly as a normal run would. The cloud budget is capped at ONE request;
  claim extraction and assessment are not configured and cannot run.
- No retry: a provider failure is recorded as a terminal Agent 2 attempt.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from sqlalchemy import select  # noqa: E402

from app.db.session import create_session_factory, create_sqlite_engine  # noqa: E402
import app.models.research  # noqa: F401,E402
from app.models.research import EvidenceChunk, ResearchJob, ResearchJobPaper, SourceDocument  # noqa: E402
from app.schemas.research import JobStatus  # noqa: E402
from app.services import automated_provisional_gaps as agent2  # noqa: E402
from app.services.autonomous_research import AutonomousResearchOrchestrator  # noqa: E402
from app.services.job_budget import MIN_OUTPUT_TOKENS_PER_REQUEST, remaining_cloud_budget  # noqa: E402
from app.services.model_config import AgentModelAssignment, InferenceProvider  # noqa: E402

# The same assignment the run endpoint uses for Agent 2.
GAP_ASSIGNMENT = AgentModelAssignment(provider=InferenceProvider.GEMINI, model_tag="gemini-3.5-flash-lite", output_tokens=512,
                                      gemini_response_mode="plain_text", prompt_template_version="automated-provisional-gap-v2")


def cloud_runner(max_requests: int, max_output_tokens: int):
    """The run endpoint's Gemini router, with a budget of exactly max_requests."""
    from app.core.config import load_cloud_inference_settings
    from app.services.cloud_inference import CloudBudget, CloudInferenceRouter, GeminiClient
    from app.services.model_config import BlindspotModelConfig
    settings = load_cloud_inference_settings()
    budget = CloudBudget(max_requests=max_requests, max_output_tokens_total=max_output_tokens)
    return CloudInferenceRouter(BlindspotModelConfig(gap_detection=GAP_ASSIGNMENT), settings,
                                gemini=GeminiClient(api_key=settings.gemini_api_key, budget=budget))


def plan(session, job) -> tuple[int, str]:
    """Read-only prediction of whether Agent 2 would send a request (mirrors its pre-request checks)."""
    allowed = frozenset(session.scalars(select(EvidenceChunk.id).join(SourceDocument)
        .join(ResearchJobPaper, ResearchJobPaper.paper_id == SourceDocument.paper_id)
        .where(ResearchJobPaper.research_job_id == job.id, ResearchJobPaper.analysis_selected.is_(True))).all())
    source_packet = agent2.prepare_packet(session, job.id, allowed_chunk_ids=allowed)
    groups = agent2.comparable_groups(session, job.id, source_packet, maximum=1)
    if not groups:
        return 0, "Not comparable: no structured comparability-v2 paper pair is eligible."
    group = groups[0]
    packet = agent2.fit_packet(agent2.AutomatedPacket(
        tuple(item for item in source_packet.supporting if item["paper_id"] in group),
        tuple(item for item in source_packet.counterevidence if item["paper_id"] in group),
    ), GAP_ASSIGNMENT)
    if {item["paper_id"] for item in packet.supporting} != set(group):
        return 0, "Not sent: fitting the comparable group would omit an analyzed paper."
    if not packet.eligible:
        return 0, "Not eligible: fewer than two papers have a qualifying supported finding."
    if not any(item["anchors"] for item in packet.supporting):
        return 0, "No supported limitation or future direction to anchor a gap."
    verdict = agent2._comparability_verdict(session, job.id, packet)
    if not verdict["passed"]:
        return 0, "Not comparable: the papers share too few task, dataset or metric terms."
    scores = ", ".join(str(pair["score"]) for pair in verdict["pairs"])
    return 1, (f"Packet: {len(packet.supporting)} supporting findings from {len({i['paper_id'] for i in packet.supporting})} papers, "
               f"{sum(i['anchors'] for i in packet.supporting)} anchors; comparability scores {scores} (threshold {verdict['threshold']}). "
               "A previous identical Agent 2 attempt, if any, is reused instead.")


def main(argv=None, *, session_factory=None, runner_factory=cloud_runner, out=print) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job_id")
    parser.add_argument("--consent", action="store_true", help="explicit consent to send the selected evidence to Gemini (one request)")
    parser.add_argument("--db", default=str(BACKEND / "blindspot.db"))
    args = parser.parse_args(argv)
    if not args.consent:
        out("Refused: --consent is required before any cloud request.")
        return 2
    factory = session_factory or create_session_factory(create_sqlite_engine(f"sqlite:///{Path(args.db).resolve().as_posix()}"))
    with factory() as session:
        job = session.get(ResearchJob, args.job_id)
        if job is None:
            out("Refused: unknown job.")
            return 2
        if job.status == JobStatus.PROCESSING:
            out("Refused: the job is stored as processing; a run may be in progress.")
            return 2
        requests_remaining, tokens_remaining = remaining_cloud_budget(session, job.id)
        if requests_remaining < 1 or tokens_remaining < MIN_OUTPUT_TOKENS_PER_REQUEST:
            out(f"Refused: remaining budget is {requests_remaining} requests and {tokens_remaining} output tokens; at least 1 and 512 are needed.")
            return 3
        planned, reason = plan(session, job)
        out(f"Job {job.id} ({job.topic}). Remaining budget: {requests_remaining} requests, {tokens_remaining} output tokens.")
        out(f"Planned requests: {planned} (at most 1). {reason}")
        session.commit()
        runner = runner_factory(1, MIN_OUTPUT_TOKENS_PER_REQUEST)  # capped to exactly one request
        orchestrator = AutonomousResearchOrchestrator(lambda: None, claim_runner=runner, gap_assignment=GAP_ASSIGNMENT,
                                                      max_gap_runs=1)
        outcome = orchestrator.run_gap_stage(session, job)
        out(f"Gap stage outcome: {outcome}")
        return 1 if outcome == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
