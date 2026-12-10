"""Typed eligibility, gap anchoring and the comparability gate (deterministic, offline)."""
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.models.research import (AutomatedProvisionalGap, AutomatedSemanticAssessment, ClaimEvidence, EvidenceChunk, ExtractedClaim, ModelRun,
    Paper, ResearchJob, ResearchJobPaper, SourceDocument)
from app.schemas.research import AgentRole, CitationCheckStatus, ClaimType, ExtractionOutcomeStatus, JobStatus, ModelRunStatus, SemanticSupportStatus
from app.services import claim_extraction_v4 as v4
from app.services.automated_provisional_gaps import (GATE_VERSION, PACKET_CAPACITY_VERSION, AutomatedPacket,
    ProvisionalGapResponse, run as run_gap, run_many)
from app.services.gap_rules import COMPARABILITY_THRESHOLD, NOT_ANCHORED, comparability, structured_comparability
from app.services.job_state import project
from app.services.model_config import AgentModelAssignment
from app.services.ollama_client import InferenceMetrics

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "comparability_pairs.json").read_text(encoding="utf-8"))
GAP = AgentModelAssignment(provider="gemini", model_tag="gemini-3.5-flash-lite", output_tokens=512,
                           gemini_response_mode="plain_text", prompt_template_version="automated-provisional-gap-v2")
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
L, R, F = ClaimType.LIMITATION, ClaimType.RESULT, ClaimType.FUTURE_DIRECTION


def texts(name):
    return {f"p{i}": " ".join([p["title"], p["abstract"]] + p["claims"]) for i, p in enumerate(FIXTURE[name]["papers"])}


def test_comparability_blocks_unrelated_pair_and_passes_rag_papers():
    drl = comparability(texts("drl"), FIXTURE["drl"]["topic"])
    assert not drl["passed"] and [pair["score"] for pair in drl["pairs"]] == [0]
    rag = comparability(texts("rag"), FIXTURE["rag"]["topic"])
    scores = [pair["score"] for pair in rag["pairs"]]
    assert rag["passed"] and all(score >= COMPARABILITY_THRESHOLD for score in scores) and sorted(scores) == [3, 3, 4]
    assert rag["comparable_papers"] == ["p0", "p1", "p2"]


def test_structured_comparability_requires_task_and_evaluation_evidence():
    same_task = structured_comparability({
        "a": {"title": "Citation attribution consistency benchmark", "abstract": "We study citation attribution consistency in language models.",
              "findings": [{"claim_type": "result", "claim": "PolitiFact accuracy was 91%.", "quotation": "PolitiFact accuracy was 91%."}]},
        "b": {"title": "Citation attribution consistency benchmark", "abstract": "We study citation attribution consistency with a graph method.",
              "findings": [{"claim_type": "result", "claim": "GossipCop F1 was 88%.", "quotation": "GossipCop F1 was 88%."}]},
    }, "model evaluation")
    assert same_task["passed"] and same_task["pairs"][0]["classification"] == "comparable_same_question"

    same_method_different_task = structured_comparability({
        "a": {"title": "Clinical diagnosis", "abstract": "A clinical diagnosis task.",
              "findings": [{"claim_type": "methodology", "claim": "We use graph convolution layers.", "quotation": "We use graph convolution layers."}]},
        "b": {"title": "Road planning", "abstract": "An autonomous road planning task.",
              "findings": [{"claim_type": "methodology", "claim": "We use graph convolution layers.", "quotation": "We use graph convolution layers."}]},
    }, "applied graph methods")
    assert not same_method_different_task["passed"] and same_method_different_task["pairs"][0]["classification"] == "related_not_directly_comparable"

    same_dataset = structured_comparability({
        "a": {"title": "Fake news detection study", "abstract": "A fake news detection study.",
              "findings": [{"claim_type": "dataset", "claim": "We evaluate on PolitiFact.", "quotation": "We evaluate on PolitiFact."}]},
        "b": {"title": "Fake news detection comparison", "abstract": "A fake news detection comparison.",
              "findings": [{"claim_type": "dataset", "claim": "We evaluate on PolitiFact.", "quotation": "We evaluate on PolitiFact."}]},
    }, "evaluation")
    assert same_dataset["passed"] and same_dataset["pairs"][0]["classification"] == "comparable_same_question"

    generic_only = structured_comparability({
        "a": {"title": "Retrieval augmented generation", "abstract": "A domain specific system.", "findings": []},
        "b": {"title": "Retrieval augmented generation", "abstract": "A domain specific method.", "findings": []},
    }, "RAG systems")
    assert not generic_only["passed"] and generic_only["pairs"][0]["classification"] == "insufficient_information"

    missing_evaluation = structured_comparability({
        "a": {"title": "Citation attribution consistency benchmark", "abstract": "We study citation attribution consistency in language models.", "findings": []},
        "b": {"title": "Citation attribution consistency benchmark", "abstract": "We study citation attribution consistency in language models.", "findings": []},
    }, "model evaluation")
    assert not missing_evaluation["passed"] and missing_evaluation["pairs"][0]["classification"] == "related_not_directly_comparable"


