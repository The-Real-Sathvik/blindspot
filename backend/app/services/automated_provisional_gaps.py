"""Offline eligibility and persistence guards for automated provisional gaps."""
from __future__ import annotations
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.models.research import (AutomatedProvisionalGap, AutomatedProvisionalGapReference, AutomatedSemanticAssessment,
    ClaimEvidence, EvidenceChunk, ExtractedClaim, ModelRun, Paper, ResearchJob, ResearchJobPaper, SourceDocument)
from app.schemas.research import CitationCheckStatus, SemanticSupportStatus
from app.services.automated_semantic_assessment import eligibility
from app.services.model_config import AgentModelAssignment
from app.services.model_runs import ModelRunRecorder
from app.schemas.research import AgentRole
from app.services.cloud_inference import CloudConfigurationError, CloudInferenceError, CloudResponseError, cloud_request_size
from app.services.model_runs import safe_hash
from app.services.gap_rules import NOT_ANCHORED, anchors, structured_comparability, qualifies, type_is_reliable
from app.services.claim_extraction_v3 import generate_evidence_spans
from app.schemas.research import ModelRunStatus
from datetime import datetime, timezone
from app.services.finding_quality import classify_topic_relevance, evaluate as evaluate_finding_quality

VERSION = "automated-provisional-gap-v2"
_REFERENCE_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_GAP_RESPONSE = re.compile(
    rf"\AGAP: (?P<statement>[^\r\n]{{1,280}})\r?\n"
    rf"SUPPORTING: (?P<supporting>{_REFERENCE_ID},{_REFERENCE_ID})\r?\n"
    rf"COUNTEREVIDENCE: (?P<counterevidence>NONE|{_REFERENCE_ID}(?:,{_REFERENCE_ID})?)\r?\n"
    rf"RATIONALE: (?P<rationale>[^\r\n]{{1,400}})\r?\n"
    rf"UNCERTAINTY: (?P<uncertainty>[^\r\n]{{1,280}})\Z"
)


class ProvisionalGapResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    abstained: bool = False
    statement: str = Field(default="", max_length=280)
    rationale: str = Field(default="", max_length=400)
    uncertainty: str = Field(default="", max_length=280)
    supporting_evidence_ids: list[str] = Field(default_factory=list, max_length=2)
    counterevidence_ids: list[str] = Field(default_factory=list, max_length=2)

    @model_validator(mode="after")
    def validate_response(self):
        if self.abstained:
            if self.statement or self.rationale or self.uncertainty or self.supporting_evidence_ids or self.counterevidence_ids:
                raise ValueError("An abstention cannot include a gap or references.")
        elif not self.statement.strip() or not self.rationale.strip() or not self.uncertainty.strip() or len(self.supporting_evidence_ids) != 2:
            raise ValueError("A gap response requires concise text and exactly two supporting evidence IDs.")
        if len(set(self.supporting_evidence_ids)) != len(self.supporting_evidence_ids) or len(set(self.counterevidence_ids)) != len(self.counterevidence_ids):
            raise ValueError("Gap evidence references must be unique.")
        return self


def parse_gemini_gap_response(content, schema: type[BaseModel], diagnostics: dict) -> BaseModel:
    if schema is not ProvisionalGapResponse:
        raise CloudResponseError("unsupported_plain_text_schema", diagnostics)
    if not isinstance(content, str):
        raise CloudResponseError("missing_response_content", diagnostics)
    if content == "ABSTAIN":
        diagnostics["plain_text_contract"] = "valid"
        return ProvisionalGapResponse(abstained=True)
    match = _GAP_RESPONSE.fullmatch(content)
    if match is None:
        diagnostics["plain_text_contract"] = "invalid"
        raise CloudResponseError("invalid_plain_text_contract", diagnostics)
    counterevidence = match.group("counterevidence")
    try:
        response = ProvisionalGapResponse(
            statement=match.group("statement"),
            rationale=match.group("rationale"),
            uncertainty=match.group("uncertainty"),
            supporting_evidence_ids=match.group("supporting").split(","),
            counterevidence_ids=[] if counterevidence == "NONE" else counterevidence.split(","),
        )
        
    except ValueError:
        diagnostics["plain_text_contract"] = "invalid"
        raise CloudResponseError("invalid_plain_text_contract", diagnostics) from None
    diagnostics["plain_text_contract"] = "valid"
    return response


