from sqlalchemy import func, select

from app.models.research import Paper, PaperExternalIdentifier, ResearchJob, ResearchJobPaper, SearchResult, SearchRun
from app.services.discovery_quality import (
    QualityDiscoveryService,
    QueryExpander,
    SourceRecord,
    rank_candidates,
)
from app.services.openalex import NormalizedWork


def work(identifier: str, title: str, abstract: str | None, year: int = 2024) -> NormalizedWork:
    return NormalizedWork(
        openalex_id=identifier,
        title=title,
        doi=f"10.1000/{identifier.casefold()}",
        publication_year=year,
        authors=[],
        abstract=abstract,
        landing_page_url=None,
        open_access_metadata={"oa_url": "https://example.org/fulltext"},
    )


def test_query_expansion_is_deterministic_meaningful_and_unique() -> None:
    expander = QueryExpander()
    topic = "AI-based fake news detection on social media"
    queries = expander.expand(topic)
    assert queries == expander.expand(topic)
    assert len(queries) == 5
    assert len({query.casefold() for query in queries}) == 5
    assert all("fake news" in query.casefold() and "social media" in query.casefold() for query in queries)


def test_ranking_uses_title_abstract_synonyms_and_keeps_missing_abstract() -> None:
    topic = "AI-based fake news detection on social media"
    relevant = work("W1", "Transformer fake news detection on social media", "A deep learning misinformation classification study.")
    missing_abstract = work("W2", "Machine learning fake news detection", None)
    irrelevant = work("W3", "Soil moisture forecasting for agriculture", "Crop yield prediction from weather data.")
    ranked = rank_candidates(topic, [irrelevant, missing_abstract, relevant])
    assert [candidate.work.openalex_id for candidate in ranked] == ["W1", "W2", "W3"]
    assert ranked[1].score > 0
    assert "abstract unavailable" in ranked[1].reason
    assert ranked[2].score == 0
    assert "AI methods" in ranked[0].reason


def test_constrained_topics_keep_required_concepts_and_reject_accessible_drift() -> None:
    topic = "Federated LoRA under non-IID data and heterogeneous clients"
    queries = QueryExpander().expand(topic)
    assert all("lora" in query.casefold() and "federated" in query.casefold() and "non-iid" in query.casefold()
               for query in queries)
    exact = work("W-exact", "Federated LoRA for non-IID heterogeneous clients", "We evaluate federated low-rank adaptation under statistical heterogeneity.")
    broad_but_accessible = work("W-drift", "Federated learning for image classification", "An open-access benchmark without low-rank adaptation.")
    ranked = rank_candidates(topic, [broad_but_accessible, exact])
    assert [item.work.openalex_id for item in ranked] == ["W-exact", "W-drift"]
    assert ranked[0].has_required_topic_coverage is True
    assert ranked[1].missing_required_concepts == ("LoRA", "non-IID / heterogeneous clients")
    assert ranked[1].topic_coverage_status == "confirmed_mismatch"
    assert ranked[1].negated_required_concepts == ("LoRA",)


def test_required_concepts_cover_rag_citations_and_graph_fake_news() -> None:
    rag = rank_candidates("RAG citation faithfulness", [
        work("W-rag", "Citation faithfulness in retrieval-augmented generation", "RAG citation grounding is evaluated."),
        work("W-retrieval", "Retrieval augmented generation for question answering", "A retrieval study."),
    ])
    assert rag[0].work.openalex_id == "W-rag" and rag[0].has_required_topic_coverage
    assert rag[1].topic_coverage_status == "uncertain"
    assert "citation faithfulness" in rag[1].missing_required_concepts
    graph = rank_candidates("Graph-based fake news detection", [
        work("W-graph", "Graph neural fake news detection", "A graph-based misinformation detection method."),
        work("W-generic", "Graph neural networks for chemistry", "Molecular property prediction."),
    ])
    assert graph[0].work.openalex_id == "W-graph" and graph[0].has_required_topic_coverage
    assert graph[1].missing_required_concepts == ("fake news",)


