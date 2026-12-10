"""Deterministic, metadata-only resolution of approved open-access PDF sources.

This module deliberately does not fetch landing pages, follow identifiers over
the network, or manufacture PDF URLs.  It only turns an already persisted,
explicit OA location into a decision under a small reviewed adapter policy.
The downloader remains responsible for DNS, redirects, size, signature, and
PDF validation.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Protocol
from urllib.parse import unquote, urlparse, urlunparse


@dataclass(frozen=True)
class SourceDecision:
    normalized_url: str | None
    adapter_id: str | None
    source_type: str | None
    identity_basis: str
    eligibility: str  # approved | unsupported_adapter | unsafe_url | no_oa_location
    reason: str
    metadata_path: str | None = None

    @property
    def approved(self) -> bool:
        return self.eligibility == "approved" and self.normalized_url is not None

    def as_dict(self) -> dict:
        """Safe, compact API diagnostic; original metadata remains untouched."""
        return {
            "url": self.normalized_url,
            "adapter": self.adapter_id,
            "source_type": self.source_type,
            "identity_basis": self.identity_basis,
            "eligibility": self.eligibility,
            "reason": self.reason,
            "metadata_path": self.metadata_path,
        }


class RepositoryAdapter(Protocol):
    adapter_id: str
    label: str
    source_type: str

    def accepts(self, host: str, path: str, query: str) -> bool: ...


@dataclass(frozen=True)
class _PathAdapter:
    adapter_id: str
    label: str
    source_type: str
    hosts: frozenset[str]
    path_pattern: str
    required_query_token: str | None = None

    def accepts(self, host: str, path: str, query: str) -> bool:
        return (host in self.hosts and bool(re.fullmatch(self.path_pattern, path))
                and (self.required_query_token is None or self.required_query_token in query.split("&")))


# Adding a source requires an explicit adapter and path contract, rather than
# adding an ad-hoc hostname condition in acquisition or orchestration.
ADAPTERS: tuple[RepositoryAdapter, ...] = (
    _PathAdapter("arxiv", "arXiv repository", "repository", frozenset({"arxiv.org", "export.arxiv.org"}), r"/pdf/.+"),
    _PathAdapter("pmc", "PubMed Central repository", "repository", frozenset({"pmc.ncbi.nlm.nih.gov"}), r"/articles/PMC[0-9]+/pdf/(?:[^/]+)?"),
    _PathAdapter("medrxiv", "medRxiv repository", "repository", frozenset({"medrxiv.org", "www.medrxiv.org"}),
                 r"/content/medrxiv/early/[0-9]{4}/[0-9]{2}/[0-9]{2}/[A-Za-z0-9._-]+\.full\.pdf"),
    _PathAdapter("zenodo", "Zenodo repository", "repository", frozenset({"zenodo.org"}), r"/records/[0-9]+/files/[^/]+\.pdf"),
    _PathAdapter("plos", "PLOS publisher", "journal", frozenset({"journals.plos.org"}), r"/[^/]+/article/file", "type=printable"),
)


def _identity_basis(paper, provenance: str) -> str:
    bits = []
    if getattr(paper, "doi", None):
        bits.append("DOI")
    if getattr(paper, "openalex_id", None):
        bits.append("OpenAlex ID")
    return f"{provenance}; {' + '.join(bits) if bits else 'stored paper record'}"


def _safe_url(url: object) -> tuple[str | None, str | None, str | None, str | None]:
    """Return normalized transport URL plus parsed fields, or a safe reason."""
    if not isinstance(url, str) or not url.strip():
        return None, None, None, "No explicit PDF URL was supplied."
    try:
        raw = url.strip()
        parsed = urlparse(raw)
        raw_path = parsed.path
        if re.search(r"%(?:2f|5c|2e)", raw_path, flags=re.IGNORECASE):
            return None, None, None, "The URL contains encoded traversal or path separators."
        path = unquote(raw_path)
        if (parsed.scheme.casefold() != "https" or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.fragment or "%" in path or "\\" in path or any(part in {".", ".."} for part in path.split("/"))):
            return None, None, None, "The URL does not meet the HTTPS source-safety policy."
        host = (parsed.hostname or "").casefold()
        if not host:
            return None, None, None, "The URL has no hostname."
        # Preserve the encoded request path for transport; use decoded path only
        # for policy matching. Normalizing scheme/host supports stable de-duplication.
        normalized = urlunparse(("https", host, raw_path, "", parsed.query, ""))
        return normalized, host, path, None
    except (TypeError, ValueError):
        return None, None, None, "The URL could not be parsed safely."


def resolve_url(url: object, *, provenance: str = "explicit stored OA metadata", identity_basis: str = "stored paper record") -> SourceDecision:
    normalized, host, path, error = _safe_url(url)
    if error:
        return SourceDecision(None, None, None, identity_basis, "unsafe_url", error, provenance)
    parsed = urlparse(normalized)
    for adapter in ADAPTERS:
        if adapter.accepts(host, path, parsed.query):
            return SourceDecision(normalized, adapter.adapter_id, adapter.source_type, identity_basis, "approved",
                                  f"Approved direct PDF route for {adapter.label}.", provenance)
    return SourceDecision(normalized, None, None, identity_basis, "unsupported_adapter",
                          "The stored OA location is not a reviewed direct-PDF route.", provenance)


def _metadata_candidates(paper) -> Iterable[tuple[object, str, str | None, bool]]:
    """Yield explicit OA PDF candidates only, in deterministic repository-first order."""
    for identifier in getattr(paper, "external_identifiers", ()):
        metadata = getattr(identifier, "source_metadata", None)
        if getattr(identifier, "source_name", "").casefold() == "arxiv" and isinstance(metadata, dict):
            yield metadata.get("pdf_url"), "external identifier: arXiv", "repository", True
    metadata = getattr(paper, "open_access_metadata", None)
    if not isinstance(metadata, dict):
        return
    locations = metadata.get("pdf_locations")
    if isinstance(locations, list):
        for source_type in ("repository", "journal"):
            for index, location in enumerate(locations[:20]):
                if isinstance(location, dict) and location.get("is_oa") is True and location.get("source_type") == source_type:
                    yield location.get("pdf_url"), f"open_access_metadata.pdf_locations[{index}]", source_type, True
    oa_url = metadata.get("oa_url")
    if isinstance(oa_url, str):
        try:
            arxiv_url = urlparse(oa_url).hostname in {"arxiv.org", "export.arxiv.org"}
        except ValueError:
            arxiv_url = False
        # Retain a non-OA URL as a diagnostic, but it can never become an
        # approved source merely because its shape resembles a repository PDF.
        yield oa_url, "open_access_metadata.oa_url", None, bool(metadata.get("is_oa") is True or arxiv_url)


def resolve_paper_sources(paper) -> tuple[SourceDecision, ...]:
    """Return every explicit stored candidate once, preserving deterministic priority."""
    raw_candidates = list(_metadata_candidates(paper))
    if not raw_candidates:
        return (SourceDecision(None, None, None, _identity_basis(paper, "no OA metadata"), "no_oa_location",
                               "No explicit open-access PDF location is stored.", None),)
    decisions: list[SourceDecision] = []
    seen: set[str] = set()
    for raw_url, provenance, source_type, explicitly_oa in raw_candidates:
        decision = resolve_url(raw_url, provenance=provenance, identity_basis=_identity_basis(paper, provenance))
        if decision.approved and not explicitly_oa:
            decision = SourceDecision(decision.normalized_url, decision.adapter_id, decision.source_type,
                                      decision.identity_basis, "unsupported_adapter",
                                      "The stored URL is not explicitly marked open access by source metadata.", decision.metadata_path)
        key = decision.normalized_url or f"{provenance}:{raw_url!r}"
        if key in seen:
            continue
        seen.add(key)
        if decision.source_type is None and source_type is not None:
            decision = SourceDecision(decision.normalized_url, decision.adapter_id, source_type, decision.identity_basis,
                                      decision.eligibility, decision.reason, decision.metadata_path)
        decisions.append(decision)
    return tuple(decisions)


def resolve_paper_source(paper) -> SourceDecision:
    """Prefer the first approved source; otherwise retain the first actionable diagnostic."""
    decisions = resolve_paper_sources(paper)
    return next((item for item in decisions if item.approved), decisions[0])


def adapter_label(adapter_id: str | None) -> str | None:
    return next((adapter.label for adapter in ADAPTERS if adapter.adapter_id == adapter_id), None)