@dataclass(frozen=True)
class AutomatedPacket:
    supporting: tuple[dict, ...]
    counterevidence: tuple[dict, ...]
    @property
    def eligible(self): return len({item['paper_id'] for item in self.supporting}) >= 2


def prepare_packet(session: Session, job_id: str, *, allowed_chunk_ids: frozenset[str]) -> AutomatedPacket:
    job = session.get(ResearchJob, job_id)
    if job is None:
        return AutomatedPacket((), ())
    rows = session.execute(select(ExtractedClaim, ClaimEvidence, EvidenceChunk, SourceDocument, Paper, AutomatedSemanticAssessment, ModelRun)
        .join(ModelRun, ExtractedClaim.model_run_id == ModelRun.id).join(ClaimEvidence, ClaimEvidence.claim_id == ExtractedClaim.id)
        .join(EvidenceChunk, ClaimEvidence.evidence_chunk_id == EvidenceChunk.id).join(SourceDocument, EvidenceChunk.source_document_id == SourceDocument.id)
        .join(Paper, ExtractedClaim.paper_id == Paper.id).join(ResearchJobPaper, ResearchJobPaper.paper_id == Paper.id)
        .join(AutomatedSemanticAssessment, AutomatedSemanticAssessment.claim_id == ExtractedClaim.id)
        .where(ResearchJobPaper.research_job_id == job_id, ModelRun.research_job_id == job_id).order_by(AutomatedSemanticAssessment.assessed_at.desc())).all()
    support, counter, seen = [], [], set()
    for claim, evidence, chunk, document, paper, assessment, claim_run in rows:
        if claim.id in seen or chunk.id not in allowed_chunk_ids or document.paper_id != paper.id or claim.paper_id != paper.id:
            continue
        assessment_run = session.get(ModelRun, assessment.model_run_id) if assessment.model_run_id else None
        if assessment_run is None or assessment_run.research_job_id != job_id:
            continue
        if evidence.quotation_status != CitationCheckStatus.VALID or evidence.source_location_status != CitationCheckStatus.VALID:
            continue
        page_chunks = session.scalars(select(EvidenceChunk).where(
            EvidenceChunk.source_document_id == document.id,
            EvidenceChunk.page_number == chunk.page_number,
        ).order_by(EvidenceChunk.chunk_index)).all()
        quality = evaluate_finding_quality(claim, evidence, chunk, page_chunks)
        # A source-valid finding may remain visible in findings, while an
        # ambiguous, vague, or layout-contaminated one cannot decide Agent 2.
        if not quality.gap_eligible:
            continue
        relevance = classify_topic_relevance(job.topic, paper.title, paper.abstract, claim.claim_text, evidence.quotation_text)
        # Partially relevant material remains visible in the saved findings,
        # but cannot independently establish comparability, an anchor, or a
        # cross-paper gap.  Uncertain and off-topic material fail closed.
        if relevance.status != "directly_relevant":
            continue
        try: current = eligibility(claim)
        except Exception: continue
        if current != assessment.evidence_snapshot: continue
        item={"paper_id":paper.id,"paper_title":paper.title,"year":paper.publication_year,
              "claim_id":claim.id,"assessment_id":assessment.id,"evidence_id":evidence.id,
              "chunk_id":chunk.id,"page":chunk.page_number,"claim":claim.claim_text,"quotation":evidence.quotation_text,
              "status":assessment.assessment_status.value,"rationale":assessment.rationale,"uncertainty":assessment.uncertainty,
              "claim_type":claim.claim_type.value,"typed":type_is_reliable(claim_run),
              "qualifies":qualifies(claim, claim_run),"anchors":anchors(claim, claim_run),
              "provenance_valid":quality.provenance_valid,"quality_codes":quality.codes,
              "topic_relevance":relevance.status,"topic_concepts":relevance.matched_concepts,
              "context_page":quality.context_page,"context_excerpt":quality.context_excerpt}
        seen.add(claim.id)
        # Untyped (V3) or background-type supported claims never qualify a paper for gap analysis.
        if assessment.assessment_status is SemanticSupportStatus.SUPPORTED and item["qualifies"]: support.append(item)
        elif assessment.assessment_status in {SemanticSupportStatus.PARTIALLY_SUPPORTED, SemanticSupportStatus.CONTRADICTED}: counter.append(item)
    return AutomatedPacket(tuple(support), tuple(counter))