def test_influenza_admission_topic_rejects_covid_only_but_keeps_synonymous_full_coverage():
    topic = "Wastewater surveillance for forecasting influenza hospital admissions"
    covid_only = work("W-covid", "Wastewater surveillance forecasts COVID-19 hospital admissions",
                      "We forecast SARS-CoV-2 admissions from wastewater monitoring.")
    influenza_synonym = work("W-flu", "Sewage monitoring predicts flu hospitalisation",
                             "Wastewater-based epidemiology forecasts influenza inpatient admissions.")
    missing_outcome = work("W-no-admission", "Influenza wastewater monitoring", "We detect flu RNA in sewage samples.")
    ranked = rank_candidates(topic, [covid_only, influenza_synonym, missing_outcome])
    by_id = {item.work.openalex_id: item for item in ranked}
    assert by_id["W-flu"].topic_coverage_status == "confirmed_match"
    assert by_id["W-covid"].topic_coverage_status == "confirmed_mismatch"
    assert by_id["W-covid"].conflicting_required_concepts == ("influenza (COVID-only)",)
    assert by_id["W-no-admission"].topic_coverage_status == "uncertain"
    assert "hospital admissions" in by_id["W-no-admission"].missing_required_concepts


def test_generic_detection_does_not_discard_unmapped_topic_subject_constraints() -> None:
    topic = "Phishing and social engineering detection"
    relevant = work("W-phishing", "Phishing and social-engineering detection", "We evaluate social engineering phishing messages.")
    generic = work("W-generic", "Generic anomaly detection", "A detector benchmark for operational telemetry.")
    ranked = {item.work.openalex_id: item for item in rank_candidates(topic, [relevant, generic])}
    assert ranked["W-phishing"].topic_coverage_status == "confirmed_match"
    assert ranked["W-generic"].topic_coverage_status == "uncertain"
    assert ranked["W-generic"].missing_required_concepts == (
        "topic constraint: phishing", "topic constraint: social engineering",
    )


def test_broad_topic_stays_ranked_without_false_coverage_gate() -> None:
    ranked = rank_candidates("AI applications in education", [
        work("W-education", "AI applications in education", "An educational AI study."),
        work("W-other", "Crop yield forecasting", "Agricultural machine learning."),
    ])
    assert ranked[0].work.openalex_id == "W-education"
    assert not ranked[0].required_concepts and ranked[0].has_required_topic_coverage


def test_bias_topic_preserves_bias_and_real_world_dataset_scope() -> None:
    topic = "Bias in machine learning models trained on real world datasets"
    direct = work("W-direct", "Bias mitigation for machine learning on real-world datasets",
                  "An empirical fairness study using benchmark datasets.")
    ml_only = work("W-ml", "Machine learning model selection", "A general machine learning study.")
    ranked = {item.work.openalex_id: item for item in rank_candidates(topic, [direct, ml_only])}
    assert ranked["W-direct"].topic_coverage_status == "confirmed_match"
    assert ranked["W-ml"].topic_coverage_status == "uncertain"
    assert set(ranked["W-ml"].missing_required_concepts) >= {"bias / fairness", "real-world datasets"}


def test_incomplete_metadata_is_an_explicit_bounded_second_screening_candidate(session) -> None:
    class MismatchedSource:
        source_name = "fixture"
        def search(self, _query, *, limit):
            return [SourceRecord(work("W-generic", "Federated image classification", "Open-access federated learning."), 1)][:limit]
    job = ResearchJob(topic="Federated LoRA under non-IID data")
    session.add(job); session.commit()
    result = QualityDiscoveryService(MismatchedSource()).discover(session, job, total_budget=5, shortlist_size=3)
    assert len(result.shortlisted) == 1
    link = session.scalar(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id))
    assert link is not None and link.included is True
    assert "Topic coverage classification: uncertain" in (link.decision_reason or "")


def test_explicitly_negated_lora_is_confirmed_mismatch_and_not_shortlisted(session) -> None:
    class NegatedSource:
        source_name = "fixture"
        def search(self, _query, *, limit):
            return [SourceRecord(work("W-negated", "Federated learning for image classification", "This study is without low-rank adaptation or LoRA."), 1)][:limit]
    job = ResearchJob(topic="Federated LoRA under non-IID data")
    session.add(job); session.commit()
    result = QualityDiscoveryService(NegatedSource()).discover(session, job, total_budget=5, shortlist_size=3)
    assert result.shortlisted == []
    link = session.scalar(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id))
    assert link is not None and link.included is False
    assert "confirmed_mismatch" in (link.decision_reason or "")


