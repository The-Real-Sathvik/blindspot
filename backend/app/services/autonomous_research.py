"""Bounded, restart-safe orchestration of already-approved local research stages."""
from __future__ import annotations

from dataclasses import dataclass, replace

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.research import (AutomatedProvisionalGap, EvidenceChunk, ExtractedClaim, ModelRun, NoveltyChallenge,
    ResearchJob, ResearchJobPaper, SearchRun, SourceDocument)
from app.schemas.research import JobPaperStatus, JobStatus
from app.schemas.research import AgentRole
from app.services.claim_extraction_v3 import NoAdmissiblePassage, PROMPT_VERSION, run_development_extraction
from app.services.document_attempts import job_document_state, perform_attempt
from app.services.web_claims import ensure_processed_source
from app.services.automated_semantic_assessment import assess as assess_claim
from app.services.automated_provisional_gaps import VERSION as GAP_VERSION, run_many as run_provisional_gaps
from app.core.config import CLAIM_CONTRACT_V3, CLAIM_CONTRACT_V4, EVIDENCE_SELECTION_PAGE_ORDER, EVIDENCE_SELECTION_RANKED
from app.models.research import AutomatedSemanticAssessment
from app.services.automated_batch_assessment import MAX_CLAIMS as BATCH_MAX_CLAIMS, VERSION as BATCH_VERSION, assess_batch
from app.services.claim_extraction_v4 import run_v4_extraction
from app.services.evidence_retrieval import RETRIEVAL_VERSION, rank_chunks
from app.services.discovery_quality import rank_candidates
from app.services.openalex import NormalizedWork
from app.services.novelty_challenge import (NoveltyChallengeResult, challenge as challenge_novelty,
    load_input as novelty_input, persist as persist_novelty)
from app.services.preparation_stage import PreparationDiscoveryError, PreparationStage


def ranked_chunk_order(chunks, topic: str) -> list:
    """Chunks in evidence-retrieval rank order, then any unranked chunks in their original page order.

    Only the order changes: every chunk the page-order path could reach stays
    reachable, and chunk text, pages and offsets are untouched.
    """
    by_id = {chunk.id: chunk for chunk in chunks}
    ranked = [by_id[item.chunk_id] for item in rank_chunks(chunks, topic)]
    seen = {chunk.id for chunk in ranked}
    return ranked + [chunk for chunk in chunks if chunk.id not in seen]


@dataclass(frozen=True)
class AutonomousRunResult:
    outcome: str
    discovery: str
    processed: int
    evidence_ready: int
    failed_documents: int
    abstract_available: int
    claim_attempted: int = 0
    claim_accepted: int = 0
    claim_abstained: int = 0
    claim_failed: int = 0
    assessment_attempted: int = 0
    assessment_supported: int = 0
    assessment_failed: int = 0
    provisional_gap_outcome: str | None = None
    novelty_challenge_outcome: str | None = None
    limitation: str | None = None


