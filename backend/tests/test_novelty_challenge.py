"""Controlled fixtures for the read-only Phase 3A counterevidence prototype."""
from app.services.novelty_challenge import (ExistingDiscoveryNoveltySource, MAX_QUERIES, MAX_RESULTS_PER_QUERY, NoveltyChallengeInput,
    SupportingSource, build_queries, challenge)
from app.services.openalex import NormalizedWork
from app.services.novelty_challenge import persist
from app.models.research import AutomatedProvisionalGap, ModelRun, ResearchJob
from app.schemas.research import AgentRole, ModelRunStatus
from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text


def source(title, *, doi=None, arxiv=None, year=2020, abstract=None, openalex_id="W-source"):
    metadata = {"arxiv_id": arxiv} if arxiv else {}
    return NormalizedWork(openalex_id, title, doi, year, [], abstract, "https://example.test/work", metadata)


class Search:
    def __init__(self, records=(), error=False):
        self.records, self.error, self.calls = list(records), error, []

    def search(self, query, *, limit):
        self.calls.append((query, limit))
        if self.error:
            raise RuntimeError("offline fixture failure")
        return list(self.records)


def gap():
    return NoveltyChallengeInput(
        "gap-1",
        "Federated LoRA under non-IID heterogeneous clients lacks communication-efficient evaluation.",
        "Federated LoRA under non-IID data and heterogeneous clients",
        (
            SupportingSource("paper-a", "Federated LoRA baseline", 2020, "10.1000/a", None, "W-a", "claim-a", "evidence-a", "Quoted source A."),
            SupportingSource("paper-b", "Federated LoRA limitation", 2021, "10.1000/b", None, "W-b", "claim-b", "evidence-b", "Quoted source B."),
        ),
    )


def test_addressed_by_close_abstract_and_later_publication():
    candidate = source("Communication-efficient federated LoRA", doi="10.1000/c", year=2024,
                       abstract="We address federated LoRA under non-IID heterogeneous clients and evaluate a communication-efficient method.")
    result = challenge(gap(), Search([candidate]))
    assert result.outcome == "addressed" and result.candidates[0].outcome == "addressed"
    assert result.candidates[0].published_after_sources is True
    assert set(result.candidates[0].matched_concepts) >= {"federated", "lora"}


def test_partial_and_generic_overlap_are_not_promoted_to_addressed():
    partial = source("Federated LoRA communication", doi="10.1000/c", abstract="We improve communication efficiency for federated LoRA training.")
    generic = source("Federated systems", doi="10.1000/d", abstract="We discuss federated systems and related terminology.")
    result = challenge(gap(), Search([partial, generic]))
    assert result.outcome == "partially_addressed"
    assert [candidate.outcome for candidate in result.candidates] == ["partially_addressed", "inconclusive"]


def test_synonymous_low_rank_adaptation_counterexample_is_retained():
    candidate = source("Low-rank adaptation for federated clients", doi="10.1000/s", year=2024,
                       abstract="We address low-rank adaptation under non iid heterogeneous clients and evaluate communication-efficient training.")
    result = challenge(gap(), Search([candidate]))
    assert result.outcome == "addressed" and "lora" in result.candidates[0].matched_concepts
    assert any("low-rank adaptation" in query for query in result.queries)


def test_empty_and_failed_searches_are_honest():
    empty = challenge(gap(), Search())
    failed = challenge(gap(), Search(error=True))
    assert empty.outcome == "no_clear_match" and "not proof of novelty" in empty.limitation
    assert failed.outcome == "inconclusive" and failed.search_error == "search_unavailable"


def test_missing_metadata_is_inconclusive_and_original_or_duplicate_records_are_removed():
    original = source("Federated LoRA baseline", doi="10.1000/a", abstract="We address federated LoRA evaluation.")
    duplicate_doi = source("Duplicate", doi="10.1000/c", abstract="We address federated LoRA and evaluate it.", openalex_id="W-c1")
    duplicate_arxiv = source("Duplicate preprint", arxiv="2401.00001", abstract="We address federated LoRA and evaluate it.", openalex_id="W-c2")
    metadata_only = source("Federated LoRA evaluation", doi="10.1000/e", abstract=None)
    result = challenge(gap(), Search([original, duplicate_doi, duplicate_doi, duplicate_arxiv, duplicate_arxiv, metadata_only]))
    assert len(result.candidates) == 3  # original removed; DOI and arXiv versions each deduplicated
    assert result.candidates[-1].outcome == "inconclusive" and result.candidates[-1].evidence_kind == "metadata_only"


def test_screening_preserves_exact_abstract_and_distinguishes_missing_from_empty():
    complete = source("Complete", doi="10.1000/complete", abstract="Exact returned abstract.  Spacing is retained.")
    missing = source("Missing", doi="10.1000/missing", abstract=None)
    empty = source("Empty", doi="10.1000/empty", abstract="   ")
    candidates = challenge(gap(), Search([complete, missing, empty])).candidates
    assert candidates[0].screening_evidence["abstract_text"] == "Exact returned abstract.  Spacing is retained."
    assert candidates[0].screening_evidence["abstract_state"] == "complete_as_returned"
    assert candidates[1].screening_evidence["abstract_state"] == "missing"
    assert candidates[2].screening_evidence["abstract_state"] == "empty"
    assert all(candidate.screening_evidence["abstract_truncated"] is None for candidate in candidates)


