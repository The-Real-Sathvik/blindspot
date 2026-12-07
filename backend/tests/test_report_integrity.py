"""PDF report integrity: exact Unicode quotations, report categories, readable reasons, filenames, read-only rendering."""
import re
from datetime import datetime, timezone
from hashlib import sha256

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.db.base import Base
from app.db.session import create_session_factory, create_sqlite_engine
from app.main import create_app
from app.models.research import (AutomatedProvisionalGap, AutomatedProvisionalGapReference, AutomatedSemanticAssessment, ClaimEvidence, EvidenceChunk, ExtractedClaim, ModelRun, Paper,
    ResearchJob, ResearchJobPaper, SearchRun, SourceDocument)
from app.schemas.research import (AgentRole, CitationCheckStatus, ClaimType, ExtractionOutcomeStatus, JobStatus,
    ModelRunStatus, SemanticSupportStatus)
from app.services.job_state import INSUFFICIENT_EVIDENCE_OUTCOME
from app.services.research_report import (APPENDIX_HEADING, HEADER_TEXT, PROVISIONAL_LABEL, SCREENING_HEADING, MissingGlyphError,
    _term_pattern, render_research_report_pdf)

# Every non-ASCII character found in the saved quotations, plus the required cases.
SPECIAL = "’ — ﬁ ﬂ α θ τ ∼ ∥ ∗ − 𝜅 𝑛 𝒩"  # the last three lie beyond U+FFFF (surrogate pairs in ToUnicode)
QUOTES = [
    "The model’s accuracy—measured on held-out data—was difficult to reproduce; ﬁne-tuning and ﬂuency both mattered.",
    "We set α = 0.5, θ ∼ 2 and τ ∥ ∗ with a margin of −3 dB.",
    "The verifier shows near-zero agreement (𝜅= 0.02, 𝑛= 843) under 𝒩(0, 1) noise.",
    # Longer than one page: it must wrap and continue across a page boundary without losing or changing characters.
    " ".join(f"Sentence {i}: the coefficient α’s range ∼ θ—τ remains stable under ﬁltering and ﬂow ∥ ∗ −{i}." for i in range(70)),
]
RAW_METADATA = "Topical suitability: related. Topic concept coverage 3/3. Metadata completeness: 1.000. Screening context: unverified."


@pytest.fixture
def api(tmp_path):
    engine = create_sqlite_engine("sqlite:///" + (tmp_path / "integrity.db").as_posix())
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with TestClient(create_app(session_factory=factory), headers={"X-Blindspot-Request": "1"}) as client:
        yield client, factory, engine
    engine.dispose()


def _paper(session, job, key, *, evidence_text=None, selected=True):
    paper = Paper(title=f"Paper {key} on θ-robust ﬁltering", authors=[{"name": "A. Researcher"}], openalex_id=f"W-int-{job.id}-{key}",
                  open_access_metadata={}, publication_year=2024)
    session.add(ResearchJobPaper(research_job=job, paper=paper, included=True, analysis_selected=selected, relevance_score=0.9,
                                 decision_reason=RAW_METADATA))
    chunk = None
    if evidence_text is not None:
        doc = SourceDocument(paper=paper, document_type="pdf", status="available", content_hash=f"h-{job.id}-{key}")
        chunk = EvidenceChunk(source_document=doc, page_number=7, chunk_index=0, start_offset=0, end_offset=len(evidence_text), text=evidence_text)
        session.add(chunk)
    session.flush()
    return paper, chunk


def _claim(session, job, paper, chunk, *, claim_type=ClaimType.RESULT, text=None):
    run = ModelRun(research_job=job, agent_role=AgentRole.CLAIM_EXTRACTION, model_tag="m", model_config={},
                   prompt_template_version="claim-extraction-v4", status=ModelRunStatus.SUCCESS,
                   outcome_status=ExtractionOutcomeStatus.CLAIMS_EXTRACTED)
    claim = ExtractedClaim(paper=paper, model_run=run, claim_type=claim_type, claim_text=text or "A finding.")
    session.add(ClaimEvidence(claim=claim, evidence_chunk=chunk, quotation_text=chunk.text, quote_start_offset=0, quote_end_offset=len(chunk.text),
                              quotation_status=CitationCheckStatus.VALID, source_location_status=CitationCheckStatus.VALID))
    review = ModelRun(research_job=job, agent_role=AgentRole.SEMANTIC_REVIEW, model_tag="m", model_config={},
                      prompt_template_version="automated-semantic-assessment-v2", status=ModelRunStatus.SUCCESS)
    session.add(review); session.flush()
    session.add(AutomatedSemanticAssessment(claim=claim, model_run_id=review.id, evidence_snapshot=f"s-{claim.id}",
                                            assessment_status=SemanticSupportStatus.SUPPORTED, rationale="Supported.", uncertainty=None,
                                            assessment_version="automated-semantic-assessment-v2", assessed_at=datetime.now(timezone.utc)))
    session.flush()
    return claim


