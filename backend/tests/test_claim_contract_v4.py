"""Claim Extraction V4 + batched assessment behind BLINDSPOT_CLAIM_CONTRACT (default v3). Offline, mocked replies."""
import json

import pytest
from sqlalchemy import func, select

from app.core.config import (AutonomousAnalysisLimits, CLAIM_CONTRACT_V3, CLAIM_CONTRACT_V4,
    ConfigurationError, load_claim_contract)
from app.models.research import (AutomatedSemanticAssessment, ClaimEvidence, EvidenceChunk, ExtractedClaim, ModelRun, Paper,
    ResearchJob, ResearchJobPaper, SearchRun, SourceDocument, VerificationResult)
from app.schemas.research import AgentRole, ClaimType, DocumentStatus, JobStatus
from app.services import automated_batch_assessment as batch
from app.services import claim_extraction_v4 as v4
from app.services.automated_provisional_gaps import (AutomatedPacket, ProvisionalGapResponse, fit_packet, parse_gemini_gap_response,
    prompt_for as gap_prompt)
from app.services.automated_semantic_assessment import eligibility
from app.services.autonomous_research import AutonomousResearchOrchestrator
from app.services.claim_extraction_v3 import parse_gemini_plain_text_response
from app.services.cloud_inference import CloudBudget, cloud_request_size
from app.services.model_config import AgentModelAssignment
from app.services.ollama_client import InferenceMetrics

TOPIC = "Fake news detection on social media"
FRONT = ("Title line\nAbstract\nfrag. Fake news spreads quickly on social media platforms today. "
         "Many people read news on social networks every day. tail")
RESULTS = ("frag.\n5 Results\nWe evaluate on two public benchmarks. Our model achieves 97.5% accuracy on PolitiFact "
           "and outperforms all baselines. However, performance drops on PHEME because labels are limited. tail")
METHODS = ("frag.\n3 Method\nThis section describes the system. We propose a graph transformer that encodes users and posts. "
           "The model is trained on the PolitiFact dataset with standard settings. tail")
FUTURE = ("frag.\n6 Conclusion\nThis closes the study. In future work we plan to evaluate multilingual social media posts. tail")


def assignment(version):
    return AgentModelAssignment(provider="gemini", model_tag="gemini-3.5-flash-lite", output_tokens=512,
                                gemini_response_mode="plain_text", prompt_template_version=version)


CLAIM, ASSESS, GAP = assignment("claim-extraction-v3"), assignment("automated-semantic-assessment-v2"), assignment("automated-provisional-gap-v2")
CEILING = min(CLAIM.input_tokens, CLAIM.context_tokens - CLAIM.output_tokens)


def labels_in(prompt):
    return json.loads(prompt[prompt.rindex("\n[") + 1:])


def default_v4_reply(prompt):
    lines = []
    for entry in labels_in(prompt)[:5]:
        text = entry["text"]
        kind = ("RESULT" if "achieves" in text else "LIMITATION" if text.startswith("However") else
                "FUTURE_DIRECTION" if "future" in text else "DATASET" if "dataset" in text else "METHOD")
        lines.append(f"{kind} | {entry['label']} | {text[:150]}")
    return "\n".join(lines)


def default_batch_reply(prompt):
    return "\n".join(f"{entry['claim']} | supported | The quotation states it." for entry in labels_in(prompt))