def test_structured_comparability_accepts_explicit_provenanced_context_not_keyword_overlap():
    profiles = {
        "a": {"title": "Secure code paper", "abstract": "", "findings": [], "comparison_context": [
            {"facet": "task", "term": "secure_code_generation"},
            {"facet": "task", "term": "secure_code_benchmark_evaluation"},
            {"facet": "metric", "term": "security_evaluation"},
        ]},
        "b": {"title": "Another secure code paper", "abstract": "", "findings": [], "comparison_context": [
            {"facet": "task", "term": "secure_code_generation"},
            {"facet": "task", "term": "secure_code_benchmark_evaluation"},
            {"facet": "metric", "term": "security_evaluation"},
        ]},
    }
    verdict = structured_comparability(profiles, "Benchmarking code-generation models for secure Python programming tasks")
    assert verdict["passed"]
    assert verdict["pairs"][0]["classification"] == "comparable_same_question"


def test_comparison_context_is_paper_local_and_one_sided_context_cannot_pass():
    profiles = {
        "a": {"title": "Paper A", "abstract": "", "findings": [], "comparison_context": [
            {"facet": "task", "term": "secure_code_generation"},
            {"facet": "task", "term": "secure_code_benchmark_evaluation"},
            {"facet": "metric", "term": "security_evaluation"},
        ]},
        "b": {"title": "Paper B", "abstract": "", "findings": [], "comparison_context": []},
    }
    verdict = structured_comparability(profiles, "Benchmarking code-generation models for secure Python programming tasks")
    assert not verdict["passed"]
    assert verdict["pairs"][0]["classification"] == "insufficient_information"


class Runner:
    def __init__(self, choose):
        self.choose, self.calls = choose, 0

    def generate(self, role, prompt, schema):
        self.calls += 1
        support = self.choose()
        return ProvisionalGapResponse(statement="A bounded comparison remains open.", rationale="The findings differ.",
                                      uncertainty="Three papers cannot establish novelty.", supporting_evidence_ids=support), InferenceMetrics(0.1, 20, None)


