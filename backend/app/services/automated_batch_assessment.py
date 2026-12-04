"""Batched automated semantic assessment: one request judges up to five claims of one paper.

Contract (plain text): one line per claim,
    CLAIM | STATUS | RATIONALE
where CLAIM is a short label (C1, C2, ...) supplied in the request and STATUS is
supported, partially_supported, contradicted or insufficient_evidence. Python
maps labels back to claim IDs; unknown, duplicate, malformed or missing lines
leave that claim NOT assessed (no row is written) and are never treated as
supported. Each saved assessment carries the claim's exact evidence snapshot
and this request's ModelRun, exactly like V2. It is an automated record and is
never written as, or mixed with, human review. V2 is unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.research import AutomatedSemanticAssessment, ExtractedClaim, ModelRun, ResearchJob
from app.schemas.research import AgentRole, SemanticSupportStatus
from app.services.automated_semantic_assessment import eligibility
from app.services.cloud_inference import CloudInferenceError, CloudResponseError
from app.services.model_config import AgentModelAssignment
from app.services.model_runs import ModelRunRecorder, safe_hash

VERSION = "automated-semantic-assessment-batch-v1"
MAX_CLAIMS = 5
# Five lines of "C5 | partially_supported | " (~28 chars) + <= 200-char rationale
# stay well inside the 512-token output cap (~4 characters per token).
MAX_RATIONALE_CHARS = 200
_STATUSES = {status.value for status in SemanticSupportStatus}
_LINE = re.compile(r"\A(?P<label>[Cc]\d{1,2})[ \t]*\|[ \t]*(?P<status>[A-Za-z_]+)[ \t]*\|[ \t]*(?P<rationale>\S.*?)[ \t]*\Z")


class BatchAssessmentLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_label: str
    status: str
    rationale: str


class BatchAssessmentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    abstained: bool = False
    lines: list[BatchAssessmentLine] = Field(default_factory=list, max_length=2 * MAX_CLAIMS)
    dropped: list[str] = Field(default_factory=list)


def parse_gemini_batch_assessment_response(content, schema: type[BaseModel], diagnostics: dict) -> BaseModel:
    if schema is not BatchAssessmentResponse:
        raise CloudResponseError("unsupported_plain_text_schema", diagnostics)
    if not isinstance(content, str):
        raise CloudResponseError("missing_response_content", diagnostics)
    body = content.strip()
    if body == "ABSTAIN":
        diagnostics["plain_text_contract"] = "valid"
        return BatchAssessmentResponse(abstained=True)
    lines, dropped = [], []
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _LINE.fullmatch(line)
        if match is None or len(lines) >= 2 * MAX_CLAIMS:
            dropped.append("malformed_line" if match is None else "too_many_lines")
            continue
        lines.append(BatchAssessmentLine(claim_label=match.group("label").upper(), status=match.group("status").lower(),
                                         rationale=match.group("rationale")))
    diagnostics["plain_text_contract"] = "valid" if lines and not dropped else ("partial" if lines else "invalid")
    return BatchAssessmentResponse(lines=lines, dropped=dropped)


def prompt_for(items: list[tuple[str, ExtractedClaim]]) -> str:
    payload = [{"claim": label, "statement": claim.claim_text,
                "evidence": [{"quotation": link.quotation_text, "page": link.evidence_chunk.page_number} for link in claim.evidence_links]}
               for label, claim in items]
    return ("Assess each claim only against its own supplied exact quotations. Do not infer beyond them. "
            "Use supported only when the quotations directly support the whole claim; partially_supported when they "
            "support only part; contradicted when they directly conflict; insufficient_evidence when support is not established. "
            "Return one line per claim and nothing else, exactly: CLAIM | STATUS | RATIONALE. "
            "CLAIM is the supplied label (C1, C2, ...). STATUS is supported, partially_supported, contradicted or insufficient_evidence. "
            f"RATIONALE is one sentence of at most {MAX_RATIONALE_CHARS} characters. "
            "If you cannot assess a claim, omit its line. If you can assess none, return exactly ABSTAIN. "
            "This is an automated assessment, not human review or scientific proof.\n"
            + json.dumps(payload, ensure_ascii=True, separators=(",", ":")))


@dataclass(frozen=True)
class BatchResult:
    model_run_id: str | None
    outcome: str                      # assessed | reused | failed | nothing_to_assess
    assessed: tuple[str, ...] = ()    # claim ids with a saved assessment from this request
    supported: int = 0
    not_assessed: tuple[str, ...] = ()
    reused: bool = False


def assess_batch(session: Session, *, job_id: str, claim_ids: list[str], assignment: AgentModelAssignment, runner) -> BatchResult:
    """Assess up to MAX_CLAIMS claims of ONE paper in one request; requires a fresh SQLite session."""
    if session.bind is None or session.bind.dialect.name != "sqlite" or session.in_transaction():
        raise ValueError("Batched assessment requires a fresh SQLite session.")
    job = session.get(ResearchJob, job_id)
    if job is None or not 1 <= len(claim_ids) <= MAX_CLAIMS or len(set(claim_ids)) != len(claim_ids):
        raise ValueError("A batch needs one to five distinct claims of a known job.")
    claims = [session.get(ExtractedClaim, claim_id) for claim_id in claim_ids]
    if any(claim is None or claim.model_run_id is None for claim in claims) or len({claim.paper_id for claim in claims}) != 1:
        raise ValueError("A batch must contain existing claims of one paper.")
    for claim in claims:
        claim_run = session.get(ModelRun, claim.model_run_id)
        if claim_run is None or claim_run.research_job_id != job.id:
            raise ValueError("Claim is not associated with this research job.")
    snapshots, not_assessed = {}, []
    for claim in claims:
        try:
            snapshots[claim.id] = eligibility(claim)
        except Exception:
            not_assessed.append(claim.id)  # source no longer verifiable: never sent, never assessed
    # A claim already sent in any earlier batched request for this job is never sent again automatically,
    # whatever that request's outcome (no automatic retry of terminal attempts).
    previously_requested = set()
    for prior_run in session.scalars(select(ModelRun).where(ModelRun.research_job_id == job.id, ModelRun.agent_role == AgentRole.SEMANTIC_REVIEW,
                                                            ModelRun.prompt_template_version == VERSION)):
        previously_requested.update((prior_run.model_config or {}).get("requested_claim_ids", []))
    pending = [claim for claim in claims if claim.id in snapshots and claim.id not in previously_requested
               and session.scalar(select(AutomatedSemanticAssessment.id).where(
                   AutomatedSemanticAssessment.claim_id == claim.id, AutomatedSemanticAssessment.evidence_snapshot == snapshots[claim.id])) is None]
    if not pending:
        session.commit()
        unassessed = [claim.id for claim in claims if claim.id in previously_requested and session.scalar(select(AutomatedSemanticAssessment.id).where(
            AutomatedSemanticAssessment.claim_id == claim.id)) is None]
        return BatchResult(None, "reused" if snapshots else "nothing_to_assess", not_assessed=tuple(not_assessed + unassessed), reused=bool(snapshots))
    input_reference = json.dumps([VERSION, sorted((claim.id, snapshots[claim.id]) for claim in pending)], separators=(",", ":"))
    prior = session.scalar(select(ModelRun).where(
        ModelRun.research_job_id == job.id, ModelRun.agent_role == AgentRole.SEMANTIC_REVIEW,
        ModelRun.prompt_template_version == VERSION, ModelRun.input_reference_hash == safe_hash(input_reference)).limit(1))
    if prior is not None:  # a terminal earlier attempt is never retried automatically
        session.commit()
        return BatchResult(prior.id, "failed", not_assessed=tuple(claim.id for claim in pending), reused=True)
    labels = [(f"C{index + 1}", claim) for index, claim in enumerate(pending)]
    prompt = prompt_for(labels)
    assignment = AgentModelAssignment.model_validate({**assignment.model_dump(), "prompt_template_version": VERSION})
    recorder = ModelRunRecorder()
    run = recorder.start(session, research_job=job, role=AgentRole.SEMANTIC_REVIEW, assignment=assignment, input_reference=input_reference)
    run.model_config = {**run.model_config, "assessment_contract": "batch-v1", "claims_requested": len(pending),
                        "requested_claim_ids": [claim.id for claim in pending]}
    run_id = run.id
    label_to_claim = {label: claim.id for label, claim in labels}
    session.commit()  # never hold a SQLite write transaction across provider execution
    try:
        response, metrics = runner.generate(AgentRole.SEMANTIC_REVIEW, prompt, BatchAssessmentResponse)
        response = BatchAssessmentResponse.model_validate(response)
    except Exception as error:
        run = session.get(ModelRun, run_id)
        recorder.fail(run, error if isinstance(error, CloudInferenceError) else RuntimeError("Batched assessment response validation failed."))
        session.commit()
        return BatchResult(run_id, "failed", not_assessed=tuple(not_assessed + list(label_to_claim.values())))
    dropped, accepted = list(response.dropped), {}
    for line in response.lines:
        claim_id = label_to_claim.get(line.claim_label)
        if claim_id is None:
            dropped.append("unknown_claim"); continue
        if claim_id in accepted:
            dropped.append("duplicate_claim"); continue
        if line.status not in _STATUSES:
            dropped.append("invalid_status"); continue
        if len(line.rationale) > MAX_RATIONALE_CHARS:
            dropped.append("rationale_too_long"); continue
        claim = session.get(ExtractedClaim, claim_id)
        try:
            current = eligibility(claim)
        except Exception:
            current = None
        if current != snapshots[claim_id]:
            dropped.append("source_changed"); continue
        accepted[claim_id] = line
    run = session.get(ModelRun, run_id)
    now = datetime.now(timezone.utc)
    for claim_id, line in accepted.items():
        session.add(AutomatedSemanticAssessment(claim_id=claim_id, model_run_id=run_id, evidence_snapshot=snapshots[claim_id],
                                                assessment_status=SemanticSupportStatus(line.status), rationale=line.rationale,
                                                uncertainty=None, assessment_version=VERSION, assessed_at=now))
    missing = [claim_id for claim_id in label_to_claim.values() if claim_id not in accepted]
    if accepted or response.abstained:
        recorder.succeed(run, output=response.model_dump_json(), metrics=metrics)
    else:
        recorder.fail(run, CloudResponseError("invalid_plain_text_contract", {"dropped_lines": len(dropped)}))
    run.model_config = {**run.model_config, "assessed": len(accepted), "not_assessed": missing + not_assessed,
                        "dropped_lines": len(dropped), "drop_reasons": dropped[:10]}
    session.commit()
    supported = sum(line.status == SemanticSupportStatus.SUPPORTED.value for line in accepted.values())
    return BatchResult(run_id, "assessed" if accepted else ("abstained" if response.abstained else "failed"),
                       tuple(accepted), supported, tuple(missing + not_assessed))