class MockRunner:
    """Offline Gemini stand-in. Replies are raw plain text run through the real parsers.

    Every request reserves on a real CloudBudget (8 requests / 4096 output tokens)
    and must fit the provider admission ceiling, exactly as GeminiClient enforces.
    """
    def __init__(self, v4_reply=default_v4_reply, batch_reply=default_batch_reply, gap_reply="ABSTAIN",
                 max_requests=8, max_output_tokens=4096):
        self.v4_reply, self.batch_reply, self.gap_reply = v4_reply, batch_reply, gap_reply
        self.budget = CloudBudget(max_requests=max_requests, max_output_tokens_total=max_output_tokens)
        self.calls = []

    def generate(self, role, prompt, schema):
        chosen = {AgentRole.CLAIM_EXTRACTION: CLAIM, AgentRole.SEMANTIC_REVIEW: ASSESS, AgentRole.GAP_DETECTION: GAP}[role]
        size = cloud_request_size(chosen, prompt, schema)
        assert size <= CEILING, f"{schema.__name__} request of {size} bytes exceeds the admission ceiling"
        self.budget.reserve(chosen.output_tokens, size)  # raises if the shared budget would be exceeded
        self.calls.append((role, schema.__name__))
        diagnostics = {}
        if schema.__name__ == "ClaimExtractionResponseV4":
            return v4.parse_gemini_plain_text_response_v4(self.v4_reply(prompt), schema, diagnostics), InferenceMetrics(0.1, 120, None)
        if schema.__name__ == "BatchAssessmentResponse":
            return batch.parse_gemini_batch_assessment_response(self.batch_reply(prompt), schema, diagnostics), InferenceMetrics(0.1, 60, None)
        if schema.__name__ == "ProvisionalGapResponse":
            return parse_gemini_gap_response(self.gap_reply, schema, diagnostics), InferenceMetrics(0.1, 5, None)
        if schema.__name__ == "ClaimExtractionResponseV3":
            span = json.loads(prompt[prompt.index("[{"):])[0]
            return parse_gemini_plain_text_response(f"CLAIM: A finding.\nEVIDENCE_ID: {span['evidence_id']}", schema, diagnostics), InferenceMetrics(0.1, 12, None)
        if schema.__name__ == "AssessmentResponse":
            from app.services.automated_semantic_assessment import parse_gemini_assessment_response
            return parse_gemini_assessment_response("STATUS: supported\nRATIONALE: Stated.\nUNCERTAINTY: NONE", schema, diagnostics), InferenceMetrics(0.1, 12, None)
        raise AssertionError(schema.__name__)

    def count(self, role):
        return sum(r == role for r, _ in self.calls)


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr("app.services.autonomous_research.job_document_state", lambda _s, _j, _p: {"status": "extracted"})
    monkeypatch.setattr("app.services.autonomous_research.ensure_processed_source", lambda chunk, _document: chunk.text)
    monkeypatch.setattr("app.services.automated_semantic_assessment.ensure_processed_source", lambda chunk, _document: chunk.text)
    monkeypatch.delenv("BLINDSPOT_CLAIM_CONTRACT", raising=False)


def build_job(session, papers=3):
    job = ResearchJob(topic=TOPIC, status=JobStatus.PENDING)
    session.add(job); session.flush()
    for index in range(papers):
        paper = Paper(title=f"Paper {index}", authors=[], openalex_id=f"W-v4-{job.id}-{index}", open_access_metadata={})
        document = SourceDocument(paper=paper, document_type="pdf", status=DocumentStatus.AVAILABLE, content_hash=f"v4-{job.id}-{index}")
        for chunk_index, (page, body) in enumerate(((1, FRONT), (3, METHODS), (5, RESULTS), (6, FUTURE))):
            session.add(EvidenceChunk(source_document=document, page_number=page, chunk_index=chunk_index,
                                      start_offset=0, end_offset=len(body), text=body))
        session.add(ResearchJobPaper(research_job=job, paper=paper, included=True, analysis_selected=True, relevance_score=1 - index / 10))
    session.add(SearchRun(research_job=job, source_name="fixture", query_text=TOPIC, requested_limit=papers))
    session.commit()
    return job


def orchestrate(session, job, runner, contract=None, **kwargs):
    options = dict(claim_runner=runner, claim_assignment=CLAIM, semantic_assignment=ASSESS, gap_assignment=GAP, **kwargs)
    if contract:
        options["claim_contract"] = contract
    return AutonomousResearchOrchestrator(lambda: None, **options).run(session, job)


def first_document(session, job):
    paper_id = session.scalars(select(ResearchJobPaper.paper_id).where(ResearchJobPaper.research_job_id == job.id)
                               .order_by(ResearchJobPaper.relevance_score.desc())).first()
    return session.scalar(select(SourceDocument).where(SourceDocument.paper_id == paper_id))


def extract(session, job, runner):
    document_id, job_id = first_document(session, job).id, job.id
    session.commit()  # V4 requires a fresh session with no open transaction
    result = v4.run_v4_extraction(session, job_id=job_id, document_id=document_id, topic=TOPIC,
                                  assignment=CLAIM, runner=runner, source_guard=lambda chunk, _d: chunk.text)
    session.commit()
    return result


# --- Setting -------------------------------------------------------------------

