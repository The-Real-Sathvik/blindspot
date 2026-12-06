from datetime import datetime, timezone

from app.models.research import (AutomatedSemanticAssessment, ClaimEvidence, EvidenceChunk, ExtractedClaim, ModelRun,
    Paper, ResearchJob, ResearchJobPaper, SourceDocument)
from app.schemas.research import (AgentRole, CitationCheckStatus, ClaimType, DocumentStatus, ModelRunStatus,
    SemanticSupportStatus)
from app.services.finding_quality import evaluate


def quality(claim_type, text, quote=None, page_text=None):
    paper = Paper(title="Fixture", authors=[])
    document = SourceDocument(paper=paper, document_type="pdf", status=DocumentStatus.AVAILABLE)
    body = page_text or (quote or text)
    chunk = EvidenceChunk(source_document=document, page_number=1, chunk_index=0, start_offset=0, end_offset=len(body), text=body)
    quote = quote or text
    evidence = ClaimEvidence(evidence_chunk=chunk, quotation_text=quote, quote_start_offset=body.index(quote),
                             quote_end_offset=body.index(quote) + len(quote), quotation_status=CitationCheckStatus.VALID,
                             source_location_status=CitationCheckStatus.VALID)
    claim = ExtractedClaim(paper=paper, claim_type=claim_type, claim_text=text)
    return evaluate(claim, evidence, chunk, [chunk])


def test_documented_vague_adaptive_federated_dropout_result_is_not_gap_eligible():
    result = quality(ClaimType.RESULT, "This is observed in our experiment that our approach achieves better generalization.")
    assert result.provenance_valid
    assert result.gap_eligible is False
    assert {"missing_referent", "vague_result_context"}.issubset(result.codes)


def test_documented_catfedavg_dataset_referent_is_flagged_with_context_available():
    result = quality(ClaimType.DATASET, "It is a well-balanced dataset across all classes and is relatively difficult to learn as compared to MNIST.",
                     page_text="KMNIST-10 is used in this experiment. It is a well-balanced dataset across all classes and is relatively difficult to learn as compared to MNIST.")
    assert result.gap_eligible is False and "missing_referent" in result.codes
    assert result.context_available and result.context_page == 1


def test_documented_explainable_ai_layout_artifact_is_not_gap_eligible():
    result = quality(ClaimType.FUTURE_DIRECTION, "Their results suggest that future work may consider using placebic ACM Trans.")
    assert result.gap_eligible is False and "pdf_layout_artifact" in result.codes


def test_future_direction_requires_prospective_statement_but_keeps_indirect_future_work():
    conclusion = quality(ClaimType.FUTURE_DIRECTION, "In this work, we have proposed an approach that improves accuracy.")
    indirect = quality(ClaimType.FUTURE_DIRECTION, "Future research could benefit from evaluating resource heterogeneity.")
    assert not conclusion.gap_eligible and "finding_type_context_mismatch" in conclusion.codes
    assert indirect.gap_eligible


def test_short_identified_result_remains_gap_eligible():
    result = quality(ClaimType.RESULT, "HetTransformer achieved 97.5% accuracy on PolitiFact.")
    assert result.provenance_valid and result.gap_eligible and not result.codes


def test_agent_two_packet_excludes_quality_blocked_claims(session, monkeypatch):
    from app.services.automated_provisional_gaps import prepare_packet
    job = ResearchJob(topic="Finding quality fixture")
    paper = Paper(title="Fixture paper", authors=[])
    document = SourceDocument(paper=paper, document_type="pdf", status=DocumentStatus.AVAILABLE)
    link = ResearchJobPaper(research_job=job, paper=paper, included=True, analysis_selected=True)
    claim_run = ModelRun(research_job=job, agent_role=AgentRole.CLAIM_EXTRACTION, model_tag="fixture", model_config={},
                         prompt_template_version="claim-extraction-v4", status=ModelRunStatus.SUCCESS)
    assessment_run = ModelRun(research_job=job, agent_role=AgentRole.SEMANTIC_REVIEW, model_tag="fixture", model_config={},
                              prompt_template_version="fixture", status=ModelRunStatus.SUCCESS)
    good_text = "HetTransformer achieved 97.5% accuracy on PolitiFact."
    bad_text = "This is observed in our experiment that our approach achieves better generalization."
    good_chunk = EvidenceChunk(source_document=document, page_number=1, chunk_index=0, start_offset=0, end_offset=len(good_text), text=good_text)
    bad_chunk = EvidenceChunk(source_document=document, page_number=1, chunk_index=1, start_offset=0, end_offset=len(bad_text), text=bad_text)
    good = ExtractedClaim(paper=paper, model_run=claim_run, claim_type=ClaimType.RESULT, claim_text=good_text)
    bad = ExtractedClaim(paper=paper, model_run=claim_run, claim_type=ClaimType.RESULT, claim_text=bad_text)
    good_ev = ClaimEvidence(claim=good, evidence_chunk=good_chunk, quotation_text=good_text, quote_start_offset=0, quote_end_offset=len(good_text), quotation_status=CitationCheckStatus.VALID, source_location_status=CitationCheckStatus.VALID)
    bad_ev = ClaimEvidence(claim=bad, evidence_chunk=bad_chunk, quotation_text=bad_text, quote_start_offset=0, quote_end_offset=len(bad_text), quotation_status=CitationCheckStatus.VALID, source_location_status=CitationCheckStatus.VALID)
    session.add_all([job, link, claim_run, assessment_run, good_ev, bad_ev]); session.flush()
    for claim, snapshot in ((good, "good"), (bad, "bad")):
        session.add(AutomatedSemanticAssessment(claim=claim, model_run_id=assessment_run.id, evidence_snapshot=snapshot,
                    assessment_status=SemanticSupportStatus.SUPPORTED, rationale="Stated.", uncertainty=None,
                    assessment_version="fixture", assessed_at=datetime.now(timezone.utc)))
    session.commit()
    monkeypatch.setattr("app.services.automated_provisional_gaps.eligibility", lambda claim: "good" if claim.id == good.id else "bad")
    packet = prepare_packet(session, job.id, allowed_chunk_ids=frozenset({good_chunk.id, bad_chunk.id}))
    assert [item["claim_id"] for item in packet.supporting] == [good.id]
