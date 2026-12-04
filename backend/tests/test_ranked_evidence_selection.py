"""Ranked evidence selection behind BLINDSPOT_RANKED_EVIDENCE_SELECTION (default off)."""
import json

import pytest
from sqlalchemy import select

from app.core.config import EVIDENCE_SELECTION_PAGE_ORDER, EVIDENCE_SELECTION_RANKED, load_evidence_selection_mode
from app.models.research import ClaimEvidence, EvidenceChunk, ExtractedClaim, ModelRun, Paper, ResearchJob, ResearchJobPaper, SearchRun, SourceDocument
from app.schemas.research import AgentRole, DocumentStatus, JobStatus
from app.services.autonomous_research import AutonomousResearchOrchestrator, ranked_chunk_order
from app.services.claim_extraction_v3 import ClaimExtractionResponseV3
from app.services.model_config import AgentModelAssignment
from app.services.ollama_client import InferenceMetrics

TOPIC = "Fake news detection on social media"
# Chunk-edge fragments ("frag."/"tail") are discarded by V3, as in real extracted text.
FRONT = ("Title line\nAbstract\nfrag. Fake news spreads quickly on social media platforms today. "
         "Many people read news on social networks every day. tail")
RESULTS = ("frag.\n5 Results\nWe evaluate on two public benchmarks. Our model achieves 97.5% accuracy on PolitiFact "
           "and outperforms all baselines. However, performance drops on PHEME because labels are limited. tail")
ASSIGNMENT = AgentModelAssignment(provider="gemini", model_tag="gemini-3.5-flash-lite", output_tokens=512,
                                  gemini_response_mode="plain_text", prompt_template_version="claim-extraction-v3")


class MockRunner:
    """Offline stand-in for Gemini: cites the first supplied evidence ID; records every request."""
    def __init__(self):
        self.prompts = []

    def generate(self, role, prompt, schema):
        assert role == AgentRole.CLAIM_EXTRACTION
        self.prompts.append(prompt)
        spans = json.loads(prompt.rsplit("\n", 1)[1]) if prompt.rstrip().endswith("]") else json.loads(prompt[prompt.index("[{"):])
        claim = {"claim_statement": "A source-grounded finding.", "claim_category": "result",
                 "evidence_ids": [spans[0]["evidence_id"]], "uncertainty_or_missing_information": None}
        return schema.model_validate({"claims": [claim]}), InferenceMetrics(0.1, 12, None)


@pytest.fixture
def offline(monkeypatch):
    # Every finalized paper has extracted evidence; the source guard returns the stored page text.
    monkeypatch.setattr("app.services.autonomous_research.job_document_state", lambda _s, _j, _p: {"status": "extracted"})
    monkeypatch.setattr("app.services.autonomous_research.ensure_processed_source", lambda chunk, _document: chunk.text)
    monkeypatch.delenv("BLINDSPOT_RANKED_EVIDENCE_SELECTION", raising=False)


def build_job(session, papers=2):
    job = ResearchJob(topic=TOPIC, status=JobStatus.PENDING)
    session.add(job); session.flush()
    for index in range(papers):
        paper = Paper(title=f"Paper {index}", authors=[], openalex_id=f"W-ranked-{job.id}-{index}", open_access_metadata={})
        document = SourceDocument(paper=paper, document_type="pdf", status=DocumentStatus.AVAILABLE, content_hash=f"ranked-{index}")
        # Each chunk is the whole of its page (offset 0), so page text == chunk text.
        for chunk_index, (page, body) in enumerate(((1, FRONT), (5, RESULTS))):
            session.add(EvidenceChunk(source_document=document, page_number=page, chunk_index=chunk_index,
                                      start_offset=0, end_offset=len(body), text=body))
        session.add(ResearchJobPaper(research_job=job, paper=paper, included=True, analysis_selected=True, relevance_score=1 - index / 10))
    session.add(SearchRun(research_job=job, source_name="fixture", query_text=TOPIC, requested_limit=papers))
    session.commit()
    return job


def run(session, job, runner, **kwargs):
    return AutonomousResearchOrchestrator(lambda: None, claim_runner=runner, claim_assignment=ASSIGNMENT, **kwargs).run(session, job)


def claim_runs(session, job):
    return session.scalars(select(ModelRun).where(ModelRun.research_job_id == job.id, ModelRun.agent_role == AgentRole.CLAIM_EXTRACTION)
                           .order_by(ModelRun.created_at, ModelRun.id)).all()


def cited(session, job):
    """(paper_id, chunk page, quote, offsets, chunk id) of every saved claim citation."""
    rows = session.scalars(select(ClaimEvidence).join(ExtractedClaim).join(ModelRun).where(ModelRun.research_job_id == job.id)).all()
    return sorted((e.claim.paper_id, e.evidence_chunk.page_number, e.quotation_text, e.quote_start_offset, e.quote_end_offset, e.evidence_chunk_id) for e in rows)