def build(session, monkeypatch, fixture, types, *, typed=True, comparable=False):
    """One job whose papers each have one supported claim of the given type, using fixture titles, abstracts and claims."""
    job = ResearchJob(topic=FIXTURE[fixture]["topic"], status=JobStatus.COMPLETED)
    session.add(job); session.flush()
    records, snapshots = [], {}
    for index, (paper_text, claim_type) in enumerate(zip(FIXTURE[fixture]["papers"], types)):
        title = (f"Citation attribution consistency evaluation {index}" if comparable else paper_text["title"])
        abstract = ("We study citation attribution consistency on a shared benchmark." if comparable else paper_text["abstract"])
        paper = Paper(title=title, abstract=abstract, authors=[], openalex_id=f"W-rules-{job.id}-{index}", open_access_metadata={})
        if comparable:
            body = (
                "A limitation of citation attribution evaluation is scarce benchmark coverage."
                if claim_type is L else
                "Future work will evaluate citation attribution consistency on the shared benchmark."
                if claim_type is F else
                "The citation attribution model achieved accuracy of 91% on the shared benchmark."
            )
        else:
            body = paper_text["claims"][0]
        doc = SourceDocument(paper=paper, document_type="pdf", status="available", content_hash=f"rules-{job.id}-{index}")
        chunk = EvidenceChunk(source_document=doc, page_number=2, chunk_index=0, start_offset=0, end_offset=len(body), text=body)
        claim_run = ModelRun(research_job=job, agent_role=AgentRole.CLAIM_EXTRACTION, model_tag="gemini-3.5-flash-lite", model_config={},
                             prompt_template_version="claim-extraction-v4" if typed else "claim-extraction-v3",
                             status=ModelRunStatus.SUCCESS, outcome_status=ExtractionOutcomeStatus.CLAIMS_EXTRACTED)
        claim = ExtractedClaim(paper=paper, model_run=claim_run, claim_type=claim_type, claim_text=body)
        evidence = ClaimEvidence(claim=claim, evidence_chunk=chunk, quotation_text=body, quote_start_offset=0, quote_end_offset=len(body),
                                 quotation_status=CitationCheckStatus.VALID, source_location_status=CitationCheckStatus.VALID)
        review = ModelRun(research_job=job, agent_role=AgentRole.SEMANTIC_REVIEW, model_tag="gemini-3.5-flash-lite", model_config={},
                          prompt_template_version="automated-semantic-assessment-batch-v1", status=ModelRunStatus.SUCCESS)
        session.add_all([ResearchJobPaper(research_job=job, paper=paper, included=True, analysis_selected=True, relevance_score=1 - index / 10), evidence, review])
        session.flush()
        snapshots[claim.id] = f"snap-{claim.id}"
        session.add(AutomatedSemanticAssessment(claim=claim, model_run_id=review.id, evidence_snapshot=snapshots[claim.id],
                                                assessment_status=SemanticSupportStatus.SUPPORTED, rationale="Stated.", uncertainty=None,
                                                assessment_version="automated-semantic-assessment-batch-v1", assessed_at=NOW))
        records.append((claim, evidence, chunk))
    session.commit()
    monkeypatch.setattr("app.services.automated_provisional_gaps.eligibility", lambda claim: snapshots[claim.id])
    # This fixture exercises gap mechanics; its synthetic claims are already
    # assumed topic-screened. Topic relevance has dedicated regression tests.
    monkeypatch.setattr("app.services.automated_provisional_gaps.classify_topic_relevance",
                        lambda *_: SimpleNamespace(status="directly_relevant", matched_concepts=(), missing_concepts=()))
    return job, records


def gap_run(session, job, records, runner):
    return run_gap(session, job_id=job.id, allowed_chunk_ids=frozenset(r[2].id for r in records), assignment=GAP, runner=runner)


def gap_stage(session, job):
    return project(session, job.id)["stages"]["gaps"]


def allow_comparable_pair(monkeypatch):
    """Keep anchor/persistence tests independent of the comparator's semantics."""
    monkeypatch.setattr("app.services.automated_provisional_gaps._comparability_verdict",
                        lambda _session, _job_id, packet: {
                            "version": "test", "pairs": [],
                            "comparable_papers": sorted({item["paper_id"] for item in packet.supporting}),
                            "passed": True,
                        })