def test_queries_preserve_constraints_and_stay_bounded():
    queries = build_queries(gap())
    assert 1 <= len(queries) <= MAX_QUERIES
    assert "Federated LoRA" in queries[0] and "non-IID" in queries[0]
    search = Search([source("Graph fake news detection", doi="10.1000/z", abstract="We evaluate graph fake news detection.")])
    result = challenge(gap(), search)
    assert all(limit == MAX_RESULTS_PER_QUERY for _query, limit in search.calls)
    assert result.candidates[0].outcome == "no_clear_match"  # topic drift is not evidence


def test_partial_search_failure_is_not_reported_as_no_clear_match():
    class Partial(Search):
        def search(self, query, *, limit):
            self.calls.append((query, limit))
            if len(self.calls) == 2:
                raise RuntimeError("timeout")
            return [source("Federated LoRA communication", doi="10.1000/c", abstract="We improve communication efficiency for federated LoRA training.")]
    result = challenge(gap(), Partial())
    assert result.outcome == "partially_addressed" and result.search_error == "search_incomplete"
    assert "incomplete" in result.limitation


def test_existing_source_adapter_shares_the_ten_result_budget_between_sources():
    calls = []
    class OpenAlex:
        def search(self, query, *, limit):
            calls.append(("openalex", limit)); return []
    class Arxiv:
        def search(self, query, *, limit):
            calls.append(("arxiv", limit)); return []
    assert ExistingDiscoveryNoveltySource(OpenAlex(), Arxiv()).search("bounded", limit=10) == []
    assert calls == [("openalex", 5), ("arxiv", 5)]


def test_persistence_is_idempotent_and_does_not_change_gap(session):
    job = ResearchJob(topic="Federated LoRA")
    run = ModelRun(research_job=job, agent_role=AgentRole.GAP_DETECTION, model_tag="test", model_config={},
                   prompt_template_version="automated-provisional-gap-v2", status=ModelRunStatus.SUCCESS)
    session.add_all([job, run]); session.flush()
    gap_row = AutomatedProvisionalGap(research_job_id=job.id, model_run_id=run.id, identity_hash="n" * 64,
                                      statement="Federated LoRA gap.", rationale="Saved rationale.", uncertainty="Saved uncertainty.")
    session.add(gap_row); session.commit()
    result = challenge(gap(), Search([source("Counterexample", doi="10.1000/c", abstract="We address federated LoRA under non-IID heterogeneous clients and evaluate communication efficiency.")]))
    first = persist(session, gap_row.id, result); session.commit()
    second = persist(session, gap_row.id, result)
    assert first.id == second.id and first.outcome == "addressed" and len(first.candidates) == 1
    assert first.candidates[0].screening_evidence["abstract_text"].startswith("We address federated LoRA")
    assert first.candidates[0].screening_evidence_version == "novelty-screening-evidence-v1"
    assert gap_row.statement == "Federated LoRA gap." and gap_row.rationale == "Saved rationale."


def test_zero_candidate_completed_search_is_retained_and_resume_does_not_duplicate(session):
    job = ResearchJob(topic="Federated LoRA")
    run = ModelRun(research_job=job, agent_role=AgentRole.GAP_DETECTION, model_tag="test", model_config={},
                   prompt_template_version="automated-provisional-gap-v2", status=ModelRunStatus.SUCCESS)
    session.add_all([job, run]); session.flush()
    gap_row = AutomatedProvisionalGap(research_job_id=job.id, model_run_id=run.id, identity_hash="z" * 64,
                                      statement="Federated LoRA gap.", rationale="Saved rationale.", uncertainty="Saved uncertainty.")
    session.add(gap_row); session.commit()
    result = challenge(gap(), Search())
    first = persist(session, gap_row.id, result); session.commit()
    second = persist(session, gap_row.id, result)
    assert first.id == second.id and first.search_status == "completed" and first.outcome == "no_clear_match"
    assert first.candidates == [] and first.queries


def test_novelty_migration_preserves_existing_gap_rows(tmp_path):
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    path = tmp_path / "novelty.db"
    config.set_main_option("sqlalchemy.url", "sqlite:///" + path.as_posix())
    command.upgrade(config, "20261126_0015")
    engine = create_engine("sqlite:///" + path.as_posix())
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO research_jobs (id, topic, status) VALUES ('saved', 'existing', 'PENDING')"))
    command.upgrade(config, "20261208_0017")
    assert {"novelty_challenges", "novelty_challenge_candidates"}.issubset(inspect(engine).get_table_names())
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT topic FROM research_jobs WHERE id='saved'")) == "existing"
        columns = {item["name"] for item in inspect(engine).get_columns("novelty_challenge_candidates")}
        assert {"screening_evidence", "screening_evidence_version"}.issubset(columns)
    command.downgrade(config, "20261126_0015")
    assert "novelty_challenges" not in inspect(engine).get_table_names()
    engine.dispose()