def test_contract_setting_defaults_to_v3(monkeypatch):
    monkeypatch.setattr("app.core.config.load_dotenv", lambda **_kwargs: None)
    monkeypatch.delenv("BLINDSPOT_CLAIM_CONTRACT", raising=False)
    assert load_claim_contract() == CLAIM_CONTRACT_V3
    for value in ("v3", "V5", "4", "true", ""):
        monkeypatch.setenv("BLINDSPOT_CLAIM_CONTRACT", value)
        assert load_claim_contract() == CLAIM_CONTRACT_V3
    monkeypatch.setenv("BLINDSPOT_CLAIM_CONTRACT", " V4 ")
    assert load_claim_contract() == CLAIM_CONTRACT_V4
    with pytest.raises(ValueError):
        AutonomousResearchOrchestrator(lambda: None, claim_contract="v9")


# --- V4 parser -----------------------------------------------------------------

def parse(content):
    return v4.parse_gemini_plain_text_response_v4(content, v4.ClaimExtractionResponseV4, {})


def test_v4_parser_valid_abstain_truncated_extra_and_surplus_lines():
    ok = parse("RESULT | E1 | Accuracy was 97.5%.\nlimitation | e2 | Labels are limited.")
    assert [(l.claim_type, l.evidence_label) for l in ok.lines] == [("RESULT", "E1"), ("LIMITATION", "E2")] and not ok.dropped
    assert parse("ABSTAIN").abstained and not parse("ABSTAIN").lines
    mixed = parse("Here are the findings:\nRESULT | E1 | Accuracy was 97.5%.\nRESULT | E2 |\nRESULT E3 missing pipes")
    assert len(mixed.lines) == 1 and mixed.dropped == ["malformed_line", "malformed_line", "malformed_line"]
    surplus = parse("\n".join(f"RESULT | E{i} | Finding {i}." for i in range(1, 8)))
    assert len(surplus.lines) == 5 and surplus.dropped == ["too_many_lines", "too_many_lines"]
    assert parse("ABSTAIN\nRESULT | E1 | Something.").dropped == ["malformed_line"]  # ABSTAIN plus text is not an abstention
    with pytest.raises(Exception):
        v4.parse_gemini_plain_text_response_v4(None, v4.ClaimExtractionResponseV4, {})


# --- V4 run: per-line validation, length cap, provenance -------------------------

def test_v4_validates_each_line_and_drops_bad_ones_individually(session, offline):
    job = build_job(session, papers=1)
    def reply(prompt):
        entries = labels_in(prompt)
        good = entries[0]
        return "\n".join([
            f"RESULT | {good['label']} | {good['text'][:120]}",
            f"BACKGROUND | {entries[1]['label']} | Not an allowed type.",            # bad type
            "RESULT | E9 | Cites a label that was never supplied.",                   # unknown / foreign evidence
            f"METHOD | {good['label']} | Reuses an already used label.",              # duplicate evidence
            f"LIMITATION | {entries[2]['label']} | " + "x" * (v4.MAX_CLAIM_CHARS + 1),  # over-long: rejected, not truncated
        ])
    runner = MockRunner(v4_reply=reply)
    result = extract(session, job, runner)
    assert result.outcome == "claims_extracted" and result.accepted_count == 1 and result.rejected_count == 4
    assert set(result.rejection_codes) == {"unknown_type", "unknown_evidence", "duplicate_evidence", "claim_too_long"}
    run = session.get(ModelRun, result.model_run_id)
    assert run.model_config["claim_contract"] == "v4" and run.model_config["dropped_lines"] == 4 and run.model_config["accepted_lines"] == 1
    assert run.model_config["output_tokens"] == 512 and run.prompt_template_version == "claim-extraction-v4"
    assert all(len(c.claim_text) <= v4.MAX_CLAIM_CHARS for c in session.scalars(select(ExtractedClaim)))


def test_v4_rejects_nonprospective_text_labelled_as_future_direction(session, offline):
    job = build_job(session, papers=1)
    def reply(prompt):
        entries = labels_in(prompt)
        future = next(item for item in entries if "future" in item["text"].casefold())
        return "\n".join([
            f"FUTURE_DIRECTION | {entries[0]['label']} | This work proposes an efficient approach.",
            f"FUTURE_DIRECTION | {future['label']} | In future work we plan to evaluate multilingual social media posts.",
        ])
    result = extract(session, job, MockRunner(v4_reply=reply))
    assert result.accepted_count == 1 and result.rejected_count == 1
    assert result.rejection_codes == ("type_context_mismatch",)
    claim = session.scalar(select(ExtractedClaim).where(ExtractedClaim.model_run_id == result.model_run_id))
    assert claim is not None and claim.claim_type is ClaimType.FUTURE_DIRECTION