def build_jobs(factory, quotes=QUOTES) -> dict:
    with factory() as session:
        jobs = {
            "ready": ResearchJob(topic="Unicode quotations", status=JobStatus.COMPLETED),
            "ready_twin": ResearchJob(topic="Unicode quotations", status=JobStatus.COMPLETED),  # same topic, different job
            "pending": ResearchJob(topic="Not started", status=JobStatus.PENDING),
            "processing": ResearchJob(topic="Still running", status=JobStatus.PROCESSING, error_info=INSUFFICIENT_EVIDENCE_OUTCOME),
            "failed": ResearchJob(topic="Failed run", status=JobStatus.FAILED, error_info="Discovery failed."),
            "insufficient": ResearchJob(topic="Concluded without evidence", status=JobStatus.COMPLETED,
                                        error_info=INSUFFICIENT_EVIDENCE_OUTCOME + " The report records this limitation."),
            # Recorded insufficient, but evidence was added after the run and findings were never run: incomplete, not terminal.
            "insufficient_later_evidence": ResearchJob(topic="Evidence added later", status=JobStatus.COMPLETED,
                                                       error_info=INSUFFICIENT_EVIDENCE_OUTCOME + " The report records this limitation."),
        }
        session.add_all(jobs.values()); session.flush()
        for name in ("ready", "ready_twin"):
            for index, quote in enumerate(quotes):
                paper, chunk = _paper(session, jobs[name], index, evidence_text=quote)
                _claim(session, jobs[name], paper, chunk)
        _paper(session, jobs["pending"], 0, evidence_text="Some evidence.")
        _paper(session, jobs["insufficient"], 0, selected=False)
        _paper(session, jobs["insufficient"], 1, selected=False)
        session.add(SearchRun(research_job=jobs["insufficient"], source_name="openalex", query_text="concluded without evidence",
                              requested_limit=6, retrieved_count=2))
        _paper(session, jobs["insufficient_later_evidence"], 0, evidence_text="Evidence saved after the run concluded.")
        session.commit()
        return {name: job.id for name, job in jobs.items()}


def pdf_text(content: bytes) -> str:
    """Extracted text with the running header and footer removed and layout line breaks collapsed (characters untouched)."""
    with fitz.open(stream=content, filetype="pdf") as pdf:
        lines = [line for page in pdf for line in page.get_text().splitlines()]
    body = [line for line in lines if line.strip() != HEADER_TEXT and not re.fullmatch(r".+  ·  \d+ / \d+", line.strip())]
    return " ".join(" ".join(body).split())


def snapshot(engine) -> dict:
    result = {}
    with engine.connect() as connection:
        for table in sorted(inspect(engine).get_table_names()):
            rows = sorted(repr(tuple(row)) for row in connection.execute(text(f'SELECT * FROM "{table}"')))
            result[table] = (len(rows), sha256("\n".join(rows).encode()).hexdigest())
    return result


def test_unicode_quotations_are_extracted_exactly(api):
    client, factory, _ = api
    jobs = build_jobs(factory)
    response = client.get(f"/api/jobs/{jobs['ready']}/report.pdf")
    assert response.status_code == 200 and response.headers["x-blindspot-report-kind"] == "research"
    extracted = pdf_text(response.content)
    for quote in QUOTES:
        assert " ".join(quote.split()) in extracted  # exact code points; only layout whitespace is collapsed
    for char in SPECIAL.split():
        assert char in extracted, f"U+{ord(char):04X} lost"
    # Each quotation follows its own label in Appendix A, with its page and both literal checks.
    appendix = extracted.split(APPENDIX_HEADING)[1]
    for quote in QUOTES:
        assert ("exact quotation, PDF page 7 · literal check: valid · source location: valid " + " ".join(quote.split())) in appendix
    with fitz.open(stream=response.content, filetype="pdf") as pdf:
        assert pdf.page_count >= 4  # cover + body, and the long quotation crossed a page boundary
        fonts = {font[3].split("+")[-1] for page in pdf for font in page.get_fonts()}
        assert fonts <= {"Noto Serif Regular", "Noto Sans Math Regular"} and "Noto Sans Math Regular" in fonts
        # Every font is embedded (a file stream exists), so viewers cannot substitute glyphs.
        assert all(pdf.extract_font(font[0])[3] for page in pdf for font in page.get_fonts())