def persist(session: Session, *, job_id: str, model_run_id: str, allowed_chunk_ids: frozenset[str], statement: str, rationale: str, uncertainty: str, references: list[dict]) -> AutomatedProvisionalGap:
    if (not statement.strip() or len(statement) > 280 or not rationale.strip() or len(rationale) > 400
            or not uncertainty.strip() or len(uncertainty) > 280
            or len({r['paper_id'] for r in references if r.get('role') == 'supporting'}) < 2):
        raise ValueError('A provisional gap requires supporting assessments from two papers.')
    # Revalidate the exact allowlist supplied by the autonomous runner. It must
    # be a subset of this job's finalized, source-verified analysis papers.
    selected_ids=frozenset(session.scalars(select(EvidenceChunk.id).join(SourceDocument)
        .join(ResearchJobPaper, ResearchJobPaper.paper_id == SourceDocument.paper_id)
        .where(ResearchJobPaper.research_job_id == job_id, ResearchJobPaper.analysis_selected.is_(True))).all())
    if not allowed_chunk_ids.issubset(selected_ids):
        raise ValueError('Gap evidence is outside the finalized analysis paper allowlist.')
    packet=prepare_packet(session,job_id,allowed_chunk_ids=allowed_chunk_ids)
    valid={(x['paper_id'],x['claim_id'],x['assessment_id'],x['evidence_id']):x for x in packet.supporting+packet.counterevidence}
    supporting={(x['paper_id'],x['claim_id'],x['assessment_id'],x['evidence_id']) for x in packet.supporting}
    counterevidence={(x['paper_id'],x['claim_id'],x['assessment_id'],x['evidence_id']) for x in packet.counterevidence}
    if any((r['paper_id'],r['claim_id'],r['assessment_id'],r['evidence_id']) not in valid for r in references):
        raise ValueError('Gap references are not current automated evidence.')
    if any(r.get('role') == 'supporting' and (r['paper_id'],r['claim_id'],r['assessment_id'],r['evidence_id']) not in supporting for r in references):
        raise ValueError('Only supported automated assessments may support a provisional gap.')
    if any(r.get('role') == 'counterevidence' and (r['paper_id'],r['claim_id'],r['assessment_id'],r['evidence_id']) not in counterevidence for r in references):
        raise ValueError('Counterevidence references must come from partial or contradicted assessments.')
    if any(r.get('role') not in {'supporting', 'counterevidence'} for r in references):
        raise ValueError('Gap references must have a supported evidence role.')
    identity=sha256(json.dumps([job_id,statement.strip(),sorted((r['assessment_id'],r['role']) for r in references)],separators=(',',':')).encode()).hexdigest()
    row=AutomatedProvisionalGap(research_job_id=job_id,model_run_id=model_run_id,identity_hash=identity,statement=statement.strip(),rationale=rationale.strip(),uncertainty=uncertainty.strip())
    session.add(row); session.flush()
    for ref in references:
        item=valid[(ref['paper_id'],ref['claim_id'],ref['assessment_id'],ref['evidence_id'])]
        session.add(AutomatedProvisionalGapReference(gap=row,paper_id=item['paper_id'],claim_id=item['claim_id'],automated_assessment_id=item['assessment_id'],claim_evidence_id=item['evidence_id'],role=ref['role']))
    return row