def test_v4_rejects_historical_future_work_as_an_author_direction():
    assert not v4.type_context_is_plausible(
        ClaimType.FUTURE_DIRECTION,
        "Other future work attempted to tackle this problem by generating GN-GloVe.",
    )
    assert v4.type_context_is_plausible(
        ClaimType.FUTURE_DIRECTION,
        "In future work, we plan to evaluate the proposed method on additional datasets.",
    )


def test_v4_saves_types_and_exact_provenance(session, offline):
    job = build_job(session, papers=1)
    result = extract(session, job, MockRunner())
    claims = session.scalars(select(ExtractedClaim).where(ExtractedClaim.model_run_id == result.model_run_id)).all()
    assert 3 <= len(claims) <= 5
    assert {c.claim_type for c in claims} >= {ClaimType.RESULT, ClaimType.LIMITATION}
    document = first_document(session, job)
    for claim in claims:
        (evidence,) = claim.evidence_links
        chunk = evidence.evidence_chunk
        assert claim.paper_id == document.paper_id == chunk.source_document.paper_id
        assert chunk.text[evidence.quote_start_offset:evidence.quote_end_offset] == evidence.quotation_text
        assert evidence.quotation_status.value == "valid" and evidence.source_location_status.value == "valid"
        assert chunk.page_number in {3, 5, 6}  # facet spans, never the page-1 background chunk


def test_v4_span_selection_is_facet_diverse_and_fits(session, offline):
    job = build_job(session, papers=1)
    document = first_document(session, job)
    chunks = session.scalars(select(EvidenceChunk).where(EvidenceChunk.source_document_id == document.id)).all()
    selected = v4.select_spans(chunks, TOPIC, document, assignment("claim-extraction-v4"), lambda chunk, _d: chunk.text)
    facets = [item.facet for item in selected]
    assert set(facets) >= {"result", "dataset", "limitation", "method", "future_work"} and max(facets.count(f) for f in set(facets)) <= v4.PER_FACET
    assert [item.label for item in selected] == [f"E{i}" for i in range(1, len(selected) + 1)]
    assert cloud_request_size(assignment("claim-extraction-v4"), v4.extraction_prompt(selected), v4.ClaimExtractionResponseV4) <= CEILING


def test_v4_excludes_high_confidence_flattened_table_spans():
    flattened = ("Model MuMiN-small MuMiN-medium MuMiN-large Random 40.07% 38.96% 38.79% "
                 "LaBSE 62.55% 55.85% 57.90% Table 7: Baseline test performance.")
    prose = "Table 7 reports a macro-average F1-score of 62.55% for the stated baseline."
    assert v4.is_flattened_table_span(flattened)
    assert not v4.is_flattened_table_span(prose)


def test_v4_no_valid_line_and_abstain_follow_v3_paths(session, offline):
    job = build_job(session, papers=1)
    failed = extract(session, job, MockRunner(v4_reply=lambda _p: "RESULT | E9 | Nothing valid.\nnot a line"))
    assert failed.outcome == "partial_error" and failed.accepted_count == 0
    assert session.get(ModelRun, failed.model_run_id).error_category == "ValidationRejections"
    job2 = build_job(session, papers=1)
    abstained = extract(session, job2, MockRunner(v4_reply=lambda _p: "ABSTAIN"))
    assert abstained.outcome == "no_claims" and abstained.accepted_count == 0


# --- Batched assessment ------------------------------------------------------------