def test_a_character_without_a_glyph_fails_instead_of_being_replaced(api):
    client, factory, _ = api
    jobs = build_jobs(factory, quotes=["Untranslatable 漢 character."])
    response = client.get(f"/api/jobs/{jobs['ready']}/report.pdf")
    assert response.status_code == 500 and "U+6F22" in response.json()["detail"]
    with factory() as session, pytest.raises(MissingGlyphError):
        render_research_report_pdf(session, jobs["ready"])


def test_report_categories_and_blocking(api):
    client, factory, _ = api
    jobs = build_jobs(factory)
    expected = {"ready": ("research", 200), "pending": (None, 409), "processing": (None, 409), "failed": (None, 409),
                "insufficient": ("limitations", 200), "insufficient_later_evidence": (None, 409)}
    for name, (kind, status) in expected.items():
        workflow = client.get(f"/api/jobs/{jobs[name]}").json()["workflow"]
        assert workflow["report_kind"] == kind, name
        assert workflow["report_ready"] is (kind == "research"), name
        for path in ("/report", "/report.pdf"):
            assert client.get(f"/api/jobs/{jobs[name]}{path}").status_code == status, (name, path)
    assert client.get(f"/api/jobs/{jobs['insufficient_later_evidence']}/report.pdf").json()["detail"] == \
        "Report available after findings reach a recorded outcome."

    response = client.get(f"/api/jobs/{jobs['insufficient']}/report.pdf")
    assert response.headers["x-blindspot-report-kind"] == "limitations"
    report = pdf_text(response.content)
    for heading in ("Research Limitations Report", "What was searched", "Source material available",
                    "Why reliable findings could not be established", "Why no research gap was identified", "Coverage limitations"):
        assert heading in report
    assert "Blindspot ran one search query against OpenAlex, which returned two records; two distinct candidate papers were kept." in report
    assert "OpenAlex concluded without evidence 6 2" in report  # the search table row
    # No findings or gaps are invented.
    assert "What did we learn?" not in report and "What research gap was proposed?" not in report and "PDF page" not in report


def test_filenames_are_readable_unique_and_stable(api):
    client, factory, _ = api
    jobs = build_jobs(factory)
    names = []
    for name in ("ready", "ready_twin", "ready"):
        workflow_name = client.get(f"/api/jobs/{jobs[name]}").json()["workflow"]["report_filename"]
        view = client.get(f"/api/jobs/{jobs[name]}/report.pdf").headers["content-disposition"]
        download = client.get(f"/api/jobs/{jobs[name]}/report.pdf?download=1").headers["content-disposition"]
        assert view == f'inline; filename="{workflow_name}"' and download == f'attachment; filename="{workflow_name}"'
        assert re.fullmatch(r"Unicode-quotations-[A-Za-z0-9]{8}-Report\.pdf", workflow_name)
        assert jobs[name].replace("-", "")[:8] in workflow_name
        names.append(workflow_name)
    assert names[0] == names[2] and names[0] != names[1]
    assert client.get(f"/api/jobs/{jobs['pending']}").json()["workflow"]["report_filename"] is None


def test_main_narrative_has_readable_reasons_and_no_raw_ranking_metadata(api):
    client, factory, _ = api
    jobs = build_jobs(factory)
    report = pdf_text(client.get(f"/api/jobs/{jobs['ready']}/report.pdf").content)
    narrative, appendix = report.split(APPENDIX_HEADING)
    assert "Metadata completeness" not in narrative and "Topic concept coverage" not in narrative and "0.900" not in narrative
    screening = appendix.split(SCREENING_HEADING)[1]
    assert ("Why included: Discovery screening rated it related to the research topic. "
            "Full text was acquired and split into one page-linked passage. Selected within the bounded analysis set.") in screening
    assert "Metadata completeness: 1.000" in screening and "Relevance score: 0.900" in screening
    assert "(s)" not in narrative  # no database-style plurals in the main text
    order = ["Research at a glance", "What did we learn?", "Why no provisional research gap was saved", "How gap eligibility was evaluated",
             "What did each analyzed paper contribute?", "How reliable is this conclusion?", "References", APPENDIX_HEADING, SCREENING_HEADING]
    positions = [report.index(heading) for heading in order]
    assert positions == sorted(positions)


def test_recovered_analysis_paper_and_no_gap_heading_are_described_honestly(api):
    client, factory, _ = api
    with factory() as session:
        job = ResearchJob(topic="Recovered paper", status=JobStatus.COMPLETED)
        session.add(job); session.flush()
        paper, chunk = _paper(session, job, "recovered", evidence_text="A recorded finding.")
        link = session.scalar(text("SELECT id FROM research_job_papers WHERE research_job_id=:job"), {"job": job.id})
        session.execute(text("UPDATE research_job_papers SET decision_reason=:reason WHERE id=:id"), {
            "reason": "Not selected after topical suitability and tie-level diversity review.", "id": link})
        _claim(session, job, paper, chunk)
        session.commit(); job_id = job.id
    report = pdf_text(client.get(f"/api/jobs/{job_id}/report.pdf").content)
    assert "Why no provisional research gap was saved" in report
    assert "How gap eligibility was evaluated" in report
    assert "Why was this gap proposed?" not in report
    assert "not in the original metadata shortlist, but was finalized for analysis after verified full-text recovery" in report