def prompt_for(packet: AutomatedPacket) -> str:
    """Request one concise gap using exact database evidence IDs only."""
    data = {
        "supporting": [{"paper_id": item["paper_id"], "paper_title": item["paper_title"], "year": item["year"],
                        "evidence_id": item["evidence_id"], "type": item["claim_type"] if item.get("typed") else "untyped",
                        "claim": item["claim"], "quotation": item["quotation"]} for item in packet.supporting],
        "counterevidence": [{"paper_id": item["paper_id"], "paper_title": item["paper_title"], "year": item["year"],
                             "evidence_id": item["evidence_id"], "type": item["claim_type"] if item.get("typed") else "untyped",
                             "claim": item["claim"], "quotation": item["quotation"]} for item in packet.counterevidence],
    }
    return ("Compare only the supplied source-grounded findings. Return at most one possible research gap; "
            "never claim global novelty. Do not invent citations, paper names, quotations or pages. "
            "Use exactly two SUPPORTING evidence_id values from distinct papers and only supplied IDs; "
            "at least one of them must be a finding of type limitation or future_direction. "
            "Use up to two COUNTEREVIDENCE IDs, or NONE. If no defensible gap exists, return exactly ABSTAIN. "
            "Otherwise return exactly five lines:\n"
            "GAP: <one concise possible research gap, at most 280 characters>\n"
            "SUPPORTING: <evidence_id>,<evidence_id>\n"
            "COUNTEREVIDENCE: <NONE or one or two evidence IDs>\n"
            "RATIONALE: <one concise sentence>\n"
            "UNCERTAINTY: <one concise sentence>\n"
            + json.dumps(data, ensure_ascii=True, separators=(",", ":")))


def _resolve_references(response: ProvisionalGapResponse, packet: AutomatedPacket) -> list[dict]:
    eligible_support = {item["evidence_id"]: item for item in packet.supporting}
    eligible_counter = {item["evidence_id"]: item for item in packet.counterevidence}
    supporting = [eligible_support.get(evidence_id) for evidence_id in response.supporting_evidence_ids]
    if any(item is None for item in supporting) or len({item["paper_id"] for item in supporting if item}) < 2:
        raise ValueError("Gap support must cite eligible evidence from two distinct papers.")
    counterevidence = [eligible_counter.get(evidence_id) for evidence_id in response.counterevidence_ids]
    if any(item is None for item in counterevidence):
        raise ValueError("Gap counterevidence must cite eligible counterevidence.")
    return [
        {"paper_id": item["paper_id"], "claim_id": item["claim_id"],
         "assessment_id": item["assessment_id"], "evidence_id": item["evidence_id"], "role": role}
        for role, items in (("supporting", supporting), ("counterevidence", counterevidence))
        for item in items
    ]