def test_untyped_v3_findings_do_not_qualify_and_say_so(session, monkeypatch):
    job, records = build(session, monkeypatch, "rag", [L, R, R], typed=False)
    runner = Runner(lambda: [])
    assert gap_run(session, job, records, runner) == (None, "insufficient_evidence") and runner.calls == 0
    stage = gap_stage(session, job)
    assert stage["status"] == "not_eligible" and "have no recorded type" in stage["detail"]
    assert "not a 'no gap' result" in stage["detail"] and stage["measure"].startswith("0 of 3")


def test_an_old_saved_gap_on_untyped_findings_is_not_presented_as_a_finding(session, monkeypatch):
    job, records = build(session, monkeypatch, "rag", [L, R, R], typed=False)
    old_run = ModelRun(research_job=job, agent_role=AgentRole.GAP_DETECTION, model_tag="m", model_config={"agent_outcome": "generated"},
                       prompt_template_version="automated-provisional-gap-v2", status=ModelRunStatus.SUCCESS)
    session.add(old_run); session.flush()
    session.add(AutomatedProvisionalGap(research_job_id=job.id, model_run_id=old_run.id, identity_hash="o" * 64, statement="Old gap.",
                                        rationale="Earlier rules.", uncertainty="Small corpus."))
    session.commit()
    stage = gap_stage(session, job)
    assert stage["status"] == "not_eligible" and "saved under earlier rules is kept for reference" in stage["detail"]


def test_typed_findings_without_a_limitation_or_future_direction_cannot_anchor_a_gap(session, monkeypatch):
    job, records = build(session, monkeypatch, "rag", [R, R, R])
    runner = Runner(lambda: [])
    assert gap_run(session, job, records, runner) == (None, "insufficient_evidence") and runner.calls == 0
    stage = gap_stage(session, job)
    assert stage["status"] == "abstained" and stage["detail"].startswith("No supported limitation or future direction to anchor a gap")


def test_unrelated_papers_are_not_comparable_and_no_request_is_made(session, monkeypatch):
    job, records = build(session, monkeypatch, "drl", [L, R])
    runner = Runner(lambda: [])
    assert gap_run(session, job, records, runner) == (None, "not_comparable") and runner.calls == 0
    gate = session.scalars(select(ModelRun).where(ModelRun.research_job_id == job.id, ModelRun.prompt_template_version == GATE_VERSION)).one()
    assert gate.model_config["provider"] == "local" and gate.model_config["agent_outcome"] == "not_comparable"  # not a cloud request
    assert gate.model_config["comparability"]["pairs"][0]["score"] == 0
    assert gap_run(session, job, records, runner) == (None, "not_comparable")  # resume: same verdict, no duplicate record
    assert session.scalar(select(func.count(ModelRun.id)).where(ModelRun.prompt_template_version == GATE_VERSION)) == 1
    stage = gap_stage(session, job)
    assert stage["status"] == "abstained" and stage["detail"].startswith("Not directly comparable: the structured comparison")
    assert "insufficient information" in stage["detail"] and "no gap request was made" in stage["detail"]


def test_run_many_persists_a_non_comparable_terminal_outcome_without_a_provider_call(session, monkeypatch):
    """The autonomous multi-gap route must not leave an eligible job as 'not run'."""
    job, records = build(session, monkeypatch, "drl", [L, R])
    # The production allowlist is made of EvidenceChunk IDs, not ClaimEvidence
    # link IDs.  Use the same identity type as the direct gap-run helper.
    allowed = frozenset(chunk.id for _claim, _evidence, chunk in records)
    runner = Runner(lambda: [])
    gaps, outcomes = run_many(session, job_id=job.id, allowed_chunk_ids=allowed,
                              assignment=GAP, runner=runner, max_attempts=1)
    assert gaps == () and outcomes == ("not_comparable",) and runner.calls == 0
    gate = session.scalars(select(ModelRun).where(ModelRun.research_job_id == job.id,
        ModelRun.prompt_template_version == GATE_VERSION)).one()
    assert gate.model_config["agent_outcome"] == "not_comparable"
    stage = project(session, job.id)["stages"]["gaps"]
    assert stage["status"] == "abstained" and "Not directly comparable" in stage["detail"]
    # Resume neither duplicates the deterministic checkpoint nor reaches the
    # provider, so it cannot consume a shared cloud-budget slot.
    again, repeated = run_many(session, job_id=job.id, allowed_chunk_ids=allowed,
                               assignment=GAP, runner=runner, max_attempts=1)
    assert again == () and repeated == ("not_comparable",) and runner.calls == 0
    assert session.scalar(select(func.count(ModelRun.id)).where(
        ModelRun.research_job_id == job.id,
        ModelRun.prompt_template_version == GATE_VERSION,
    )) == 1


