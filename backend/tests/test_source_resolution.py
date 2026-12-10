"""Offline policy tests for metadata-only OA source resolution."""
import pytest

from app.models.research import Paper
from app.services.source_resolution import resolve_paper_source, resolve_paper_sources, resolve_url
from app.services.web_fulltext import document_state, source_url


@pytest.mark.parametrize(("url", "adapter"), [
    ("https://arxiv.org/pdf/2401.12345", "arxiv"),
    ("https://pmc.ncbi.nlm.nih.gov/articles/PMC7581503/pdf/", "pmc"),
    ("https://journals.plos.org/plosone/article/file?id=1&type=printable", "plos"),
    ("https://www.medrxiv.org/content/medrxiv/early/2025/10/30/2025.10.28.25338991.full.pdf", "medrxiv"),
    ("https://zenodo.org/records/20080496/files/Article%20One.pdf", "zenodo"),
])
def test_reviewed_repository_adapters_accept_only_their_direct_pdf_shapes(url, adapter):
    decision = resolve_url(url)
    assert decision.approved and decision.adapter_id == adapter


@pytest.mark.parametrize("url", [
    "http://arxiv.org/pdf/2401.12345",
    "https://arxiv.org.evil.test/pdf/2401.12345",
    "https://zenodo.org/records/12/files/unsafe%2fpath.pdf",
    "https://pmc.ncbi.nlm.nih.gov/articles/PMC7581503/pdf/../private.pdf",
    "https://journals.plos.org/plosone/article/file?id=1",
])
def test_unsafe_or_incomplete_direct_urls_are_never_approved(url):
    assert not resolve_url(url).approved


def test_metadata_resolution_prefers_repository_deduplicates_and_preserves_identity_basis():
    pmc = "https://PMC.NCBI.NLM.NIH.GOV/articles/PMC7581503/pdf/"
    paper = Paper(title="Resolved paper", doi="10.1000/example", openalex_id="W123", authors=[], open_access_metadata={
        "is_oa": True,
        "oa_url": pmc,
        "pdf_locations": [
            {"is_oa": True, "source_type": "repository", "pdf_url": pmc},
            {"is_oa": True, "source_type": "journal", "pdf_url": "https://journals.plos.org/plosone/article/file?id=1&type=printable"},
        ],
    })
    decisions = resolve_paper_sources(paper)
    chosen = resolve_paper_source(paper)
    assert len(decisions) == 2
    assert chosen.approved and chosen.adapter_id == "pmc"
    assert chosen.normalized_url.startswith("https://pmc.ncbi.nlm.nih.gov/")
    assert "DOI" in chosen.identity_basis and "OpenAlex ID" in chosen.identity_basis
    assert source_url(paper) == chosen.normalized_url


def test_unresolved_metadata_is_explained_without_guessing_a_pdf_url():
    paper = Paper(title="Landing page only", authors=[], open_access_metadata={
        "is_oa": True, "oa_url": "https://repository.example.org/article/123",
    })
    decision = resolve_paper_source(paper)
    assert decision.eligibility == "unsupported_adapter" and decision.normalized_url
    assert source_url(paper) is None
    state = document_state(paper)
    assert state["status"] == "unsupported"
    assert state["source_resolution"]["eligibility"] == "unsupported_adapter"


def test_missing_metadata_and_malformed_urls_stay_unresolved_or_unsafe():
    missing = Paper(title="No OA", authors=[], open_access_metadata={})
    malformed = Paper(title="Bad OA", authors=[], open_access_metadata={"is_oa": True, "oa_url": "https://arxiv.org/%2fprivate"})
    assert resolve_paper_source(missing).eligibility == "no_oa_location"
    assert resolve_paper_source(malformed).eligibility == "unsafe_url"
    assert document_state(missing)["status"] == "unavailable"
    assert document_state(malformed)["status"] == "unsupported"


def test_frozen_cross_domain_metadata_inventory_has_deterministic_policy_coverage():
    """Synthetic frozen metadata mirrors saved cross-domain OA route shapes; no transport is invoked."""
    papers = [
        Paper(title="Phishing survey", authors=[], open_access_metadata={"is_oa": True, "oa_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC7581503/pdf/"}),
        Paper(title="RAG preprint", authors=[], open_access_metadata={"is_oa": True, "oa_url": "https://arxiv.org/pdf/2401.12345"}),
        Paper(title="Clinical surveillance", authors=[], open_access_metadata={"is_oa": True, "oa_url": "https://www.medrxiv.org/content/medrxiv/early/2025/10/30/2025.10.28.25338991.full.pdf"}),
        Paper(title="Closed publisher", authors=[], open_access_metadata={"is_oa": False, "oa_url": "https://publisher.example.org/paper.pdf"}),
    ]
    decisions = [resolve_paper_source(paper) for paper in papers]
    assert [item.adapter_id for item in decisions[:3]] == ["pmc", "arxiv", "medrxiv"]
    assert sum(item.approved for item in decisions) == 3
    assert decisions[-1].eligibility == "unsupported_adapter"