def fit_packet(packet: AutomatedPacket, assignment: AgentModelAssignment) -> AutomatedPacket:
    """Keep the Agent 2 request within the provider admission ceiling.

    A packet that already fits is returned unchanged (every V3-sized packet).
    Otherwise items are taken round-robin across papers, supporting first, so
    each paper keeps evidence for as long as possible. Only the items actually
    supplied can be cited, and persistence still revalidates every reference.
    """
    try:
        sized = AgentModelAssignment.model_validate({**assignment.model_dump(), "prompt_template_version": VERSION})
        size = lambda candidate: cloud_request_size(sized, prompt_for(candidate), ProvisionalGapResponse)
        ceiling = min(sized.input_tokens, sized.context_tokens - sized.output_tokens)
        if size(packet) <= ceiling:
            return packet
    except CloudConfigurationError:
        return packet  # non-cloud assignment: no provider admission ceiling applies

    def round_robin(items):
        by_paper = {}
        for item in items:
            by_paper.setdefault(item["paper_id"], []).append(item)
        # Anchor findings (supported limitation / future direction) first, within each paper and across
        # papers, so trimming never drops every anchor while one exists (stable order otherwise).
        queues = [sorted(queue, key=lambda item: not item.get("anchors")) for queue in by_paper.values()]
        queues.sort(key=lambda queue: not any(item.get("anchors") for item in queue))
        ordered = []
        while any(queues):
            for queue in queues:
                if queue:
                    ordered.append(queue.pop(0))
        return ordered

    supporting, counter = [], []
    for item in round_robin(packet.supporting):
        if size(AutomatedPacket(tuple(supporting + [item]), ())) <= ceiling:
            supporting.append(item)
    for item in round_robin(packet.counterevidence):
        if size(AutomatedPacket(tuple(supporting), tuple(counter + [item]))) <= ceiling:
            counter.append(item)
    return AutomatedPacket(tuple(supporting), tuple(counter))


GATE_VERSION = "automated-provisional-gap-gate-v1"
PACKET_CAPACITY_VERSION = "automated-provisional-gap-packet-v1"


def _comparability_verdict(session: Session, job_id: str, packet: AutomatedPacket) -> dict:
    """Structured deterministic comparability of the papers Agent 2 would receive."""
    job = session.get(ResearchJob, job_id)
    profiles = {}
    for item in packet.supporting + packet.counterevidence:
        if item["paper_id"] not in profiles:
            paper = session.get(Paper, item["paper_id"])
            profiles[item["paper_id"]] = {"title": paper.title or "", "abstract": paper.abstract or "", "findings": [], "comparison_context": []}
        profiles[item["paper_id"]]["findings"].append(item)
    # Agent 1 is intentionally sparse and its accepted claims are not a
    # substitute for every comparison facet.  Recover only explicit,
    # page-linked benchmark/evaluation context from the already verified
    # corpus.  These entries gate comparability; they never become model
    # evidence IDs or persisted gap references.
    patterns = (
        ("task", "secure_code_generation", re.compile(r"\bsecure (?:code )?generation\b", re.I)),
        ("task", "secure_code_benchmark_evaluation", re.compile(r"\b(?:benchmark|evaluat\w*)\b(?=[^.]{0,180}\bsecure (?:code )?generation\b)|\bsecure (?:code )?generation\b(?=[^.]{0,180}\b(?:benchmark|evaluat\w*)\b)", re.I)),
        ("metric", "security_evaluation", re.compile(r"\bsecurity\b(?=[^.]{0,180}\b(?:benchmark|evaluat\w*|scanner|test(?:ing)?|inspect\w*)\b)|\b(?:benchmark|evaluat\w*|scanner|test(?:ing)?|inspect\w*)\b(?=[^.]{0,180}\bsecurity\b)", re.I)),
        ("metric", "functionality_evaluation", re.compile(r"\bfunctionality\b(?=[^.]{0,180}\b(?:benchmark|evaluat\w*|test(?:ing)?|validat\w*)\b)|\b(?:benchmark|evaluat\w*|test(?:ing)?|validat\w*)\b(?=[^.]{0,180}\bfunctionality\b)", re.I)),
    )
    for paper_id, profile in profiles.items():
        chunks = session.scalars(select(EvidenceChunk).join(SourceDocument).where(SourceDocument.paper_id == paper_id).order_by(EvidenceChunk.page_number, EvidenceChunk.chunk_index)).all()
        found = set()
        for chunk in chunks:
            for span in generate_evidence_spans(chunk):
                for facet, term, pattern in patterns:
                    if (facet, term) not in found and pattern.search(span.text):
                        profile["comparison_context"].append({"facet": facet, "term": term,
                            "chunk_id": chunk.id, "source_document_id": chunk.source_document_id,
                            "page": span.page_number, "start_offset": span.start_offset,
                            "end_offset": span.end_offset, "quotation": span.text})
                        found.add((facet, term))
    return structured_comparability(profiles, job.topic if job else "")