def test_a_gap_citing_no_limitation_or_future_direction_is_not_saved(session, monkeypatch):
    job, records = build(session, monkeypatch, "rag", [L, R, R])
    allow_comparable_pair(monkeypatch)
    runner = Runner(lambda: [records[1][1].id, records[2][1].id])  # cites two RESULT findings only
    assert gap_run(session, job, records, runner) == (None, "not_anchored") and runner.calls == 1
    assert session.scalar(select(func.count(AutomatedProvisionalGap.id))) == 0
    run = session.scalars(select(ModelRun).where(ModelRun.research_job_id == job.id, ModelRun.agent_role == AgentRole.GAP_DETECTION)).one()
    assert run.status == ModelRunStatus.SUCCESS and run.model_config["agent_outcome"] == "abstained"
    assert run.model_config["abstain_reason"] == NOT_ANCHORED and run.model_config["comparability"]["passed"] is True
    stage = gap_stage(session, job)
    assert stage["status"] == "abstained" and "not anchored to a stated limitation or future direction" in stage["detail"]


def test_an_anchored_comparable_gap_is_saved(session, monkeypatch):
    job, records = build(session, monkeypatch, "rag", [L, R, F])
    allow_comparable_pair(monkeypatch)
    runner = Runner(lambda: [records[0][1].id, records[1][1].id])  # limitation + result
    gap, outcome = gap_run(session, job, records, runner)
    assert outcome == "generated" and gap is not None and runner.calls == 1
    stage = gap_stage(session, job)
    assert stage["status"] == "gap_found" and stage["measure"] == "3 of 3 analyzed papers with a qualifying supported finding (2 required)"


def test_a_saved_gap_without_an_anchor_is_shown_as_an_abstention(session, monkeypatch):
    from app.models.research import AutomatedProvisionalGapReference
    job, records = build(session, monkeypatch, "rag", [L, R, R])
    old_run = ModelRun(research_job=job, agent_role=AgentRole.GAP_DETECTION, model_tag="m", model_config={"agent_outcome": "generated"},
                       prompt_template_version="automated-provisional-gap-v2", status=ModelRunStatus.SUCCESS)
    session.add(old_run); session.flush()
    gap = AutomatedProvisionalGap(research_job_id=job.id, model_run_id=old_run.id, identity_hash="u" * 64, statement="Results-only gap.",
                                  rationale="Two results.", uncertainty="Small corpus.")
    session.add(gap); session.flush()
    for claim, evidence, _ in records[1:]:  # cites the two RESULT findings, no limitation
        assessment = session.scalars(select(AutomatedSemanticAssessment).where(AutomatedSemanticAssessment.claim_id == claim.id)).one()
        session.add(AutomatedProvisionalGapReference(gap=gap, paper_id=claim.paper_id, claim_id=claim.id, automated_assessment_id=assessment.id,
                                                     claim_evidence_id=evidence.id, role="supporting"))
    session.commit()
    stage = gap_stage(session, job)
    assert stage["status"] == "abstained" and "not anchored to a stated limitation or future direction" in stage["detail"]