def test_pdf_generation_writes_nothing(api):
    client, factory, engine = api
    jobs = build_jobs(factory)
    before = snapshot(engine)
    for name in ("ready", "insufficient", "pending", "insufficient_later_evidence"):
        for path in ("/report", "/report.pdf", "/report.pdf?download=1"):
            client.get(f"/api/jobs/{jobs[name]}{path}")
    assert snapshot(engine) == before


def test_topic_terms_match_whole_words_with_hyphen_variants():
    assert _term_pattern("LoRA").search("federated lora fine tuning") and not _term_pattern("LoRA").search("further exploration")
    assert _term_pattern("Fine-Tuning").search("finetuning") and _term_pattern("Fine-Tuning").search("fine tuning")
    assert _term_pattern("Non-IID").search("non iid data") and _term_pattern("Resources").search("client resource limits")


def test_gap_explanation_findings_and_topic_coverage_without_repetition(api):
    client, factory, _ = api
    plan_a = "In future work, we plan to study fairness of dynamically selected sub-models in federated learning."
    plan_b = "Future work should evaluate fairness under heterogeneous federated clients."
    result = "Our method reduced communication cost by 40% on CIFAR-10."
    with factory() as session:
        job = ResearchJob(topic="Federated LoRA fairness", status=JobStatus.COMPLETED)
        session.add(job); session.flush()
        paper_a, chunk_a = _paper(session, job, "a", evidence_text=plan_a)
        paper_b, chunk_b = _paper(session, job, "b", evidence_text=f"{plan_b} {result}")
        claim_a = _claim(session, job, paper_a, chunk_a, claim_type=ClaimType.FUTURE_DIRECTION, text=plan_a)
        claim_b = _claim(session, job, paper_b, chunk_b, claim_type=ClaimType.FUTURE_DIRECTION, text=plan_b)
        _claim(session, job, paper_b, chunk_b, claim_type=ClaimType.RESULT, text=result)
        run = ModelRun(research_job=job, agent_role=AgentRole.GAP_DETECTION, model_tag="m", model_config={},
                       prompt_template_version="automated-provisional-gap-v2", status=ModelRunStatus.SUCCESS)
        session.add(run); session.flush()
        gap = AutomatedProvisionalGap(research_job_id=job.id, model_run_id=run.id, identity_hash="g" * 64,
                                      statement="How fair are dynamically selected sub-models across heterogeneous clients?",
                                      rationale="Both papers name fairness as future work.", uncertainty="No fairness metric is reported.")
        session.add(gap); session.flush()
        for claim in (claim_a, claim_b):
            session.add(AutomatedProvisionalGapReference(gap=gap, paper_id=claim.paper_id, claim_id=claim.id, role="supporting",
                                                         automated_assessment_id=claim.automated_assessments[0].id,
                                                         claim_evidence_id=claim.evidence_links[0].id))
        session.commit()
        job_id = job.id
    report = pdf_text(client.get(f"/api/jobs/{job_id}/report.pdf").content)
    narrative = report.split(APPENDIX_HEADING)[0]
    # The gap is prominent, labelled provisional, explained from saved records and kept apart from a confirmed gap.
    assert PROVISIONAL_LABEL in narrative
    # The gap question is stated in the at-a-glance takeaway, before the detailed sections.
    assert narrative.index("How fair are dynamically selected sub-models") < narrative.index("What did we learn?")
    assert narrative.index("What research gap was proposed?") < narrative.index("Why was this gap proposed?")
    assert "Recorded rationale: Both papers name fairness as future work." in narrative
    assert "All supporting findings are statements of future work or limitations written by the authors" in narrative
    assert "FUTURE WORK IS NOT A CONFIRMED GAP" in narrative and "Targeted novelty validation was not performed." in narrative
    assert "Researcher (2024a) (recorded as a stated future-work direction)" in narrative
    # Findings are grouped by recorded type; a finding that repeats its passage is shown once, not again as an excerpt.
    assert narrative.index("Reported results") < narrative.index("Stated future work")
    assert narrative.count(result) == 1 and "Matches the source passage word for word" in narrative
    # The topic term absent from every saved full text is flagged rather than implied.
    assert "None of the analyzed papers mentions “LoRA” in its saved full text." in narrative
    assert "Not established by the saved evidence." in narrative  # empty limitation cells are not filled in