def test_batch_parser_and_missing_or_invalid_ids_are_never_supported(session, offline):
    job = build_job(session, papers=1)
    extract(session, job, MockRunner())
    claims = session.scalars(select(ExtractedClaim).order_by(ExtractedClaim.created_at, ExtractedClaim.id)).all()
    ids = [c.id for c in claims[:3]]
    job_id = job.id
    session.commit()
    def reply(_prompt):
        return "\n".join(["C1 | supported | Stated directly.", "C1 | contradicted | Duplicate line.", "C2 | certainly | Bad status.",
                          "C9 | supported | Unknown claim.", "Some commentary."])
    runner = MockRunner(batch_reply=reply)
    result = batch.assess_batch(session, job_id=job_id, claim_ids=ids, assignment=ASSESS, runner=runner)
    assert result.outcome == "assessed" and result.assessed == (ids[0],) and result.supported == 1
    assert set(result.not_assessed) == {ids[1], ids[2]}
    rows = session.scalars(select(AutomatedSemanticAssessment)).all()
    assert [(r.claim_id, r.assessment_status.value) for r in rows] == [(ids[0], "supported")]
    row = rows[0]
    run = session.get(ModelRun, row.model_run_id)
    assert row.assessment_version == batch.VERSION and row.evidence_snapshot == eligibility(session.get(ExtractedClaim, ids[0]))
    assert run.agent_role == AgentRole.SEMANTIC_REVIEW and run.model_config["not_assessed"] == [ids[1], ids[2]]
    assert sorted(run.model_config["drop_reasons"]) == ["duplicate_claim", "invalid_status", "malformed_line", "unknown_claim"]
    assert session.scalar(select(func.count(VerificationResult.id))) == 0  # never written as human review
    # Re-running never sends already-assessed claims; the failed remainder is not retried either.
    session.commit()
    again = batch.assess_batch(session, job_id=job_id, claim_ids=ids, assignment=ASSESS, runner=runner)
    assert again.reused and runner.count(AgentRole.SEMANTIC_REVIEW) == 1


def test_batch_abstain_and_garbage_assess_nothing(session, offline):
    job = build_job(session, papers=1)
    extract(session, job, MockRunner())
    ids = [c.id for c in session.scalars(select(ExtractedClaim)).all()[:2]]
    job_id = job.id
    session.commit()
    abstained = batch.assess_batch(session, job_id=job_id, claim_ids=ids, assignment=ASSESS, runner=MockRunner(batch_reply=lambda _p: "ABSTAIN"))
    assert abstained.outcome == "abstained" and abstained.assessed == () and set(abstained.not_assessed) == set(ids)
    assert session.scalar(select(func.count(AutomatedSemanticAssessment.id))) == 0
    session.commit()
    with pytest.raises(ValueError):
        batch.assess_batch(session, job_id=job_id, claim_ids=ids * 3, assignment=ASSESS, runner=MockRunner())


# --- Orchestrator: budget, resume, v3 default, Agent 2 ---------------------------------

def test_v4_job_stays_within_three_three_two_and_4096_tokens(session, offline):
    job = build_job(session, papers=4)
    runner = MockRunner(gap_reply="ABSTAIN")
    result = orchestrate(session, job, runner, contract=CLAIM_CONTRACT_V4)
    assert runner.count(AgentRole.CLAIM_EXTRACTION) == 3 and runner.count(AgentRole.SEMANTIC_REVIEW) == 3
    assert runner.count(AgentRole.GAP_DETECTION) <= 2 and len(runner.calls) <= 8
    assert runner.budget.output_tokens_used <= 4096 and runner.budget.requests_used == len(runner.calls)
    assert result.claim_accepted >= 9 and result.assessment_supported >= 9
    assert session.scalar(select(func.count(ExtractedClaim.id))) == result.claim_accepted


@pytest.mark.parametrize(("papers", "requests", "tokens"), [(3, 8, 4096), (5, 12, 6144), (8, 18, 9216)])
def test_deep_analysis_is_explicitly_bounded_per_paper(session, offline, papers, requests, tokens):
    limits = AutonomousAnalysisLimits(analysis_papers=papers, recovery_attempts=papers,
                                      cloud_requests=requests, cloud_output_tokens=tokens)
    job = build_job(session, papers=papers)
    runner = MockRunner(max_requests=limits.cloud_requests, max_output_tokens=limits.cloud_output_tokens)
    result = orchestrate(session, job, runner, contract=CLAIM_CONTRACT_V4,
                         shortlist_limit=limits.analysis_papers, max_claim_papers=limits.analysis_papers,
                         max_assessment_claims=limits.analysis_papers, max_gap_runs=limits.gap_requests,
                         max_recovery_papers=limits.recovery_attempts)
    assert runner.count(AgentRole.CLAIM_EXTRACTION) == papers
    assert runner.count(AgentRole.SEMANTIC_REVIEW) == papers
    assert runner.budget.requests_used <= 2 * papers + limits.gap_requests
    assert runner.budget.output_tokens_used <= limits.cloud_output_tokens
    assert result.claim_attempted == papers and result.assessment_attempted == papers