def comparable_groups(session: Session, job_id: str, packet: AutomatedPacket, *, maximum: int) -> tuple[frozenset[str], ...]:
    """Deterministic comparable paper pairs, bounded before any provider call."""
    verdict = _comparability_verdict(session, job_id, packet)
    groups = []
    for pair in verdict.get("pairs", ()):
        papers = tuple(sorted(pair.get("papers") or ()))
        if (pair.get("classification") != "comparable_same_question" or len(papers) != 2
                or not all(any(item["paper_id"] == paper for item in packet.supporting) for paper in papers)):
            continue
        groups.append((-(pair.get("score") or 0), papers))
    return tuple(frozenset(papers) for _score, papers in sorted(set(groups))[:maximum])


def _record_not_comparable(session: Session, job_id: str, verdict: dict) -> None:
    """Record a blocked gap attempt locally. No provider is contacted and no cloud budget is used."""
    reference = json.dumps({"job_id": job_id, "version": GATE_VERSION, "verdict": verdict}, sort_keys=True, separators=(",", ":"))
    if session.scalar(select(ModelRun.id).where(ModelRun.research_job_id == job_id, ModelRun.prompt_template_version == GATE_VERSION,
                                                 ModelRun.input_reference_hash == safe_hash(reference)).limit(1)) is None:
        now = datetime.now(timezone.utc)
        session.add(ModelRun(research_job_id=job_id, agent_role=AgentRole.GAP_DETECTION, model_tag="deterministic-comparability-gate",
                             model_config={"provider": "local", "agent_outcome": "not_comparable", "comparability": verdict},
                             prompt_template_version=GATE_VERSION, input_reference_hash=safe_hash(reference),
                             status=ModelRunStatus.SUCCESS, started_at=now, completed_at=now))
    session.commit()


def _record_packet_capacity(session: Session, job_id: str, source: AutomatedPacket, fitted: AutomatedPacket) -> None:
    """Record that admission would omit a paper; never silently compare a subset."""
    source_papers = sorted({item["paper_id"] for item in source.supporting})
    fitted_papers = sorted({item["paper_id"] for item in fitted.supporting})
    reference = json.dumps({"job_id": job_id, "version": PACKET_CAPACITY_VERSION,
                            "source_papers": source_papers, "fitted_papers": fitted_papers},
                           sort_keys=True, separators=(",", ":"))
    if session.scalar(select(ModelRun.id).where(ModelRun.research_job_id == job_id,
            ModelRun.prompt_template_version == PACKET_CAPACITY_VERSION,
            ModelRun.input_reference_hash == safe_hash(reference)).limit(1)) is None:
        now = datetime.now(timezone.utc)
        session.add(ModelRun(research_job_id=job_id, agent_role=AgentRole.GAP_DETECTION,
            model_tag="deterministic-packet-capacity-gate",
            model_config={"provider": "local", "agent_outcome": "packet_capacity_exceeded",
                          "source_papers": source_papers, "fitted_papers": fitted_papers},
            prompt_template_version=PACKET_CAPACITY_VERSION, input_reference_hash=safe_hash(reference),
            status=ModelRunStatus.SUCCESS, started_at=now, completed_at=now))
    session.commit()