def test_disease_substitution_in_title_overrides_incidental_target_mentions() -> None:
    topic = "Wastewater surveillance for forecasting influenza hospital admissions"
    covid_only_title = work(
        "W-covid", "COVID-19 hospital admissions and wastewater data in Canada",
        "The introduction notes influenza surveillance, but this study evaluates SARS-CoV-2 wastewater signals.",
    )
    multi_pathogen = work(
        "W-multi", "Wastewater forecasts of influenza and COVID-19 hospital admissions",
        "We forecast influenza inpatient admissions using wastewater surveillance.",
    )
    ranked = {candidate.work.openalex_id: candidate for candidate in rank_candidates(topic, [covid_only_title, multi_pathogen])}
    assert ranked["W-covid"].topic_coverage_status == "confirmed_mismatch"
    assert ranked["W-covid"].conflicting_required_concepts == ("influenza (COVID-only)",)
    assert ranked["W-multi"].topic_coverage_status == "confirmed_match"


def test_unrelated_metadata_is_not_promoted_into_uncertain_screening(session) -> None:
    class MixedSource:
        source_name = "fixture"
        def search(self, _query, *, limit):
            return [
                SourceRecord(work("W-partial", "Federated learning for image classification", "A federated learning study."), 1),
                SourceRecord(work("W-unrelated", "Crop yield forecasting", "Agricultural weather prediction."), 2),
            ][:limit]
    job = ResearchJob(topic="Federated LoRA under non-IID data")
    session.add(job); session.commit()
    QualityDiscoveryService(MixedSource()).discover(session, job, total_budget=5, shortlist_size=3)
    links = session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)).all()
    selected = {link.paper.openalex_id for link in links if link.included}
    assert selected == {"W-partial"}


class RepeatingSource:
    source_name = "openalex"

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []
        self.records = [
            SourceRecord(work("W1", "Machine learning fake news detection on social media", "Misinformation classification using neural networks."), 1),
            SourceRecord(work("W2", "Transformer misinformation detection", "Fake news detection across social media."), 2),
            SourceRecord(work("W3", "Cross-domain fake news classification", None), 3),
        ]

    def search(self, query: str, *, limit: int) -> list[SourceRecord]:
        self.calls.append((query, limit))
        return self.records[:limit]


def test_provenance_shortlist_and_repeated_retrieval_are_idempotent(session) -> None:
    source = RepeatingSource()
    service = QualityDiscoveryService(source)
    job = ResearchJob(topic="AI-based fake news detection on social media")
    session.add(job)
    session.commit()

    first = service.discover(session, job, total_budget=30, shortlist_size=3)
    session.commit()
    assert len(first.queries) == 5
    assert source.calls and all(limit == 6 for _, limit in source.calls)
    assert first.retrieved_count == 15
    assert first.duplicate_count == 12
    assert len(first.shortlisted) == 3
    assert first.papers_created == 3
    assert first.associations_created == 3
    assert session.scalar(select(func.count()).select_from(SearchRun)) == 5
    assert session.scalar(select(func.count()).select_from(SearchResult)) == 15
    assert session.scalar(select(func.count()).select_from(PaperExternalIdentifier)) == 3
    assert session.scalar(select(func.count()).select_from(Paper)) == 3
    assert session.scalar(select(func.count()).select_from(ResearchJobPaper).where(ResearchJobPaper.included.is_(True))) == 3
    result = session.scalar(select(SearchResult).where(SearchResult.source_record_id == "W1"))
    assert result is not None and result.full_text_available is True
    assert result.selection_reason and "Topic concept coverage" in result.selection_reason

    second = service.discover(session, job, total_budget=30, shortlist_size=3)
    session.commit()
    assert second.papers_created == 0
    assert second.associations_created == 0
    assert session.scalar(select(func.count()).select_from(Paper)) == 3
    assert session.scalar(select(func.count()).select_from(ResearchJobPaper)) == 3
    assert session.scalar(select(func.count()).select_from(SearchRun)) == 10
    assert session.scalar(select(func.count()).select_from(SearchResult)) == 30