def test_deep_analysis_requires_an_explicit_sufficient_budget():
    assert AutonomousAnalysisLimits().cloud_requests == 8
    with pytest.raises(ConfigurationError):
        AutonomousAnalysisLimits(analysis_papers=5, cloud_requests=8, cloud_output_tokens=4096)
    assert AutonomousAnalysisLimits(analysis_papers=8, recovery_attempts=8, gap_requests=5,
                                    cloud_requests=21, cloud_output_tokens=10752).gap_requests == 5


def test_v3_remains_the_default_and_is_unchanged(session, offline):
    job = build_job(session, papers=2)
    runner = MockRunner()
    orchestrate(session, job, runner)  # no contract given
    assert [schema for _, schema in runner.calls if schema.startswith("Claim")] == ["ClaimExtractionResponseV3"] * 2
    assert [schema for _, schema in runner.calls if "Assessment" in schema] == ["AssessmentResponse"] * 2
    assert {r.prompt_template_version for r in session.scalars(select(ModelRun).where(ModelRun.agent_role == AgentRole.CLAIM_EXTRACTION))} == {"claim-extraction-v3"}
    assert session.scalar(select(func.count(ExtractedClaim.id))) == 2  # one claim per paper, as now


def test_resume_never_repeats_calls_even_when_the_contract_changes(session, offline):
    job = build_job(session, papers=3)
    first = MockRunner()
    orchestrate(session, job, first, contract=CLAIM_CONTRACT_V4, max_claim_papers=1)
    done_claims = session.scalar(select(func.count(ExtractedClaim.id)))
    assert first.count(AgentRole.CLAIM_EXTRACTION) == 1 and first.count(AgentRole.SEMANTIC_REVIEW) == 1

    second = MockRunner()
    orchestrate(session, job, second, contract=CLAIM_CONTRACT_V3)  # setting switched back to v3
    assert second.count(AgentRole.CLAIM_EXTRACTION) == 2  # only the two unfinished papers
    batched = set(session.scalars(select(AutomatedSemanticAssessment.claim_id).where(AutomatedSemanticAssessment.assessment_version == batch.VERSION)))
    v2_claims = set(session.scalars(select(AutomatedSemanticAssessment.claim_id).where(AutomatedSemanticAssessment.assessment_version != batch.VERSION)))
    assert batched and not (batched & v2_claims)  # batch-assessed claims were not sent to V2 again

    third = MockRunner()
    orchestrate(session, job, third, contract=CLAIM_CONTRACT_V4)  # and to v4 once more
    assert third.count(AgentRole.CLAIM_EXTRACTION) == 0
    assert session.scalar(select(func.count(ExtractedClaim.id))) >= done_claims + 2


def test_agent2_packet_with_fifteen_claims_fits_its_input_limit():
    def item(paper, index):
        return {"paper_id": f"paper-{paper}", "paper_title": f"A fairly long paper title number {paper} about fake news detection",
                "year": 2024, "claim_id": f"claim-{paper}-{index}", "assessment_id": f"assessment-{paper}-{index}",
                "evidence_id": f"{paper:08d}-{index:04d}-4000-8000-000000000000", "chunk_id": "c", "page": 5,
                "claim": "Our model achieves 97.5% accuracy on PolitiFact and outperforms all baselines in this setting.",
                "quotation": "Our model achieves 97.5% accuracy on PolitiFact and outperforms all baselines on both public benchmarks.",
                "status": "supported", "rationale": "Stated.", "uncertainty": None}
    big = AutomatedPacket(tuple(item(p, i) for p in range(3) for i in range(5)), ())
    sized = assignment("automated-provisional-gap-v2")
    assert cloud_request_size(sized, gap_prompt(big), ProvisionalGapResponse) > CEILING  # unfitted, Agent 2 would be refused
    fitted = fit_packet(big, GAP)
    assert cloud_request_size(sized, gap_prompt(fitted), ProvisionalGapResponse) <= CEILING
    assert fitted.eligible and len({i["paper_id"] for i in fitted.supporting}) == 3
    small = AutomatedPacket((item(0, 0), item(1, 0)), ())
    assert fit_packet(small, GAP) is small  # V3-sized packets are unchanged