def run(session: Session, *, job_id: str, allowed_chunk_ids: frozenset[str], assignment: AgentModelAssignment,
        runner, paper_ids: frozenset[str] | None = None):
    """Run the automated-only Agent 2 path. It never reads human reviews."""
    source_packet = prepare_packet(session, job_id, allowed_chunk_ids=allowed_chunk_ids)
    if paper_ids is not None:
        source_packet = AutomatedPacket(
            tuple(item for item in source_packet.supporting if item["paper_id"] in paper_ids),
            tuple(item for item in source_packet.counterevidence if item["paper_id"] in paper_ids),
        )
    packet = fit_packet(source_packet, assignment)
    if {item["paper_id"] for item in source_packet.supporting} != {item["paper_id"] for item in packet.supporting}:
        _record_packet_capacity(session, job_id, source_packet, packet)
        return None, "packet_capacity_exceeded"
    if not packet.eligible or not any(item["anchors"] for item in packet.supporting):
        # Fewer than two qualifying papers, or nothing that could anchor a gap: no request is made.
        return None, "insufficient_evidence"
    verdict = _comparability_verdict(session, job_id, packet)
    if not verdict["passed"]:
        _record_not_comparable(session, job_id, verdict)
        return None, "not_comparable"
    keep = set(verdict["comparable_papers"])
    packet = AutomatedPacket(tuple(i for i in packet.supporting if i["paper_id"] in keep),
                             tuple(i for i in packet.counterevidence if i["paper_id"] in keep))
    if not packet.eligible or not any(item["anchors"] for item in packet.supporting):
        return None, "insufficient_evidence"
    checkpoint = json.dumps({
        "job_id": job_id,
        "version": VERSION,
        "supporting": sorted((item["paper_id"], item["claim_id"], item["assessment_id"], item["evidence_id"]) for item in packet.supporting),
        "counterevidence": sorted((item["paper_id"], item["claim_id"], item["assessment_id"], item["evidence_id"]) for item in packet.counterevidence),
    }, separators=(",", ":"))
    checkpoint_hash = safe_hash(checkpoint)
    previous_run = session.scalar(select(ModelRun).where(
        ModelRun.research_job_id == job_id,
        ModelRun.agent_role == AgentRole.GAP_DETECTION,
        ModelRun.prompt_template_version == VERSION,
        ModelRun.input_reference_hash == checkpoint_hash,
    ).order_by(ModelRun.created_at.desc()).limit(1))
    if previous_run is not None:
        if previous_run.status.value == "failed":
            return None, "already_attempted"
        if previous_run.model_config.get("agent_outcome") == "abstained":
            return None, "abstained"
        saved = session.scalar(select(AutomatedProvisionalGap).where(AutomatedProvisionalGap.model_run_id == previous_run.id))
        return (saved, "reused") if saved is not None else (None, "already_attempted")
    # Finish all packet reads before any provider request. Persistence revalidates
    # the packet below, so a concurrent source change cannot become a gap.
    session.commit()
    job = session.get(ResearchJob, job_id)
    if job is None:
        raise ValueError("Unknown research job.")
    assignment = AgentModelAssignment.model_validate({**assignment.model_dump(), "prompt_template_version": VERSION})
    recorder = ModelRunRecorder()
    record = recorder.start(session, research_job=job, role=AgentRole.GAP_DETECTION, assignment=assignment,
                            input_reference=checkpoint)
    record.model_config = {**record.model_config, "comparability": verdict}
    session.commit()
    metrics = None
    try:
        response, metrics = runner.generate(AgentRole.GAP_DETECTION, prompt_for(packet), ProvisionalGapResponse)
        response = ProvisionalGapResponse.model_validate(response)
        if response.abstained:
            recorder.succeed(record, output="ABSTAIN", metrics=metrics)
            record.model_config = {**record.model_config, "agent_outcome": "abstained"}
            session.commit()
            return None, "abstained"
        references = _resolve_references(response, packet)
        anchor_ids = {item["evidence_id"] for item in packet.supporting if item["anchors"]}
        if not any(ref["role"] == "supporting" and ref["evidence_id"] in anchor_ids for ref in references):
            recorder.succeed(record, output=response.model_dump_json(), metrics=metrics)
            record.model_config = {**record.model_config, "agent_outcome": "abstained", "abstain_reason": NOT_ANCHORED}
            session.commit()
            return None, "not_anchored"
        if _duplicates_saved_gap(session, job_id, response.statement, references):
            recorder.succeed(record, output=response.model_dump_json(), metrics=metrics)
            record.model_config = {**record.model_config, "agent_outcome": "abstained", "abstain_reason": "duplicate_provisional_gap"}
            session.commit()
            return None, "duplicate"
        gap = persist(session, job_id=job_id, model_run_id=record.id, allowed_chunk_ids=allowed_chunk_ids, statement=response.statement,
                      rationale=response.rationale, uncertainty=response.uncertainty, references=references)
    except Exception as error:
        record = session.get(ModelRun, record.id)
        if isinstance(error, CloudInferenceError):
            recorder.fail(record, error)
        else:
            diagnostics = metrics.diagnostics if metrics is not None else None
            recorder.fail(record, CloudResponseError("invalid_gap_response", diagnostics))
        session.commit()
        return None, "failed"
    recorder.succeed(record, output=response.model_dump_json(), metrics=metrics)
    record.model_config = {**record.model_config, "agent_outcome": "generated"}
    session.commit()
    return gap, "generated"