class AutonomousResearchOrchestrator:
    """Runs persisted stages sequentially; optional V3 execution is explicitly consent-gated by the API."""
    def __init__(self, discovery_factory, *, downloader_factory=None, claim_runner=None, claim_assignment=None,
                 semantic_assignment=None, gap_assignment=None, shortlist_limit: int = 5,
                 max_claim_papers: int = 3, max_assessment_claims: int = 3, max_gap_runs: int = 2,
                 max_recovery_papers: int = 3, evidence_selection: str = EVIDENCE_SELECTION_PAGE_ORDER,
                 claim_contract: str = CLAIM_CONTRACT_V3, novelty_source_factory=None):
        if evidence_selection not in {EVIDENCE_SELECTION_PAGE_ORDER, EVIDENCE_SELECTION_RANKED}:
            raise ValueError("Unknown evidence selection mode.")
        if claim_contract not in {CLAIM_CONTRACT_V3, CLAIM_CONTRACT_V4}:
            raise ValueError("Unknown claim contract.")
        self.evidence_selection = evidence_selection
        self.claim_contract = claim_contract
        self.discovery_factory = discovery_factory
        self.downloader_factory = downloader_factory
        self.claim_runner = claim_runner
        self.claim_assignment = claim_assignment
        self.semantic_assignment = semantic_assignment
        self.gap_assignment = gap_assignment
        self.shortlist_limit = shortlist_limit
        self.max_claim_papers = max_claim_papers
        self.max_assessment_claims = max_assessment_claims
        self.max_gap_runs = max_gap_runs
        self.max_recovery_papers = max_recovery_papers
        self.novelty_source_factory = novelty_source_factory

    def prepare_only(self, session: Session, job: ResearchJob):
        """Internal cloud-free preparation capability; completed jobs are immutable."""
        if job.status is JobStatus.COMPLETED:
            raise RuntimeError("Completed jobs require an explicitly designed recovery operation.")
        return PreparationStage(self.discovery_factory, downloader_factory=self.downloader_factory,
                                shortlist_limit=self.shortlist_limit,
                                max_recovery_papers=self.max_recovery_papers,
                                state_fn=job_document_state, attempt_fn=perform_attempt).run(session, job)

    def run(self, session: Session, job: ResearchJob) -> AutonomousRunResult:
        """Normal path: prepare a verified corpus before any cloud-capable stage."""
        if job.status is JobStatus.COMPLETED:
            # A completed job may be resumed only through the analysis tail:
            # its durable prepared corpus is immutable, while terminal
            # per-paper checkpoints prevent a changed extraction setting from
            # replacing already persisted claims or invoking new acquisition.
            # Corpus recovery remains explicitly refused by ``prepare_only``.
            return self._run_legacy_after_preparation(session, job, preparation_completed=True)
        job.status = JobStatus.PROCESSING
        session.commit()
        try:
            corpus = self.prepare_only(session, job)
        except PreparationDiscoveryError:
            session.rollback()
            job = session.get(ResearchJob, job.id)
            job.status, job.error_info = JobStatus.RETRIABLE_ERROR, "Automatic paper discovery could not be completed. Existing saved work was preserved."
            session.commit()
            return AutonomousRunResult("blocked", "failed", 0, 0, 0, 0,
                                       limitation="Paper discovery is unavailable; retry this job later.")
        # The existing analysis tail reuses the durable prepared checkpoints.
        # It performs no duplicate download for extracted/terminal documents.
        result = self._run_legacy_after_preparation(session, job, preparation_completed=True)
        return replace(result, discovery=corpus.discovery, processed=corpus.processed,
                       evidence_ready=max(result.evidence_ready, corpus.evidence_ready),
                       failed_documents=max(result.failed_documents, corpus.failed_documents),
                       abstract_available=corpus.abstract_available)

    def run_gap_stage(self, session: Session, job: ResearchJob) -> str | None:
        """Agent 2 over the finalized analysis set. Used by run() and by the gap-only script, so both record identically."""
        if self.claim_runner is None or self.gap_assignment is None or not self.max_gap_runs:
            return None
        gap_attempts = session.scalar(select(func.count(ModelRun.id)).where(
            ModelRun.research_job_id == job.id, ModelRun.agent_role == AgentRole.GAP_DETECTION,
            ModelRun.prompt_template_version == GAP_VERSION)) or 0
        if gap_attempts >= self.max_gap_runs:
            # A completed standalone attempt may already have persisted a gap.
            # Reuse it without another provider call; a terminal failure has no
            # saved gap and remains non-retryable.
            saved_gap = session.scalar(select(AutomatedProvisionalGap.id).join(
                ModelRun, AutomatedProvisionalGap.model_run_id == ModelRun.id
            ).where(
                AutomatedProvisionalGap.research_job_id == job.id,
                ModelRun.prompt_template_version == GAP_VERSION,
            ).limit(1))
            return "reused" if saved_gap is not None else "already_attempted"
        allowed = frozenset(session.scalars(select(EvidenceChunk.id).join(SourceDocument)
            .join(ResearchJobPaper, ResearchJobPaper.paper_id == SourceDocument.paper_id)
            .where(ResearchJobPaper.research_job_id == job.id, ResearchJobPaper.analysis_selected.is_(True))).all())
        try:
            if session.in_transaction():
                session.commit()
            gaps, outcomes = run_provisional_gaps(
                session, job_id=job.id, allowed_chunk_ids=allowed,
                assignment=self.gap_assignment, runner=self.claim_runner,
                max_attempts=self.max_gap_runs - gap_attempts)
            session.commit()
            if gaps:
                return "generated"
            if "reused" in outcomes:
                return "reused"
            return outcomes[-1] if outcomes else "insufficient_evidence"
        except Exception:
            session.rollback()
            return "failed"

    def run_novelty_challenge(self, session: Session, job: ResearchJob, gap_outcome: str | None) -> str | None:
        """Bounded metadata-only counterevidence search after a saved Agent 2 gap."""
        if gap_outcome not in {"generated", "reused"} or self.novelty_source_factory is None:
            return None
        gaps = session.scalars(select(AutomatedProvisionalGap).where(
            AutomatedProvisionalGap.research_job_id == job.id).order_by(
                AutomatedProvisionalGap.created_at, AutomatedProvisionalGap.id).limit(self.max_gap_runs)).all()
        outcomes = []
        for gap in gaps:
            if session.scalar(select(NoveltyChallenge.id).where(NoveltyChallenge.gap_id == gap.id).limit(1)) is not None:
                continue
            try:
                if session.in_transaction():
                    session.commit()
                result = challenge_novelty(novelty_input(session, gap.id), self.novelty_source_factory())
                persist_novelty(session, gap.id, result)
                session.commit()
                outcomes.append(result.outcome)
            except Exception:
                session.rollback()
                # Failure is itself meaningful provenance: never leave a gap
                # looking screened when its bounded challenge could not start.
                try:
                    persist_novelty(session, gap.id, NoveltyChallengeResult((), (), "inconclusive",
                        "The bounded prior-work challenge could not be completed; this is not evidence that no prior work exists.",
                        "challenge_unavailable"))
                    session.commit()
                except Exception:
                    session.rollback()
                outcomes.append("inconclusive")
        return "reused" if not outcomes and gaps else ("completed" if outcomes else None)

    def _run_legacy_after_preparation(self, session: Session, job: ResearchJob,
                                      *, preparation_completed: bool = False) -> AutonomousRunResult:
        job.status = JobStatus.PROCESSING
        session.commit()  # accepted work survives a process interruption
        discovery = "reused"
        if not session.scalar(select(SearchRun.id).where(SearchRun.research_job_id == job.id).limit(1)):
            try:
                result = self.discovery_factory().discover(session, job, total_budget=30, shortlist_size=self.shortlist_limit)
                session.commit()
                discovery = "completed"
            except Exception:
                session.rollback()
                job = session.get(ResearchJob, job.id)
                job.status, job.error_info = JobStatus.RETRIABLE_ERROR, "Automatic paper discovery could not be completed. Existing saved work was preserved."
                session.commit()
                return AutonomousRunResult("blocked", "failed", 0, 0, 0, 0,
                                           limitation="Paper discovery is unavailable; retry this job later.")

        links = session.scalars(select(ResearchJobPaper).where(
            ResearchJobPaper.research_job_id == job.id, ResearchJobPaper.included.is_(True)
        ).order_by(ResearchJobPaper.relevance_score.desc(), ResearchJobPaper.paper_id).limit(self.shortlist_limit)).all()
        processed = evidence_ready = failed = 0

        # Resume existing finalized evidence before touching the historical
        # shortlist. This prevents a saved source-verified analysis set from
        # triggering acquisition/download operations for unrelated candidates.
        persisted_selected = session.scalars(select(ResearchJobPaper).where(
            ResearchJobPaper.research_job_id == job.id,
            ResearchJobPaper.analysis_selected.is_(True),
        )).all()
        persisted_extracted = []
        for link in persisted_selected:
            if job_document_state(session, job.id, link.paper)["status"] == "extracted":
                persisted_extracted.append(link)
        if preparation_completed:
            # Preparation owns acquisition.  The analysis tail must never
            # reopen its queue on resume, even where an older checkpoint has
            # only one prepared paper.  The all-links fallback supports
            # legacy/mock checkpoints whose selection flag predates this
            # stage; production preparation selects only proven documents.
            if not persisted_extracted:
                # Test-era checkpoints can model extraction without a saved
                # SourceDocument.  Preserve their recovery accounting, but do
                # not bypass the preparation stage's full-text topic screen
                # for a real document that it intentionally did not select.
                persisted_extracted = [link for link in session.scalars(select(ResearchJobPaper).where(
                    ResearchJobPaper.research_job_id == job.id)).all()
                    if job_document_state(session, job.id, link.paper)["status"] == "extracted"
                    and session.scalar(select(SourceDocument.id).where(SourceDocument.paper_id == link.paper_id).limit(1)) is None]
            candidate_links = persisted_extracted
            evidence_ready = len(candidate_links)
        elif len(persisted_extracted) >= 2:
            candidate_links = persisted_extracted
            evidence_ready = len(candidate_links)
        else:
            candidate_links = None

        if candidate_links is not None:
            for link in session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)).all():
                link.analysis_selected = False
            final_links = []
            seen_papers = set()
            for link in sorted(candidate_links, key=lambda item: (-(item.relevance_score or 0), item.paper_id)):
                if link.paper_id not in seen_papers:
                    link.analysis_selected = True
                    link.status = JobPaperStatus.ANALYZED
                    final_links.append(link)
                    seen_papers.add(link.paper_id)
                if len(final_links) >= self.shortlist_limit:
                    break
            session.commit()
            evidence_ready = len(final_links)
            claim_links = final_links
        else:
            claim_links = None

        def prepare(link):
            """Use one persisted source checkpoint; never retry a failed automatic attempt."""
            nonlocal processed, evidence_ready, failed
            paper = link.paper
            state = job_document_state(session, job.id, paper)
            if state["status"] == "extracted":
                evidence_ready += 1
                return state
            # An automatic run never retries a completed failed attempt. A later,
            # explicit recovery can use its retryability metadata instead.
            if state.get("attempt", {}).get("outcome") == "failed":
                failed += 1
                return state
            if state.get("can_acquire"):
                state = perform_attempt(session, job.id, paper, "acquire", downloader_factory=self.downloader_factory)
            if state.get("can_extract"):
                state = perform_attempt(session, job.id, paper, "extract")
            processed += 1
            if state["status"] == "extracted": evidence_ready += 1
            elif state["status"] == "failed": failed += 1
            return state

        if candidate_links is None:
            for link in links:
                prepare(link)

        abstract_available = sum(bool(link.paper.abstract and link.paper.abstract.strip()) for link in links)
        if candidate_links is None:
            # The visible shortlist remains unchanged. If it yielded no usable
            # evidence, recover through a bounded set of job-associated alternatives.
            candidate_links = list(links)
            # A pair is enough to make Agent 2 eligible, but it is not enough
            # to declare source preparation complete.  Continue through the
            # existing bounded recovery budget so the finalized analysis set
            # can contain the best available evidence, up to the shortlist
            # limit.  This never expands the number of downloads beyond
            # ``max_recovery_papers``.
            if evidence_ready < self.shortlist_limit:
                alternatives = session.scalars(select(ResearchJobPaper).where(
                    ResearchJobPaper.research_job_id == job.id, ResearchJobPaper.included.is_not(True)
                ).order_by(ResearchJobPaper.relevance_score.desc(), ResearchJobPaper.paper_id)).all()

                def readiness(link):
                    state = job_document_state(session, job.id, link.paper)
                    if state["status"] == "extracted": return 0
                    if state.get("can_extract"): return 1
                    if state.get("can_acquire"): return 2
                    return 3

                # A known mismatch must never win solely because it has an
                # accessible PDF. Uncertain saved metadata remains a bounded,
                # labelled second-screening tier after confirmed matches.
                def topic_coverage(link):
                    reason = link.decision_reason or ""
                    if "Topic coverage classification: confirmed_mismatch" in reason:
                        return "confirmed_mismatch"
                    if "Topic coverage classification: uncertain" in reason:
                        return "uncertain"
                    return "confirmed_match"  # legacy records lack this label

                def topic_eligible(link):
                    return topic_coverage(link) != "confirmed_mismatch"

                recovery = sorted(alternatives, key=lambda link: (
                    {"confirmed_match": 0, "uncertain": 1, "confirmed_mismatch": 2}[topic_coverage(link)],
                    -(link.relevance_score or 0), readiness(link), link.paper_id))
                recovery_attempts = 0
                for alternative in recovery:
                    if not topic_eligible(alternative):
                        continue
                    known = job_document_state(session, job.id, alternative.paper)
                    # Candidates without an approved route, already-terminal
                    # attempts, and already extracted documents perform no
                    # acquisition.  They must not consume a scarce download
                    # attempt ahead of a lower-ranked but source-ready paper.
                    if known["status"] == "extracted":
                        state = prepare(alternative)
                        candidate_links.append(alternative)
                        if evidence_ready >= self.shortlist_limit:
                            break
                        continue
                    if known.get("attempt", {}).get("outcome") == "failed":
                        prepare(alternative)
                        continue
                    if not (known.get("can_acquire") or known.get("can_extract")):
                        continue
                    if recovery_attempts >= self.max_recovery_papers:
                        break
                    recovery_attempts += 1
                    state = prepare(alternative)
                    if state["status"] == "extracted":
                        candidate_links.append(alternative)
                        if evidence_ready >= self.shortlist_limit:
                            break

            def confirmed_topic_coverage(link):
                """Resolve only an explicitly uncertain screen from saved source text.

                This is a deterministic term-coverage check, not a semantic
                assessment.  It upgrades no claim and only controls whether a
                source can enter the analysis set used by downstream agents.
                """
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
                work = NormalizedWork(link.paper.openalex_id or f"paper:{link.paper_id}", link.paper.title,
                                      link.paper.doi, link.paper.publication_year, link.paper.authors or [],
                                      f"{link.paper.abstract or ''}\n{combined}", link.paper.landing_page_url,
                                      link.paper.open_access_metadata or {}, link.paper.publication_type)
                result = rank_candidates(job.topic, [work])[0]
                if result.topic_coverage_status == "confirmed_match":
                    link.decision_reason = reason + " Full-text second screening classification: confirmed_match."
                else:
                    link.decision_reason = reason + " Full-text second screening classification: uncertain; required topic coverage was not established."
                return result.topic_coverage_status

            # The durable analysis set is the only source for Agent 1/2 and reports.
            # Historical shortlist membership is deliberately left untouched.
            for link in session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)).all():
                link.analysis_selected = False
            final_links = []
            seen_papers = set()
            for link in sorted(candidate_links, key=lambda item: (-(item.relevance_score or 0), item.paper_id)):
                state = job_document_state(session, job.id, link.paper)
                coverage = confirmed_topic_coverage(link) if state["status"] == "extracted" else "uncertain"
                if link.paper_id not in seen_papers and state["status"] == "extracted" and coverage == "confirmed_match":
                    link.analysis_selected = True
                    link.status = JobPaperStatus.ANALYZED
                    final_links.append(link)
                    seen_papers.add(link.paper_id)
                if len(final_links) >= self.shortlist_limit:
                    break
            session.commit()
            evidence_ready = len(final_links)
            claim_links = final_links

        claim_attempted = claim_accepted = claim_abstained = claim_failed = 0
        if self.claim_runner is not None and self.claim_assignment is not None:
            for link in claim_links:
                if claim_attempted >= self.max_claim_papers:
                    break
                # Checkpoint every terminal per-paper attempt. Failed calls are
                # not retried automatically on a later autonomous run.
                checkpoint = link.error_info or ""
                # Older autonomous runs collapsed the fresh-session preflight
                # error into this source-validation marker before ModelRun
                # creation. Re-evaluate that one legacy marker once; all new,
                # specific terminal checkpoints remain non-retryable.
                if checkpoint.startswith("[claim-extraction]") and checkpoint != "[claim-extraction] source validation blocked automatic analysis.":
                    continue
                document = session.scalar(select(SourceDocument).where(
                    SourceDocument.paper_id == link.paper_id
                ).order_by(SourceDocument.created_at, SourceDocument.id).limit(1))
                if document is None:
                    continue
                if self.claim_contract == CLAIM_CONTRACT_V4:
                    # One V4 request per paper over facet-diverse ranked spans.
                    try:
                        if session.in_transaction():
                            session.commit()
                        result = run_v4_extraction(session, job_id=job.id, document_id=document.id, topic=job.topic,
                                                   assignment=self.claim_assignment, runner=self.claim_runner,
                                                   source_guard=ensure_processed_source)
                    except NoAdmissiblePassage:
                        session.rollback()
                        continue
                    except Exception as error:
                        session.rollback()
                        link = session.get(ResearchJobPaper, link.id)
                        category = "source_validation_failed" if error.__class__.__name__ == "HTTPException" else "local_preflight_failed"
                        link.error_info = f"[claim-extraction] {category}; no automatic retry was made."
                        session.commit()
                        claim_failed += 1
                        continue
                    chunks = []  # the V3 per-chunk loop below does not run under V4
                else:
                    chunks = session.scalars(select(EvidenceChunk).where(
                        EvidenceChunk.source_document_id == document.id
                    ).order_by(EvidenceChunk.page_number, EvidenceChunk.chunk_index, EvidenceChunk.id)).all()
                    if self.evidence_selection == EVIDENCE_SELECTION_RANKED:
                        chunks = ranked_chunk_order(chunks, job.topic)
                    result = None
                for chunk in chunks:
                    try:
                        # V3 owns its SQLite transaction (BEGIN IMMEDIATE).
                        # Finish orchestration reads/writes before transferring
                        # transaction ownership, otherwise V3 rejects the call
                        # before it can record a ModelRun.
                        if session.in_transaction():
                            session.commit()
                        result = run_development_extraction(
                            session, job_id=job.id, chunk_id=chunk.id,
                            development_chunk_ids=frozenset([chunk.id]), assignment=self.claim_assignment,
                            runner=self.claim_runner, source_guard=ensure_processed_source,
                            select_complete_spans=True,
                        )
                    except NoAdmissiblePassage:
                        session.rollback()
                        continue
                    except Exception as error:
                        session.rollback()
                        link = session.get(ResearchJobPaper, link.id)
                        category = "source_validation_failed" if error.__class__.__name__ == "HTTPException" else "local_preflight_failed"
                        link.error_info = f"[claim-extraction] {category}; no automatic retry was made."
                        session.commit()
                        result = False
                    break
                if result is None:
                    continue
                if result is False:
                    claim_failed += 1
                    continue
                claim_attempted += 1
                run = session.get(ModelRun, result.model_run_id)
                if run is not None and not result.reused and "evidence_selection" not in (run.model_config or {}):
                    # Provenance of how this run's chunk was chosen; a reused run keeps its original record.
                    run.model_config = {**(run.model_config or {}), "evidence_selection": self.evidence_selection,
                                        "evidence_selection_version": RETRIEVAL_VERSION if self.evidence_selection == EVIDENCE_SELECTION_RANKED else None}
                link = session.get(ResearchJobPaper, link.id)
                if result.outcome == "claims_extracted":
                    claim_accepted += result.accepted_count
                    link.error_info = "[claim-extraction] completed with source-linked claims; semantic support remains unverified."
                elif result.outcome == "no_claims":
                    claim_abstained += 1
                    link.error_info = "[claim-extraction] abstained; no source-grounded claim was returned."
                else:
                    claim_failed += 1
                    category = run.error_category if run is not None and run.error_category else "failed_inference"
                    link.error_info = f"[claim-extraction] {category}; no automatic retry was made."
                session.commit()
        assessment_attempted = assessment_supported = assessment_failed = 0
        if self.claim_runner is not None and self.semantic_assignment is not None and self.claim_contract == CLAIM_CONTRACT_V4:
            # One batched request per paper (up to 5 claims), at most max_assessment_claims requests.
            selected_papers = [link.paper_id for link in claim_links]
            batches = 0
            for paper_id in selected_papers:
                if batches >= self.max_assessment_claims:
                    break
                claim_ids = session.scalars(select(ExtractedClaim.id).join(ModelRun, ExtractedClaim.model_run_id == ModelRun.id)
                    .where(ModelRun.research_job_id == job.id, ExtractedClaim.paper_id == paper_id)
                    .order_by(ExtractedClaim.created_at, ExtractedClaim.id).limit(BATCH_MAX_CLAIMS)).all()
                if not claim_ids:
                    continue
                try:
                    if session.in_transaction():
                        session.commit()
                    batch = assess_batch(session, job_id=job.id, claim_ids=list(claim_ids),
                                         assignment=self.semantic_assignment, runner=self.claim_runner)
                    session.commit()
                    if not batch.reused and batch.model_run_id is not None:
                        assessment_attempted += 1
                        batches += 1
                    assessment_supported += batch.supported
                    assessment_failed += int(batch.outcome == "failed")
                except Exception:
                    session.rollback()
                    assessment_failed += 1
        elif self.claim_runner is not None and self.semantic_assignment is not None:
            claims = session.scalars(select(ExtractedClaim).join(ModelRun, ExtractedClaim.model_run_id == ModelRun.id)
                .join(ResearchJobPaper, ResearchJobPaper.paper_id == ExtractedClaim.paper_id)
                .where(ModelRun.research_job_id == job.id, ResearchJobPaper.research_job_id == job.id,
                       ResearchJobPaper.analysis_selected.is_(True)).order_by(ExtractedClaim.created_at, ExtractedClaim.id)
                .limit(self.max_assessment_claims)).all()
            for claim in claims:
                # A claim already judged by a batched (V4-mode) request is never sent again,
                # even if the contract setting changed in between. Pure V3 jobs have no such rows.
                if session.scalar(select(AutomatedSemanticAssessment.id).where(
                        AutomatedSemanticAssessment.claim_id == claim.id,
                        AutomatedSemanticAssessment.assessment_version == BATCH_VERSION).limit(1)) is not None:
                    continue
                try:
                    if session.in_transaction():
                        session.commit()
                    result = assess_claim(session, job_id=job.id, claim_id=claim.id,
                                          assignment=self.semantic_assignment, runner=self.claim_runner)
                    session.commit()
                    if not result.reused:
                        assessment_attempted += 1
                    if result.outcome == "assessed":
                        # The persistent status, rather than quotation validity, controls Agent 2 eligibility.
                        row =session.get(AutomatedSemanticAssessment, result.assessment_id) if result.assessment_id else None
                        assessment_supported += int(row is not None and row.assessment_status.value == "supported")
                    else:
                        assessment_failed += 1
                except Exception:
                    session.rollback()
                    assessment_failed += 1

        provisional_gap_outcome = self.run_gap_stage(session, job)
        novelty_challenge_outcome = self.run_novelty_challenge(session, job, provisional_gap_outcome)

        job = session.get(ResearchJob, job.id)
        if evidence_ready:
            job.status, job.error_info = JobStatus.COMPLETED, None
            outcome = "complete"
            limitation = ("Claim extraction and automated semantic assessment use bounded, source-verified evidence. "
                          "Any automated gaps remain provisional and are not global-novelty findings.")
        else:
            job.status = JobStatus.COMPLETED
            job.error_info = "Automatic collection completed with insufficient full-text evidence. The report records this limitation."
            outcome, limitation = "insufficient_evidence", "No page-linked full-text evidence was prepared; abstracts remain preliminary metadata only."
        session.commit()
        return AutonomousRunResult(outcome, discovery, processed, evidence_ready, failed, abstract_available,
                                   claim_attempted, claim_accepted, claim_abstained, claim_failed,
                                   assessment_attempted, assessment_supported, assessment_failed,
                                   provisional_gap_outcome, novelty_challenge_outcome, limitation)
