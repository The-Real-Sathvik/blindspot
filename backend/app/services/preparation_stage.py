"""Bounded, cloud-free source preparation for an autonomous research job.

The stage persists only ordinary document checkpoints and finalized analysis
selection already owned by the job.  It never invokes inference and is safe to
exercise independently in offline diagnostics.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.research import EvidenceChunk, ResearchJob, ResearchJobPaper, SearchRun, SourceDocument
from app.schemas.research import JobPaperStatus
from app.services.discovery_quality import rank_candidates
from app.services.document_attempts import job_document_state, perform_attempt
from app.services.openalex import NormalizedWork


class PreparationDiscoveryError(RuntimeError):
    """Discovery failed before a reusable prepared corpus could be formed."""


@dataclass(frozen=True)
class PreparedPaper:
    paper_id: str
    source_document_id: str
    evidence_chunk_count: int
    relevance_status: str
    source_status: str


@dataclass(frozen=True)
class PreparedCorpus:
    research_job_id: str
    topic: str
    shortlist_limit: int
    recovery_attempt_limit: int
    discovery: str
    selected_paper_ids: tuple[str, ...]
    papers: tuple[PreparedPaper, ...]
    processed: int
    failed_documents: int
    abstract_available: int
    coverage: dict[str, object]
    fingerprint: str

    @property
    def evidence_ready(self) -> int:
        return len(self.selected_paper_ids)


class PreparationStage:
    """Discovery, source recovery, extraction, and durable analysis selection.

    The service has no cloud-provider dependency.  ``run`` is intentionally an
    internal capability: routes may use it only as part of a consented
    autonomous run; tests and maintenance tools can run it with mocked source
    preparation without making inference calls.
    """

    VERSION = "prepared-corpus-v1"

    def __init__(self, discovery_factory, *, downloader_factory=None, shortlist_limit: int = 5,
                 max_recovery_papers: int = 3, state_fn=job_document_state, attempt_fn=perform_attempt):
        self.discovery_factory = discovery_factory
        self.downloader_factory = downloader_factory
        self.shortlist_limit = shortlist_limit
        self.max_recovery_papers = max_recovery_papers
        self._state, self._attempt = state_fn, attempt_fn

    def run(self, session: Session, job: ResearchJob) -> PreparedCorpus:
        discovery = "reused"
        if not session.scalar(select(SearchRun.id).where(SearchRun.research_job_id == job.id).limit(1)):
            try:
                self.discovery_factory().discover(session, job, total_budget=30, shortlist_size=self.shortlist_limit)
                # Test and embedded discovery adapters may persist candidates
                # directly. Record a zero-result checkpoint so a later resume
                # never mistakes that completed discovery for an unstarted one.
                if not session.scalar(select(SearchRun.id).where(SearchRun.research_job_id == job.id).limit(1)):
                    session.add(SearchRun(research_job=job, source_name="preparation-stage", query_text=job.topic,
                                          requested_limit=1, retrieved_count=0))
                session.commit()
                discovery = "completed"
            except Exception as error:
                session.rollback()
                raise PreparationDiscoveryError("Automatic paper discovery could not be completed.") from error

        links = session.scalars(select(ResearchJobPaper).where(
            ResearchJobPaper.research_job_id == job.id, ResearchJobPaper.included.is_(True)
        ).order_by(ResearchJobPaper.relevance_score.desc(), ResearchJobPaper.paper_id).limit(self.shortlist_limit)).all()
        processed = evidence_ready = failed = 0
        persisted_selected = session.scalars(select(ResearchJobPaper).where(
            ResearchJobPaper.research_job_id == job.id, ResearchJobPaper.analysis_selected.is_(True),
        )).all()
        persisted_extracted = [link for link in persisted_selected
                               if self._state(session, job.id, link.paper)["status"] == "extracted"]
        candidate_links = persisted_extracted if len(persisted_extracted) >= 2 else None
        if candidate_links is not None:
            final_links = self._finalize_existing(session, job, candidate_links)
            evidence_ready = len(final_links)
        else:
            def prepare(link):
                nonlocal processed, evidence_ready, failed
                state = self._state(session, job.id, link.paper)
                if state["status"] == "extracted":
                    evidence_ready += 1
                    return state
                if state.get("attempt", {}).get("outcome") == "failed":
                    failed += 1
                    return state
                if state.get("can_acquire"):
                    state = self._attempt(session, job.id, link.paper, "acquire", downloader_factory=self.downloader_factory)
                if state.get("can_extract"):
                    state = self._attempt(session, job.id, link.paper, "extract")
                processed += 1
                if state["status"] == "extracted": evidence_ready += 1
                elif state["status"] == "failed": failed += 1
                return state

            for link in links:
                prepare(link)
            candidate_links = list(links)
            if evidence_ready < self.shortlist_limit:
                alternatives = session.scalars(select(ResearchJobPaper).where(
                    ResearchJobPaper.research_job_id == job.id, ResearchJobPaper.included.is_not(True)
                ).order_by(ResearchJobPaper.relevance_score.desc(), ResearchJobPaper.paper_id)).all()
                recovery_attempts = 0
                for alternative in self._ordered_recovery(session, job, alternatives):
                    known = self._state(session, job.id, alternative.paper)
                    if known["status"] == "extracted":
                        prepare(alternative); candidate_links.append(alternative)
                    elif known.get("attempt", {}).get("outcome") == "failed":
                        prepare(alternative)
                        continue
                    elif not (known.get("can_acquire") or known.get("can_extract")):
                        continue
                    else:
                        if recovery_attempts >= self.max_recovery_papers:
                            break
                        recovery_attempts += 1
                        if prepare(alternative)["status"] == "extracted":
                            candidate_links.append(alternative)
                    if evidence_ready >= self.shortlist_limit:
                        break
            final_links = self._finalize(session, job, candidate_links)

        abstract_available = sum(bool(link.paper.abstract and link.paper.abstract.strip()) for link in links)
        coverage = self._coverage(session, job, processed, failed, final_links)
        papers = tuple(self._prepared_paper(session, job, link) for link in final_links)
        fingerprint = sha256(json.dumps({
            "version": self.VERSION, "job": job.id, "topic": job.topic,
            "limits": [self.shortlist_limit, self.max_recovery_papers],
            "papers": [(item.paper_id, item.source_document_id, item.evidence_chunk_count) for item in papers],
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return PreparedCorpus(job.id, job.topic, self.shortlist_limit, self.max_recovery_papers, discovery,
                              tuple(link.paper_id for link in final_links), papers, processed, failed,
                              abstract_available, coverage, fingerprint)

    @staticmethod
    def _topic_coverage(link) -> str:
        reason = link.decision_reason or ""
        if "Topic coverage classification: confirmed_mismatch" in reason: return "confirmed_mismatch"
        if "Topic coverage classification: uncertain" in reason: return "uncertain"
        return "confirmed_match"  # legacy persisted records lack the label

    def _ordered_recovery(self, session: Session, job: ResearchJob, alternatives):
        def readiness(link):
            state = self._state(session, job.id, link.paper)
            return 0 if state["status"] == "extracted" else 1 if state.get("can_extract") else 2 if state.get("can_acquire") else 3
        return sorted((link for link in alternatives if self._topic_coverage(link) != "confirmed_mismatch"), key=lambda link: (
            {"confirmed_match": 0, "uncertain": 1}[self._topic_coverage(link)],
            -(link.relevance_score or 0), readiness(link), link.paper_id))

    def _confirmed_topic_coverage(self, session: Session, job: ResearchJob, link) -> str:
        reason = link.decision_reason or ""
        if "Topic coverage classification: uncertain" not in reason:
            return "confirmed_mismatch" if "confirmed_mismatch" in reason else "confirmed_match"
        texts = session.scalars(select(EvidenceChunk.text).join(SourceDocument).where(
            SourceDocument.paper_id == link.paper_id).order_by(EvidenceChunk.page_number, EvidenceChunk.chunk_index)).all()
        combined = ""
        for text in texts:
            if len(combined) >= 262144:
                break
            combined += "\n" + text[:262144 - len(combined)]
        work = NormalizedWork(link.paper.openalex_id or f"paper:{link.paper_id}", link.paper.title, link.paper.doi,
                              link.paper.publication_year, link.paper.authors or [], f"{link.paper.abstract or ''}\n{combined}",
                              link.paper.landing_page_url, link.paper.open_access_metadata or {}, link.paper.publication_type)
        result = rank_candidates(job.topic, [work])[0]
        if result.topic_coverage_status == "confirmed_match":
            link.decision_reason = reason + " Full-text second screening classification: confirmed_match."
        else:
            link.decision_reason = reason + " Full-text second screening classification: uncertain; required topic coverage was not established."
        return result.topic_coverage_status

    def _finalize_existing(self, session: Session, job: ResearchJob, links):
        for link in session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)).all():
            link.analysis_selected = False
        final = []
        for link in sorted(links, key=lambda item: (-(item.relevance_score or 0), item.paper_id)):
            if link.paper_id not in {item.paper_id for item in final}:
                link.analysis_selected = True; link.status = JobPaperStatus.ANALYZED; final.append(link)
            if len(final) >= self.shortlist_limit: break
        session.commit()
        return final

    def _finalize(self, session: Session, job: ResearchJob, candidates):
        for link in session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)).all():
            link.analysis_selected = False
        final, seen = [], set()
        for link in sorted(candidates, key=lambda item: (-(item.relevance_score or 0), item.paper_id)):
            state = self._state(session, job.id, link.paper)
            coverage = self._confirmed_topic_coverage(session, job, link) if state["status"] == "extracted" else "uncertain"
            document = session.scalar(select(SourceDocument.id).where(SourceDocument.paper_id == link.paper_id).limit(1))
            # A mocked or stale document checkpoint is not a prepared corpus:
            # durable source-document provenance is required before selection.
            if state["status"] == "extracted" and document is not None and coverage == "confirmed_match" and link.paper_id not in seen:
                link.analysis_selected = True; link.status = JobPaperStatus.ANALYZED; final.append(link); seen.add(link.paper_id)
            if len(final) >= self.shortlist_limit: break
        session.commit()
        return final

    def _prepared_paper(self, session: Session, job: ResearchJob, link) -> PreparedPaper:
        document = session.scalar(select(SourceDocument).where(SourceDocument.paper_id == link.paper_id).order_by(SourceDocument.created_at, SourceDocument.id).limit(1))
        count = len(document.evidence_chunks)
        return PreparedPaper(link.paper_id, document.id, count, self._topic_coverage(link), self._state(session, job.id, link.paper)["status"])

    def _coverage(self, session: Session, job: ResearchJob, processed: int, failed: int, selected) -> dict[str, object]:
        links = session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)).all()
        states = {link.paper_id: self._state(session, job.id, link.paper) for link in links}
        return {
            "discovered": len(links), "relevant": sum(self._topic_coverage(link) != "confirmed_mismatch" for link in links),
            "approved_oa": sum(bool(state.get("can_acquire") or state.get("can_extract") or state["status"] in {"downloaded", "extracted"}) for state in states.values()),
            "processed": processed, "failed": failed, "valid_pdfs": sum(state["status"] in {"downloaded", "extracted"} for state in states.values()),
            "extracted": sum(state["status"] == "extracted" for state in states.values()), "finalized": len(selected),
            "remaining_approved": sum(bool(state.get("can_acquire") or state.get("can_extract")) for state in states.values()),
        }