def test_v4_claim_limit_is_240_characters():
    assert v4.MAX_CLAIM_CHARS == 240 and "at most 240 characters" in v4.extraction_prompt([])
    parsed = v4.parse_gemini_plain_text_response_v4("RESULT | E1 | " + "a" * 240 + "\nRESULT | E2 | " + "b" * 241, v4.ClaimExtractionResponseV4, {})
    assert [len(line.claim) for line in parsed.lines] == [240, 241]  # the parser keeps both; the run rejects the second


def test_packet_trimming_keeps_an_anchor_when_many_claims_do_not_fit(session, monkeypatch):
    """Regression (job 7debf9fc): 15 supported claims were trimmed to one RESULT claim per paper,
    dropping every limitation/future-direction anchor, so Agent 2 silently returned without a request."""
    from app.services.automated_provisional_gaps import AutomatedPacket, fit_packet, prepare_packet
    allow_comparable_pair(monkeypatch)
    papers = FIXTURE["rag"]["papers"]
    job = ResearchJob(topic=FIXTURE["rag"]["topic"], status=JobStatus.COMPLETED)
    session.add(job); session.flush()
    records, snapshots = [], {}
    long_tail = " The citation attribution consistency evaluation reports benchmark accuracy in detail."
    for index, paper_text in enumerate(papers):
        paper = Paper(title=f"Citation attribution consistency evaluation {index}", abstract="We study citation attribution consistency on a shared benchmark.", authors=[], openalex_id=f"W-trim-{job.id}-{index}", open_access_metadata={})
        doc = SourceDocument(paper=paper, document_type="pdf", status="available", content_hash=f"trim-{job.id}-{index}")
        session.add(ResearchJobPaper(research_job=job, paper=paper, included=True, analysis_selected=True, relevance_score=1 - index / 10))
        review = ModelRun(research_job=job, agent_role=AgentRole.SEMANTIC_REVIEW, model_tag="gemini-3.5-flash-lite", model_config={},
                          prompt_template_version="automated-semantic-assessment-batch-v1", status=ModelRunStatus.SUCCESS)
        session.add(review); session.flush()
        for number, claim_type in enumerate([R, R, R, R, L if index == 0 else F]):  # anchors listed last, as in the real job
            body = ("Future work will evaluate citation attribution consistency on the shared benchmark."
                    if claim_type is F else
                    "A limitation of citation attribution evaluation is scarce benchmark coverage."
                    if claim_type is L else
                    f"The citation attribution model achieved accuracy of {90 + number}% on the shared benchmark.") + long_tail
            chunk = EvidenceChunk(source_document=doc, page_number=2, chunk_index=number, start_offset=0, end_offset=len(body), text=body)
            claim_run = ModelRun(research_job=job, agent_role=AgentRole.CLAIM_EXTRACTION, model_tag="gemini-3.5-flash-lite", model_config={},
                                 prompt_template_version="claim-extraction-v4", status=ModelRunStatus.SUCCESS,
                                 outcome_status=ExtractionOutcomeStatus.CLAIMS_EXTRACTED)
            claim = ExtractedClaim(paper=paper, model_run=claim_run, claim_type=claim_type, claim_text=body)
            evidence = ClaimEvidence(claim=claim, evidence_chunk=chunk, quotation_text=body, quote_start_offset=0, quote_end_offset=len(body),
                                     quotation_status=CitationCheckStatus.VALID, source_location_status=CitationCheckStatus.VALID)
            session.add(evidence); session.flush()
            snapshots[claim.id] = f"snap-{claim.id}"
            session.add(AutomatedSemanticAssessment(claim=claim, model_run_id=review.id, evidence_snapshot=snapshots[claim.id],
                                                    assessment_status=SemanticSupportStatus.SUPPORTED, rationale="Stated.", uncertainty=None,
                                                    assessment_version="automated-semantic-assessment-batch-v1", assessed_at=NOW))
            records.append((claim, evidence, chunk))
    session.commit()
    monkeypatch.setattr("app.services.automated_provisional_gaps.eligibility", lambda claim: snapshots[claim.id])
    monkeypatch.setattr("app.services.automated_provisional_gaps.classify_topic_relevance",
                        lambda *_: SimpleNamespace(status="directly_relevant", matched_concepts=(), missing_concepts=()))
    allowed = frozenset(r[2].id for r in records)
    packet = prepare_packet(session, job.id, allowed_chunk_ids=allowed)
    fitted = fit_packet(packet, GAP)
    assert len(packet.supporting) == 15 and len(fitted.supporting) < 15  # trimming happens
    assert any(item["anchors"] for item in fitted.supporting) and fitted.eligible
    anchor = next(item for item in fitted.supporting if item["anchors"])
    other = next(item for item in fitted.supporting if item["paper_id"] != anchor["paper_id"])
    runner = Runner(lambda: [anchor["evidence_id"], other["evidence_id"]])
    gap, outcome = gap_run(session, job, records, runner)
    assert runner.calls == 1 and outcome == "generated" and gap is not None