def run_many(session: Session, *, job_id: str, allowed_chunk_ids: frozenset[str], assignment: AgentModelAssignment,
             runner, max_attempts: int) -> tuple[tuple[AutomatedProvisionalGap, ...], tuple[str, ...]]:
    """Generate at most one independently grounded candidate per comparable pair.

    Each group is processed sequentially. A reused or local-capacity outcome
    spends no attempt; a provider-facing terminal outcome does.
    """
    if max_attempts <= 0:
        return (), ()
    packet = prepare_packet(session, job_id, allowed_chunk_ids=allowed_chunk_ids)
    groups = comparable_groups(session, job_id, packet, maximum=max_attempts)
    if not groups:
        # ``comparable_groups`` deliberately filters out every non-comparable
        # pair before a provider request.  Persist that terminal local gate so
        # a completed job with otherwise eligible findings never looks as if
        # Agent 2 simply was not run.  This consumes neither a cloud request
        # nor a retry slot.
        if packet.eligible and any(item["anchors"] for item in packet.supporting):
            verdict = _comparability_verdict(session, job_id, packet)
            if not verdict["passed"]:
                _record_not_comparable(session, job_id, verdict)
                return (), ("not_comparable",)
        return (), ("insufficient_evidence",)
    saved, outcomes, attempts = [], [], 0
    for group in groups:
        if attempts >= max_attempts:
            break
        gap, outcome = run(session, job_id=job_id, allowed_chunk_ids=allowed_chunk_ids,
                           assignment=assignment, runner=runner, paper_ids=group)
        outcomes.append(outcome)
        if outcome not in {"reused", "already_attempted", "packet_capacity_exceeded", "insufficient_evidence", "not_comparable"}:
            attempts += 1
        if gap is not None:
            saved.append(gap)
    return tuple(saved), tuple(outcomes)


def _duplicates_saved_gap(session: Session, job_id: str, statement: str, references: list[dict]) -> bool:
    """Reject paraphrases over the same two-paper evidence context, conservatively."""
    words = set(re.findall(r"[a-z0-9]{4,}", statement.casefold()))
    supporting_papers = {row["paper_id"] for row in references if row.get("role") == "supporting"}
    for gap in session.scalars(select(AutomatedProvisionalGap).where(AutomatedProvisionalGap.research_job_id == job_id)):
        prior_words = set(re.findall(r"[a-z0-9]{4,}", gap.statement.casefold()))
        union = words | prior_words
        prior_papers = {row.paper_id for row in gap.references if row.role == "supporting"}
        if union and supporting_papers == prior_papers and len(words & prior_words) / len(union) >= 0.75:
            return True
    return False