def test_setting_is_off_by_default_and_only_true_enables_it(monkeypatch):
    monkeypatch.delenv("BLINDSPOT_RANKED_EVIDENCE_SELECTION", raising=False)
    monkeypatch.setattr("app.core.config.load_dotenv", lambda **_kwargs: None)  # ignore any local .env
    assert load_evidence_selection_mode() == EVIDENCE_SELECTION_PAGE_ORDER
    for value in ("1", "yes", "on", "", "false"):
        monkeypatch.setenv("BLINDSPOT_RANKED_EVIDENCE_SELECTION", value)
        assert load_evidence_selection_mode() == EVIDENCE_SELECTION_PAGE_ORDER
    monkeypatch.setenv("BLINDSPOT_RANKED_EVIDENCE_SELECTION", " TRUE ")
    assert load_evidence_selection_mode() == EVIDENCE_SELECTION_RANKED
    with pytest.raises(ValueError):
        AutonomousResearchOrchestrator(lambda: None, evidence_selection="something_else")


def test_setting_off_is_identical_to_current_page_order(session, offline):
    job = build_job(session)
    runner = MockRunner()
    result = run(session, job, runner)  # default: setting off
    citations = cited(session, job)
    # Current behaviour: the first page-order chunk with an admissible sentence (page 1) is sent.
    assert result.claim_attempted == 2 and len(runner.prompts) == 2
    assert {page for _, page, *_ in citations} == {1}
    assert all("Fake news spreads quickly" in prompt for prompt in runner.prompts)
    assert [r.model_config["evidence_selection"] for r in claim_runs(session, job)] == ["page_order", "page_order"]
    assert all(r.model_config["evidence_selection_version"] is None for r in claim_runs(session, job))


def test_setting_on_sends_the_ranked_chunk_with_exact_provenance(session, offline):
    job = build_job(session)
    runner = MockRunner()
    run(session, job, runner, evidence_selection=EVIDENCE_SELECTION_RANKED)
    citations = cited(session, job)
    assert {page for _, page, *_ in citations} == {5}
    assert all("97.5% accuracy" in prompt for prompt in runner.prompts)
    for paper_id, page, quote, start, end, chunk_id in citations:
        chunk = session.get(EvidenceChunk, chunk_id)
        assert chunk.source_document.paper_id == paper_id and chunk.page_number == page
        assert chunk.text[start:end] == quote  # exact quote at the recorded offsets
    runs = claim_runs(session, job)
    assert [r.model_config["evidence_selection"] for r in runs] == ["ranked", "ranked"]
    assert all(r.model_config["evidence_selection_version"] == "evidence-retrieval-v1" for r in runs)


def test_ranking_only_reorders_chunks():
    class Chunk:
        def __init__(self, index, page, body):
            self.id, self.source_document_id, self.page_number, self.chunk_index = f"c{index}", "doc", page, index
            self.start_offset, self.end_offset, self.text = 0, len(body), body
    chunks = [Chunk(0, 1, FRONT), Chunk(1, 5, RESULTS), Chunk(2, 9, "References\nonly a fragment without a sentence end")]
    ordered = ranked_chunk_order(chunks, TOPIC)
    assert [c.id for c in ordered] == ["c1", "c0", "c2"]  # unranked chunk kept, in page order, after ranked ones
    assert sorted(c.id for c in ordered) == sorted(c.id for c in chunks)


def test_request_and_token_limits_are_unchanged(session, offline):
    for mode in (EVIDENCE_SELECTION_PAGE_ORDER, EVIDENCE_SELECTION_RANKED):
        job = build_job(session, papers=4)
        runner = MockRunner()
        result = run(session, job, runner, evidence_selection=mode)
        runs = claim_runs(session, job)
        assert len(runner.prompts) == 3 and result.claim_attempted == 3  # max_claim_papers stays 3
        assert all(r.model_config["output_tokens"] == 512 for r in runs)
        assert all(r.model_config["model_tag"] == "gemini-3.5-flash-lite" for r in runs)


def test_resume_never_calls_again_for_a_completed_paper_even_after_the_setting_changes(session, offline):
    job = build_job(session, papers=3)
    first = MockRunner()
    run(session, job, first, max_claim_papers=1)  # partly finished job, setting off
    done_paper = session.scalars(select(ExtractedClaim.paper_id)).one()
    assert len(first.prompts) == 1

    second = MockRunner()
    run(session, job, second, evidence_selection=EVIDENCE_SELECTION_RANKED)  # resumed with the setting on
    assert len(second.prompts) == 2  # only the two unfinished papers
    claims_by_paper = {}
    for paper_id in session.scalars(select(ExtractedClaim.paper_id)):
        claims_by_paper[paper_id] = claims_by_paper.get(paper_id, 0) + 1
    assert claims_by_paper[done_paper] == 1 and len(claims_by_paper) == 3
    modes = {r.id: r.model_config["evidence_selection"] for r in claim_runs(session, job)}
    original = session.scalars(select(ExtractedClaim.model_run_id).where(ExtractedClaim.paper_id == done_paper)).one()
    assert modes[original] == "page_order"  # the completed paper keeps its original record
    assert sorted(modes.values()) == ["page_order", "ranked", "ranked"]

    third = MockRunner()
    run(session, job, third)  # resumed again, setting off: nothing left to do
    assert third.prompts == []