def test_agent_two_refuses_to_silently_drop_analyzed_papers_for_input_capacity(session, monkeypatch):
    job = ResearchJob(topic="Packet coverage")
    session.add(job); session.commit()
    source = AutomatedPacket(tuple({"paper_id": f"paper-{index}", "anchors": index == 0}
                                   for index in range(5)), ())
    fitted = AutomatedPacket(source.supporting[:2], ())
    monkeypatch.setattr("app.services.automated_provisional_gaps.prepare_packet", lambda *_args, **_kwargs: source)
    monkeypatch.setattr("app.services.automated_provisional_gaps.fit_packet", lambda *_args, **_kwargs: fitted)

    class Runner:
        calls = 0
        def generate(self, *_args):
            self.calls += 1
            pytest.fail("capacity-blocked packet must not reach Gemini")

    runner = Runner()
    gap, outcome = run_gap(session, job_id=job.id, allowed_chunk_ids=frozenset(), assignment=GAP, runner=runner)
    record = session.scalars(select(ModelRun).where(ModelRun.research_job_id == job.id,
        ModelRun.prompt_template_version == PACKET_CAPACITY_VERSION)).one()
    assert gap is None and outcome == "packet_capacity_exceeded" and runner.calls == 0
    assert record.model_config["source_papers"] == [f"paper-{index}" for index in range(5)]
    assert record.model_config["fitted_papers"] == ["paper-0", "paper-1"]


@pytest.mark.parametrize("groups", [0, 1, 3, 5])
def test_multiple_gap_groups_are_bounded_and_sequential(session, monkeypatch, groups):
    job = ResearchJob(topic="Multi-gap fixture")
    session.add(job); session.commit()
    packet = AutomatedPacket(({"paper_id": "paper-a", "anchors": True}, {"paper_id": "paper-b", "anchors": False}), ())
    requested = [frozenset({f"p{index}", f"q{index}"}) for index in range(groups)]
    calls = []
    monkeypatch.setattr("app.services.automated_provisional_gaps.prepare_packet", lambda *_args, **_kwargs: packet)
    monkeypatch.setattr("app.services.automated_provisional_gaps.comparable_groups", lambda *_args, **_kwargs: tuple(requested))
    # The zero-group branch re-checks the deterministic verdict to distinguish
    # an ineligible packet from a recorded non-comparable outcome.  This
    # bounded orchestration fixture has no persisted Paper rows by design.
    monkeypatch.setattr("app.services.automated_provisional_gaps._comparability_verdict",
                        lambda *_args, **_kwargs: {"passed": True})
    monkeypatch.setattr("app.services.automated_provisional_gaps.run", lambda _session, **kwargs: (calls.append(kwargs["paper_ids"]) or (None, "abstained")))
    saved, outcomes = run_many(session, job_id=job.id, allowed_chunk_ids=frozenset(), assignment=GAP, runner=object(), max_attempts=5)
    assert saved == () and len(outcomes) == (groups or 1)
    assert calls == requested
