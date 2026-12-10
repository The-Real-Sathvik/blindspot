"""Deterministic, evidence-linked Markdown reports for saved research jobs."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.research import (AutomatedProvisionalGap, AutomatedSemanticAssessment, CandidateGap,
    ClaimEvidence, EvidenceChunk, ExtractedClaim, ModelRun, Paper, ResearchJob, ResearchJobPaper, SearchRun, SourceDocument)
from app.models.research import NoveltyChallenge
from app.schemas.research import AgentRole, ClaimType
from app.services import report_layout as L
from app.services.gap_rules import type_is_reliable
from app.services.human_semantic_review import current_human_review
from app.services.document_attempts import job_document_state
from app.services.job_state import LIMITATIONS_REPORT, project as project_job_state, report_filename  # noqa: F401 (re-exported)

from app.services.report_layout import MissingGlyphError  # noqa: F401 (re-exported for the API)


def _line(value: str | None) -> str:
    return " ".join(str(value or "Not provided.").replace("\r", " ").replace("\n", " ").split())


def _doi_url(value: str | None) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"10\.\d{4,9}/[^\s<>]+", value, re.IGNORECASE):
        return None
    return "https://doi.org/" + quote(value, safe="/.-_();:")


def _reference_report_line(session: Session, reference) -> list[str]:
    paper = session.get(Paper, reference.paper_id)
    evidence = session.get(ClaimEvidence, reference.claim_evidence_id)
    title = _line(paper.title if paper else None)
    doi_url = _doi_url(paper.doi if paper else None)
    source = f"{title}" + (f" — {doi_url}" if doi_url else "")
    lines = [f"- {reference.role}: {source}; claim {reference.claim_id}; evidence {reference.claim_evidence_id}"]
    if evidence is not None:
        chunk = evidence.evidence_chunk
        lines.extend([
            f"  - PDF page {chunk.page_number}; quote offsets {evidence.quote_start_offset}–{evidence.quote_end_offset}; literal/source-location checks: {evidence.quotation_status.value}/{evidence.source_location_status.value}",
            f"  - Exact quotation: {_line(evidence.quotation_text)}",
        ])
    return lines


def build_research_report(session: Session, job_id: str) -> str:
    """Render only persisted artifacts; absence is stated rather than filled in."""
    workflow = project_job_state(session, job_id)
    job = session.get(ResearchJob, job_id)
    if job is None:
        raise ValueError("Research job not found.")
    analysis_ids = set(workflow["analysis_paper_ids"])
    links = session.scalars(
        select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)
        .order_by(ResearchJobPaper.included.desc(), ResearchJobPaper.relevance_score.desc(), ResearchJobPaper.paper_id)
    ).all()
    claims = session.scalars(
        select(ExtractedClaim).join(ModelRun, ExtractedClaim.model_run_id == ModelRun.id)
        .join(ResearchJobPaper, ResearchJobPaper.paper_id == ExtractedClaim.paper_id)
        .where(ModelRun.research_job_id == job.id, ModelRun.agent_role == AgentRole.CLAIM_EXTRACTION,
               ResearchJobPaper.research_job_id == job.id, ResearchJobPaper.paper_id.in_(analysis_ids))
        .order_by(ExtractedClaim.paper_id, ExtractedClaim.created_at, ExtractedClaim.id)
    ).all()
    gaps = session.scalars(
        select(CandidateGap).where(CandidateGap.research_job_id == job.id)
        .order_by(CandidateGap.created_at, CandidateGap.id)
    ).all()
    automated_gaps = session.scalars(select(AutomatedProvisionalGap).where(
        AutomatedProvisionalGap.research_job_id == job.id).order_by(AutomatedProvisionalGap.created_at, AutomatedProvisionalGap.id)).all()
    # Newest first; keep the first (latest) assessment per claim, matching the API projection.
    automated_assessments = {}
    for item in session.scalars(
        select(AutomatedSemanticAssessment).join(ExtractedClaim).join(ModelRun, ExtractedClaim.model_run_id == ModelRun.id)
        .where(ModelRun.research_job_id == job.id).order_by(AutomatedSemanticAssessment.assessed_at.desc())).all():
        automated_assessments.setdefault(item.claim_id, item)

    title = "# Blindspot research limitations report" if workflow.get("report_kind") == LIMITATIONS_REPORT else "# Blindspot research report"
    out = [title, "", "## Research topic", "", _line(job.topic), "", "## Executive summary", "",
           f"{workflow['candidate_count']} candidates were discovered; {len(workflow['analysis_paper_ids'])} papers with verified page-linked evidence were analyzed.",
           f"{workflow['evidence_chunk_count']} saved evidence passages support {workflow['claim_count']} claims; {workflow['assessment_count']} claims have current automated semantic assessments.",
           f"{workflow['supported_paper_count']} distinct finalized papers have supported automated assessments; {workflow['provisional_gap_count']} provisional gaps were saved.",
           "", "## Workflow status", ""]
    # The same authoritative status, measure and recorded reason the workspace displays.
    for name, key in (("Paper discovery & full-text preparation", "preparation"), ("Evidence", "evidence"),
                      ("Findings", "findings"), ("Research gaps", "gaps")):
        stage = workflow["stages"][key]
        out.append(f"- {name}: {stage['label']} — {stage['measure']}. {_line(stage['detail'])}")
    out.extend(["", "## Assessment summary", ""])
    assessment_statuses = workflow["assessment_statuses"]
    if not workflow["assessment_count"]:
        out.append("No current automated semantic assessments are saved.")
    else:
        out.extend(f"- {status.replace('_', ' ')}: {count}" for status, count in assessment_statuses.items() if count)
    out.extend(["", "## Analyzed papers", ""])
    included = [link for link in links if link.paper_id in analysis_ids]
    if not included:
        out.append("No source-verified analysis papers are available; discovery candidates were not treated as analyzed.")
    for link in included:
        paper = link.paper
        out.extend([f"- **{_line(paper.title)}** ({paper.publication_year or 'year not provided'})",
                    f"  - Selection: {_line(link.decision_reason)}",
                    f"  - DOI: {_line(paper.doi)}"])

    unselected = [link for link in links if link.paper_id not in analysis_ids]
    if unselected:
        out.extend(["", "## Discovery candidates not analyzed", ""])
        out.extend(f"- {_line(link.paper.title)} — no verified full-text evidence was selected for this report." for link in unselected)

    out.extend(["", "## Preliminary abstract metadata", ""])
    # Candidate abstracts remain clearly preliminary even when no paper reached
    # the finalized full-text analysis set.
    abstracts = [link.paper for link in links if isinstance(link.paper.abstract, str) and link.paper.abstract.strip()]
    if not abstracts:
        out.append("No saved abstracts are available for the included papers.")
    else:
        out.append("Saved abstracts are preliminary metadata only: they have no page citations and do not enter the full-text claim or gap gates.")
        for paper in abstracts:
            out.append(f"- {_line(paper.title)} ({'OpenAlex' if paper.openalex_id else 'arXiv' if paper.arxiv_id else 'saved source'}): {_line(paper.abstract)}")

    out.extend(["", "## Evidence-linked claims", ""])
    if not claims:
        out.append("No saved source-grounded claims are available. Claim extraction may not have been run, may have abstained, or may have failed structural validation.")
    contradictions = []
    for claim in claims:
        review = current_human_review(claim)
        automated = automated_assessments.get(claim.id)
        status = claim.verification_result.semantic_status.value if review else "unverified"
        out.extend([f"### {_line(claim.paper.title)} — {_line(claim.claim_type.value)}",
                    _line(claim.claim_text),
                    f"- Scientific support: {status}",
                    f"- Automated semantic assessment: {_line(automated.assessment_status.value if automated else 'not assessed')} (not human review)",
                    f"- Automated uncertainty: {_line(automated.uncertainty if automated else 'No automated assessment.')} ",
                    f"- Human review: {_line(review.get('reviewer') if review else None)}",
                    f"- Review rationale: {_line(review.get('rationale') if review else 'No current human review.')}",
                    f"- Uncertainty: {_line(claim.uncertainty_or_missing_information)}"])
        for evidence in sorted(claim.evidence_links, key=lambda item: item.id):
            out.extend([f"> {_line(evidence.quotation_text)}",
                        f"> PDF page {evidence.evidence_chunk.page_number}; chunk {evidence.evidence_chunk_id}; offsets {evidence.quote_start_offset}–{evidence.quote_end_offset}; literal/source-location checks: {evidence.quotation_status.value}/{evidence.source_location_status.value}"])
        if status == "contradicted":
            contradictions.append(claim)

    out.extend(["", "## Provisional research gaps", ""])
    if not gaps and not automated_gaps:
        gap_stage = workflow["stages"]["gaps"]
        out.append(f"No candidate research gaps were saved. Gap analysis status: {gap_stage['label']}. {gap_stage['detail']}")
    elif not gaps:
        out.append("No human-reviewed gap candidates are saved; automated candidates below remain provisional.")
    for gap in gaps:
        out.extend([f"### {_line(gap.statement)}", f"- Category: {_line(gap.category)}", f"- Validation status: {_line(gap.validation_status)}", f"- Explanation: {_line(gap.explanation)}", f"- Counterevidence: {_line(gap.counterevidence)}", f"- Uncertainty: {_line(gap.uncertainty)}"])
        for reference in sorted(gap.references, key=lambda item: (item.role, item.paper_id, item.claim_id, item.claim_evidence_id)):
            out.extend(_reference_report_line(session, reference))
    for gap in automated_gaps:
        novelty = session.scalar(select(NoveltyChallenge).where(NoveltyChallenge.gap_id == gap.id).order_by(NoveltyChallenge.searched_at.desc()).limit(1))
        out.extend([f"### {_line(gap.statement)}", "- Validation status: Provisional — Not globally validated.",
                    f"- Automated rationale: {_line(gap.rationale)}", f"- Uncertainty: {_line(gap.uncertainty)}"])
        if novelty is None:
            out.append("- Novelty challenge: Not run. This does not imply absence of prior work.")
        else:
            out.extend([f"- Novelty challenge: {_line(novelty.outcome.replace('_', ' '))} ({_line(novelty.search_status)} bounded metadata search; not human-verified).",
                        f"- Novelty-search limitation: {_line(novelty.limitation)}"])
        for reference in sorted(gap.references, key=lambda item: (item.role, item.paper_id, item.claim_id)):
            out.extend(_reference_report_line(session, reference))

    out.extend(["", "## Conflicting evidence", ""])
    if not contradictions:
        out.append("No current human-reviewed contradicted claims are saved for this job.")
    else:
        for claim in contradictions:
            out.append(f"- {_line(claim.paper.title)}: {_line(claim.claim_text)}")
    out.extend(["", "## Limitations and validation status", "", "- Literal quotation/source-location checks are distinct from automated semantic assessment.", "- Automated assessments are not human review or independent scientific proof.", "- Provisional gaps do not establish global novelty or absence of prior work.", "- This report is generated solely from stored job records; it does not add findings or infer missing evidence.", ""])
    return "\n".join(out)


# ----------------------------------------------------------------------------------------------------------------
# PDF report: a readable briefing assembled only from persisted records. Nothing below generates research content;
# every sentence is a fixed template filled with saved values, counts and recorded types.

HEADER_TEXT = "BLINDSPOT  ·  EVIDENCE-GROUNDED RESEARCH"
APPENDIX_HEADING = "Appendix A: Detailed evidence"
SCREENING_HEADING = "Appendix B: Discovery screening records"
PROVISIONAL_LABEL = "PROVISIONAL — NOT GLOBALLY VALIDATED"
NOT_ESTABLISHED = "Not established by the saved evidence."
_SUITABILITY = re.compile(r"Topical suitability:\s*([a-z][a-z -]{1,30}?)\s*\.", re.IGNORECASE)
_THEMES = [  # (recorded type, section title, singular, plural)
    (ClaimType.RESULT, "Reported results", "reported result", "reported results"),
    (ClaimType.METHODOLOGY, "Methods", "method statement", "method statements"),
    (ClaimType.DATASET, "Datasets and experimental setup", "dataset description", "dataset descriptions"),
    (ClaimType.CONTRIBUTION, "Stated contributions", "stated contribution", "stated contributions"),
    (ClaimType.OBJECTIVE, "Research objectives", "research objective", "research objectives"),
    (ClaimType.RESEARCH_PROBLEM, "Research problems", "research problem", "research problems"),
    (ClaimType.LIMITATION, "Stated limitations", "stated limitation", "stated limitations"),
    (ClaimType.EXPLICIT_GAP, "Gaps stated by the authors", "author-stated gap", "author-stated gaps"),
    (ClaimType.FUTURE_DIRECTION, "Stated future work", "stated future-work direction", "stated future-work directions"),
    (None, "Findings without a recorded type", "finding without a recorded type", "findings without a recorded type"),
]
_THEME = {key: (title, one, many) for key, title, one, many in _THEMES}
_NUMBERS = "zero one two three four five six seven eight nine ten".split()
_TOPIC_STOP = frozenset("a an and as at by for from in into of on or the to under using via with within based toward towards versus vs".split())


def _count(n: int, one: str, many: str) -> str:
    return f"{_NUMBERS[n] if 0 <= n < len(_NUMBERS) else n} {one if n == 1 else many}"


def _sentence_list(items: list[str], conjunction: str = "and") -> str:
    items = [item for item in items if item]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {conjunction} " + items[-1] if items else ""


def _cap(value: str) -> str:
    """Capitalise the first letter only (str.capitalize would lowercase names such as LoRA)."""
    return value[:1].upper() + value[1:]


_SOURCE_NAMES = {"openalex": "OpenAlex", "arxiv": "arXiv", "semantic_scholar": "Semantic Scholar", "crossref": "Crossref"}


def _status(value) -> str:
    return str(getattr(value, "value", value) or "not assessed").replace("_", " ")


def _alnum(value: str) -> str:
    return re.sub(r"[^0-9a-z]", "", unicodedata.normalize("NFKC", value or "").casefold())


@dataclass
class _Finding:
    claim: ExtractedClaim
    label: str
    kind: ClaimType | None  # None when the extraction contract did not record a reliable type
    evidence: list
    assessment: AutomatedSemanticAssessment | None
    human: dict | None

    @property
    def text(self) -> str:
        return _line(self.claim.claim_text)

    @property
    def verbatim(self) -> bool:
        """The finding repeats its cited passage word for word (compared on letters and digits only)."""
        target = _alnum(self.claim.claim_text)
        return bool(target) and any(target in _alnum(item.quotation_text) for item in self.evidence)

    @property
    def pages(self) -> str:
        pages = sorted({item.evidence_chunk.page_number for item in self.evidence})
        return ("PDF page " if len(pages) == 1 else "PDF pages ") + ", ".join(map(str, pages)) if pages else "no page recorded"

    def citation(self) -> str:
        parts = [self.label, self.pages, f"Automated check: {_status(self.assessment.assessment_status if self.assessment else None)}"]
        if self.human:
            parts.append(f"Human review: {_status(self.claim.verification_result.semantic_status)}")
        if self.verbatim:
            parts.append("Matches the source passage word for word")
        return "  ·  ".join(parts)


def _paper_labels(links: list[ResearchJobPaper]) -> dict[str, str]:
    """Short author-year labels, so paper titles are not repeated before every sentence."""
    base = {}
    for link in links:
        names = [(item.get("name") if isinstance(item, dict) else str(item)) for item in (link.paper.authors or [])]
        names = [name.strip() for name in names if name and name.strip()]
        year = link.paper.publication_year or "n.d."
        if names:
            base[link.paper_id] = (f"{names[0].split()[-1]}{' et al.' if len(names) > 1 else ''}", str(year))
        else:
            words = _line(link.paper.title).split()
            base[link.paper_id] = (" ".join(words[:4]) + ("…" if len(words) > 4 else ""), str(year))
    labels, seen = {}, {}
    for paper_id, key in base.items():
        seen.setdefault(key, []).append(paper_id)
    for key, ids in seen.items():
        for index, paper_id in enumerate(ids):
            suffix = "abcdefghijklmnopqrstuvwxyz"[index] if len(ids) > 1 else ""
            labels[paper_id] = f"{key[0]} ({key[1]}{suffix})"
    return labels


def _topic_terms(topic: str) -> list[str]:
    seen, out = set(), []
    for raw in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]*", topic or ""):
        word = raw.strip("-")
        if len(word) < 3 or word.casefold() in _TOPIC_STOP or word.casefold() in seen:
            continue
        seen.add(word.casefold()); out.append(word)
    return out


def _term_pattern(term: str) -> re.Pattern:
    """Whole-word, case-insensitive match that tolerates hyphen/space variants and a plural ending."""
    parts = [p for p in re.split(r"-+", term.casefold()) if p]
    if len(parts[-1]) > 4 and parts[-1].endswith("s"):
        parts[-1] = parts[-1][:-1]
    body = r"[\s\-]*".join(re.escape(p) for p in parts)
    return re.compile(rf"(?<![a-z0-9]){body}(?:s|es)?(?![a-z0-9])")


def _paper_text(session: Session, paper: Paper) -> str:
    chunks = session.scalars(select(EvidenceChunk.text).join(SourceDocument).where(SourceDocument.paper_id == paper.id)).all()
    text = unicodedata.normalize("NFKC", " ".join([paper.title or "", paper.abstract or "", *chunks])).casefold()
    return " ".join(re.sub(r"-\s*\n\s*", "", text).split())  # rejoin words hyphenated across PDF lines


def _coverage(session: Session, topic: str, links: list[ResearchJobPaper], labels: dict) -> dict:
    """For each topic term: the analyzed papers whose saved title, abstract or full-text passages mention it."""
    texts = {link.paper_id: _paper_text(session, link.paper) for link in links}
    found = {term: [labels[pid] for pid, text in texts.items() if _term_pattern(term).search(text)] for term in _topic_terms(topic)}
    missing_per_paper = {link.paper_id: [term for term in found if not _term_pattern(term).search(texts[link.paper_id])] for link in links}
    return {"terms": found, "missing_all": [t for t, papers in found.items() if not papers] if links else [],
            "per_paper": missing_per_paper}


def _quoted(terms: list[str]) -> str:
    return _sentence_list([f"“{term}”" for term in terms])


def _type_summary(findings: list[_Finding]) -> str:
    parts = []
    for key, _title, one, many in _THEMES:
        n = sum(1 for item in findings if item.kind == key)
        if n:
            parts.append(_count(n, one, many))
    return _sentence_list(parts)


def _inclusion_reasons(session: Session, job_id: str, link: ResearchJobPaper) -> str:
    """Plain reasons built only from recorded data; nothing more specific than the records support."""
    reasons = []
    match = _SUITABILITY.search(link.decision_reason or "")
    if match:
        reasons.append(f"Discovery screening rated it {match.group(1).strip().lower()} to the research topic.")
    state = job_document_state(session, job_id, link.paper)
    if state.get("status") == "extracted" and state.get("chunk_count"):
        if str(state.get("source") or "").startswith("User-uploaded"):
            reasons.append(f"Full text came from a user-uploaded PDF (paper identity not independently verified) "
                           f"and was split into {_count(state['chunk_count'], 'page-linked passage', 'page-linked passages')}.")
        else:
            reasons.append(f"Full text was acquired and split into {_count(state['chunk_count'], 'page-linked passage', 'page-linked passages')}.")
    recovered = link.analysis_selected and "Not selected after topical suitability" in (link.decision_reason or "")
    if recovered:
        reasons.append("It was not in the original metadata shortlist, but was finalized for analysis after verified full-text recovery.")
    elif link.analysis_selected:
        reasons.append("Selected within the bounded analysis set.")
    else:
        reasons.append("Included in the analysis set derived from saved page-linked evidence.")
    return " ".join(reasons)


@dataclass
class _Gap:
    statement: str
    rationale: str
    counterevidence: str | None
    uncertainty: str
    validation: str
    supporting: list
    counter: list
    novelty: str | None = None


def _collect(session: Session, job_id: str) -> dict:
    workflow = project_job_state(session, job_id)
    job = session.get(ResearchJob, job_id)
    if job is None:
        raise ValueError("Research job not found.")
    selected = set(workflow["analysis_paper_ids"])
    links = session.scalars(select(ResearchJobPaper).where(
        ResearchJobPaper.research_job_id == job_id, ResearchJobPaper.paper_id.in_(selected)
    ).order_by(ResearchJobPaper.relevance_score.desc(), ResearchJobPaper.paper_id)).all()
    labels = _paper_labels(links)
    claims = session.scalars(select(ExtractedClaim).join(ModelRun).where(
        ModelRun.research_job_id == job_id, ModelRun.agent_role == AgentRole.CLAIM_EXTRACTION,
        ExtractedClaim.paper_id.in_(selected)).order_by(ExtractedClaim.paper_id, ExtractedClaim.created_at, ExtractedClaim.id)).all()
    assessments = {}
    for item in session.scalars(select(AutomatedSemanticAssessment).join(ExtractedClaim).join(ModelRun, ExtractedClaim.model_run_id == ModelRun.id).where(
            ModelRun.research_job_id == job_id).order_by(AutomatedSemanticAssessment.assessed_at.desc())).all():
        assessments.setdefault(item.claim_id, item)  # newest assessment per claim, as in the workspace

    def finding(claim) -> _Finding:
        reliable = claim.model_run is not None and type_is_reliable(claim.model_run)
        label = labels.get(claim.paper_id) or _line(claim.paper.title)
        return _Finding(claim, label, claim.claim_type if reliable else None,
                        sorted(claim.evidence_links, key=lambda item: (item.evidence_chunk.page_number, item.id)),
                        assessments.get(claim.id), current_human_review(claim))
    findings = [finding(claim) for claim in claims]
    by_claim = {item.claim.id: item for item in findings}

    def refs(references, counter: bool) -> list:
        out = []
        for reference in sorted(references, key=lambda r: (r.role, r.paper_id, r.claim_id)):
            if ("counter" in (reference.role or "")) != counter:
                continue
            item = by_claim.get(reference.claim_id)
            if item is None and reference.claim_id:
                claim = session.get(ExtractedClaim, reference.claim_id)
                item = finding(claim) if claim is not None else None
            if item is not None:
                out.append(item)
        return out
    gaps = []
    for gap in session.scalars(select(CandidateGap).where(CandidateGap.research_job_id == job_id).order_by(CandidateGap.created_at)).all():
        gaps.append(_Gap(_line(gap.statement), _line(gap.explanation), _line(gap.counterevidence), _line(gap.uncertainty),
                         f"Recorded validation status: {_status(gap.validation_status)}.", refs(gap.references, False), refs(gap.references, True)))
    for gap in session.scalars(select(AutomatedProvisionalGap).where(AutomatedProvisionalGap.research_job_id == job_id)
                               .order_by(AutomatedProvisionalGap.created_at)).all():
        novelty = session.scalar(select(NoveltyChallenge).where(NoveltyChallenge.gap_id == gap.id).order_by(NoveltyChallenge.searched_at.desc()).limit(1))
        novelty_note = ("No bounded novelty challenge was recorded; this does not imply absence of prior work." if novelty is None else
                        f"Bounded prior-work challenge: {novelty.outcome.replace('_', ' ')} ({novelty.search_status}); {novelty.limitation}")
        gaps.append(_Gap(_line(gap.statement), _line(gap.rationale), None, _line(gap.uncertainty),
                         "Provisional. Proposed automatically and not reviewed by a person; global novelty has not been validated.",
                         refs(gap.references, False), refs(gap.references, True), _line(novelty_note)))
    searches = session.scalars(select(SearchRun).where(SearchRun.research_job_id == job_id).order_by(SearchRun.created_at, SearchRun.id)).all()
    return {"job": job, "workflow": workflow, "links": links, "labels": labels, "findings": findings, "gaps": gaps,
            "searches": searches, "coverage": _coverage(session, job.topic, links, labels),
            "model_tags": sorted({claim.model_run.model_tag for claim in claims if claim.model_run is not None})}


def _search_summary(searches: list, discovered: int) -> str:
    if not searches:
        return f"{_cap(_count(discovered, 'candidate paper was', 'candidate papers were'))} recorded for this job; no search query is saved."
    sources = _sentence_list(sorted({_SOURCE_NAMES.get(run.source_name.casefold(), _line(run.source_name)) for run in searches}))
    retrieved = sum(run.retrieved_count for run in searches)
    return (f"Blindspot ran {_count(len(searches), 'search query', 'search queries')} against {sources}, which returned "
            f"{_count(retrieved, 'record', 'records')}; {_count(discovered, 'distinct candidate paper was', 'distinct candidate papers were')} kept.")


def _query_coverage(searches: list, terms: list[str]) -> str:
    if not searches or not terms:
        return ""
    parts = []
    for term in terms:
        hits = sum(1 for run in searches if _term_pattern(term).search(unicodedata.normalize("NFKC", run.query_text or "").casefold()))
        parts.append(f"{hits} of {len(searches)} recorded search queries contained “{term}”")
    return _cap(_sentence_list(parts)) + "."


def _gap_strength(gap: _Gap) -> tuple[list[str], bool]:
    """Evidence-strength bullets from recorded types and statuses, and whether the gap rests only on stated plans or limitations."""
    papers = sorted({item.label for item in gap.supporting})
    bullets = [f"It cites {_count(len(gap.supporting), 'supporting finding', 'supporting findings')} from "
               f"{_count(len(papers), 'paper', 'papers')}: {_sentence_list(papers)}." if gap.supporting
               else "No supporting finding is linked to this candidate in the saved records."]
    kinds = [item.kind for item in gap.supporting]
    plans_only = bool(kinds) and all(kind in {ClaimType.FUTURE_DIRECTION, ClaimType.LIMITATION} for kind in kinds)
    if any(kind is None for kind in kinds):
        bullets.append("Some supporting findings have no recorded type, so their nature (result, limitation or plan) cannot be stated.")
    elif plans_only:
        bullets.append("All supporting findings are statements of future work or limitations written by the authors, not experimental "
                       "results showing that the question is unanswered.")
    elif kinds:
        bullets.append(f"The supporting findings comprise {_type_summary(gap.supporting)}.")
    statuses = {}
    for item in gap.supporting:
        statuses[_status(item.assessment.assessment_status if item.assessment else None)] = statuses.get(
            _status(item.assessment.assessment_status if item.assessment else None), 0) + 1
    if statuses:
        bullets.append("Automated check of the cited passages: " + _sentence_list([f"{n} {status}" for status, n in statuses.items()])
                       + ". This confirms that each passage supports its finding as worded, not that the research question is open.")
    bullets.append("Counterevidence: " + (f"{_count(len(gap.counter), 'finding was', 'findings were')} recorded as counterevidence."
                   if gap.counter else "none was recorded."))
    bullets.append("Novelty: no targeted search for prior work answering this question is recorded.")
    return bullets, plans_only


def _research_blocks(data: dict, session: Session) -> list:
    job, workflow, links, findings, gaps, coverage = (data[k] for k in ("job", "workflow", "links", "findings", "gaps", "coverage"))
    funnel, labels = workflow["selection_funnel"], data["labels"]
    missing = coverage["missing_all"]
    present_all = [term for term, papers in coverage["terms"].items() if links and len(papers) == len(links)]
    n_papers = len(links)
    blocks: list = []

    # --- Research answer at a glance
    blocks += [L.Heading("Research at a glance"),
               L.Metrics([(funnel["discovered"], "Papers discovered"), (n_papers, "Papers analyzed"),
                          (len(findings), "Findings saved"), (len(gaps), "Candidate gaps")]),
               L.Heading("What did Blindspot investigate?", 2),
               L.Para(f"The research topic was “{_line(job.topic)}”. {_search_summary(data['searches'], funnel['discovered'])} "
                      f"Blindspot analyzed {_count(n_papers, 'paper', 'papers')} whose full text was available and verified:")]
    blocks.append(L.Bullets([f"{labels[link.paper_id]} — {_line(link.paper.title)}" for link in links] or ["No paper was analyzed."]))
    blocks += [L.Heading("What did the analyzed literature show?", 2)]
    if findings:
        source = "this paper" if n_papers == 1 else "these papers"
        tied = "It is tied to an exact passage." if len(findings) == 1 else "Each finding is tied to an exact passage."
        synthesis = (" The saved records contain no combined cross-paper conclusion, so this report presents the findings as each paper "
                     "states them." if n_papers > 1 else "")
        blocks.append(L.Para(f"Blindspot saved {_count(len(findings), 'finding', 'findings')} from {source}: {_type_summary(findings)}. "
                             f"{tied}{synthesis}"))
    else:
        blocks.append(L.Para("No source-grounded finding was saved for the analyzed papers."))
    if missing:
        blocks.append(L.Callout(f"None of the analyzed papers mentions {_quoted(missing)} in its saved full text. The findings come from "
                                f"broader work{(' on ' + _quoted(present_all)) if present_all else ''} and should not be read as evidence "
                                f"about {_quoted(missing)} specifically.", label="TOPIC COVERAGE"))
    blocks.append(L.Heading("Main takeaway", 2))
    if gaps:
        strength, plans_only = _gap_strength(gaps[0])
        basis = ("It rests on future-work or limitation statements by the authors, which show an intended direction rather than "
                 "a demonstrated gap." if plans_only else "Its evidence is described under Why was this gap proposed?")
        lead = (f"Blindspot proposes one provisional research question: “{gaps[0].statement}”" if len(gaps) == 1 else
                f"Blindspot proposes {_count(len(gaps), 'provisional research question', 'provisional research questions')}. The first: “{gaps[0].statement}”")
        blocks.append(L.Para(f"{lead} {basis}"))
    else:
        blocks.append(L.Para(f"No research-gap candidate was saved. {_line(workflow['stages']['gaps']['detail'])}"))
    blocks.append(L.Heading("What remains uncertain?", 2))
    uncertain = []
    if missing:
        uncertain.append(f"Topic fit: the analyzed papers do not address {_quoted(missing)}.")
    uncertain.append(f"Sample size: only {_count(n_papers, 'paper was', 'papers were')} analyzed, out of {funnel['discovered']} discovered. "
                     "This is not a systematic review.")
    if gaps:
        uncertain.append(f"Recorded uncertainty for the candidate: {gaps[0].uncertainty}")
    uncertain.append("Findings were extracted and checked by AI models. The checks are not human review, and global novelty was not validated.")
    blocks.append(L.Bullets(uncertain))

    # --- What did we learn? (saved findings grouped by recorded type)
    blocks += [L.Heading("What did we learn?")]
    if not findings:
        blocks.append(L.Para("No source-grounded finding was saved."))
    else:
        model = _sentence_list(data["model_tags"]) or "an AI model"
        blocks += [L.Para(f"The findings are grouped by the type recorded when they were extracted. Each one was extracted by {model} and "
                          "is tied to an exact passage in the paper. Full quotations and assessment rationales are in Appendix A."),
                   L.Callout("“Automated check: supported” means an AI model judged that the cited passage supports the finding as "
                             "worded. It is not human review and does not assess the quality of the study.", label="READING THE CHECKS",
                             tone="neutral", size=9.6)]
        for key, title, _one, _many in _THEMES:
            group = sorted((item for item in findings if item.kind == key), key=lambda item: (item.label, item.pages))
            if not group:
                continue
            blocks.append(L.Heading(title, 2))
            if key is None:
                blocks.append(L.Meta("These findings come from an extraction contract that did not record a reliable type."))
            for item in group:
                blocks += [L.Bullets([item.text]), L.Meta(item.citation(), indent=16)]
                if not item.verbatim:
                    for evidence in item.evidence:
                        blocks.append(L.Callout(_line(evidence.quotation_text), label=f"SOURCE EXCERPT · PDF PAGE {evidence.evidence_chunk.page_number}",
                                                tone="neutral", size=9.4))

    # A no-gap run is an abstention/eligibility outcome, not an unstated gap.
    blocks += [L.Heading("What research gap was proposed?" if gaps else "Why no provisional research gap was saved"),
               L.Para("A research-gap candidate is a question proposed from supported findings in the analyzed papers. "
                      "It is a lead for further reading, not a confirmed gap in the literature.")]
    if not gaps:
        blocks.append(L.Para(f"No candidate was saved. {_line(workflow['stages']['gaps']['detail'])}"))
    for number, gap in enumerate(gaps, start=1):
        if len(gaps) > 1:
            blocks.append(L.Heading(f"Candidate {number}", 2))
        blocks += [L.Badge(PROVISIONAL_LABEL), L.Callout(gap.statement, label="RESEARCH QUESTION", size=11.4),
                   L.Heading("Supporting studies", 3)]
        for item in gap.supporting:
            kind = f"recorded as a {_THEME[item.kind][1]}" if item.kind else "type not recorded"
            blocks += [L.Para(f"{item.label} ({kind}): {item.text}", after=2), L.Meta(item.citation())]
            if not item.verbatim:
                for evidence in item.evidence:
                    blocks.append(L.Callout(_line(evidence.quotation_text), label=f"SOURCE EXCERPT · PDF PAGE {evidence.evidence_chunk.page_number}",
                                            tone="neutral", size=9.6))
        if not gap.supporting:
            blocks.append(L.Para("No supporting finding is linked to this candidate in the saved records."))
        supporting_papers = {item.claim.paper_id for item in gap.supporting}
        others = sum(1 for item in findings if item.claim.paper_id in supporting_papers and item not in gap.supporting)
        rows = [["What remains unknown", gap.uncertainty],
                ["Counterevidence", gap.counterevidence or ("; ".join(item.text for item in gap.counter) if gap.counter else
                 "None recorded. The candidate was proposed from the saved findings of the analyzed papers; no separate search for "
                 "contradicting literature was run.")],
                ["Prior-work challenge", gap.novelty or "Not recorded."],
                ["Related findings", f"{_cap(_count(others, 'other saved finding', 'other saved findings'))} from the supporting papers "
                 "appear under What did we learn?" if gap.supporting else NOT_ESTABLISHED],
                ["Why it may matter", NOT_ESTABLISHED],
                ["Validation status", gap.validation]]
        blocks.append(L.Table(["Aspect", "Recorded information"], rows, [0.25, 0.75], size=9.0))

    # No saved candidate means there is no proposed gap to explain.
    blocks += [L.Heading("Why was this gap proposed?" if gaps else "How gap eligibility was evaluated")]
    for number, gap in enumerate(gaps, start=1):
        if len(gaps) > 1:
            blocks.append(L.Heading(f"Candidate {number}", 2))
        strength, plans_only = _gap_strength(gap)
        blocks += [L.Para(f"Recorded rationale: {gap.rationale}"), L.Heading("How strong is the evidence?", 3), L.Bullets(strength)]
        if plans_only:
            blocks.append(L.Callout("A stated plan for future work shows that the authors intended to study a question when they wrote "
                                    "the paper. It does not show that the question is still unanswered in the wider literature.",
                                    label="FUTURE WORK IS NOT A CONFIRMED GAP", tone="neutral", size=9.8))
    eligible, prepared = funnel["eligible_for_full_text"], funnel["successfully_prepared"]
    links_total = sum(len(item.evidence) for item in findings)
    valid = sum(1 for item in findings for evidence in item.evidence if _status(evidence.quotation_status) == "valid")
    statuses = {}
    for item in findings:
        key = _status(item.assessment.assessment_status if item.assessment else None)
        statuses[key] = statuses.get(key, 0) + 1
    gap_stage = workflow["stages"]["gaps"]
    blocks += [L.Heading("How Blindspot reached it", 2),
               L.Para("These are the steps recorded for this job. No other reasoning is stored, and none is reconstructed here."),
               L.Bullets([
                   f"Papers were discovered. {_search_summary(data['searches'], funnel['discovered'])}",
                   f"Full texts were verified. {_cap(_count(eligible, 'candidate had', 'candidates had'))} a permitted full-text route, "
                   f"{_count(prepared, 'was', 'were')} prepared with page-linked passages, and {_count(funnel['finalized_for_analysis'], 'was', 'were')} "
                   "finalized for analysis.",
                   f"Source preparation recorded {_count(funnel.get('attempted_downloads', 0), 'download attempt', 'download attempts')} and "
                   f"{_count(funnel.get('remaining_unattempted_eligible', 0), 'policy-approved candidate', 'policy-approved candidates')} not attempted.",
                   f"Evidence passages were extracted: {_count(workflow['evidence_chunk_count'], 'page-linked passage', 'page-linked passages')} "
                   "from the finalized papers.",
                   f"Findings were checked against the cited text. {valid} of {links_total} cited quotations matched the source text exactly; "
                   "the automated semantic check rated " + (_sentence_list([f"{n} {s}" for s, n in statuses.items()]) or "no findings") + ".",
                   (f"Candidate gaps were proposed from supported findings: {_count(len(gaps), 'candidate was', 'candidates were')} saved. "
                    "A saved candidate must cite at least one supported limitation or future-work statement.") if gaps else
                   f"Gap analysis: {gap_stage['label']}. {_line(gap_stage['detail'])}",
                   "Targeted novelty validation was not performed."], numbered=True)]

    # --- What did each analyzed paper contribute?
    blocks += [L.Heading("What did each analyzed paper contribute?"),
               L.Para("The table summarises what the saved records establish about each paper. A cell the records cannot fill says so.")]
    rows = []
    for link in links:
        own = [item for item in findings if item.claim.paper_id == link.paper_id]
        limitations = [item.text for item in own if item.kind == ClaimType.LIMITATION]
        not_found = coverage["per_paper"].get(link.paper_id, [])
        rows.append([labels[link.paper_id], _line(link.paper.title), _cap(_type_summary(own) or "No saved finding") + ".",
                     "; ".join(limitations) if limitations else NOT_ESTABLISHED,
                     ", ".join(not_found) if not_found else "None; every topic term appears."])
    if rows:
        blocks.append(L.Table(["Paper", "Research focus (title)", "Saved findings", "Stated limitations", "Topic terms not found"],
                              rows, [0.15, 0.29, 0.19, 0.19, 0.18]))
    else:
        blocks.append(L.Para("No paper was analyzed."))
    if missing:
        blocks.append(L.Callout(f"The precise topic is not covered: no analyzed paper mentions {_quoted(missing)} in its saved title, abstract "
                                f"or full-text passages. {_query_coverage(data['searches'], missing)}", label="TOPIC COVERAGE"))

    # --- How reliable is this conclusion?
    absent = [many for key, _t, _one, many in _THEMES if key in {ClaimType.METHODOLOGY, ClaimType.DATASET, ClaimType.LIMITATION}
              and not any(item.kind == key for item in findings)]
    limits = [f"Small sample: {_count(n_papers, 'paper was', 'papers were')} analyzed out of {funnel['discovered']} discovered, so the "
              "report cannot represent the field."]
    if missing:
        limits.append(f"Topic coverage: no analyzed paper mentions {_quoted(missing)}, so the report says nothing specific about them.")
    if findings and absent:
        limits.append(f"Missing experimental detail: the saved findings include no {_sentence_list(absent, 'or')}.")
    limits += ["Counterevidence: no dedicated search for contradicting work was run.",
               "AI assessment: findings were extracted and checked by AI models. The checks compare each finding with its cited passage; "
               "they are not human review and do not judge study quality.",
               "Novelty: global novelty was not validated, and a small set of papers cannot show that a question is unanswered across the literature."]
    suggestions = []
    if missing:
        suggestions.append(f"Repeat the search with queries that keep {_quoted(missing)} together with the rest of the topic, so that papers "
                           "addressing the full question can be analyzed.")
    if gaps:
        suggestions.append("Run a targeted literature search for the candidate question before treating it as open.")
    if findings and ClaimType.LIMITATION not in {item.kind for item in findings}:
        suggestions.append("Read the limitations sections of the analyzed papers directly; none were captured as findings.")
    blocks += [L.Heading("How reliable is this conclusion?"), L.Bullets(limits)]
    if suggestions:
        blocks += [L.Heading("Editorial suggestions", 2),
                   L.Meta("These are fixed editorial suggestions based on the gaps in this report's coverage. They are not findings from "
                          "Blindspot's saved analysis."), L.Bullets(suggestions)]

    # --- References
    blocks.append(L.Heading("References"))
    for link in links:
        names = [(item.get("name") if isinstance(item, dict) else str(item)) for item in (link.paper.authors or [])]
        authors = ", ".join(name for name in names if name) or "Authors not provided"
        source = _doi_url(link.paper.doi) or link.paper.landing_page_url or "No DOI or source URL recorded."
        blocks.append(L.Para(f"[{labels[link.paper_id]}] {authors}. {_line(link.paper.title)}. {link.paper.publication_year or 'Year not provided'}. {source}",
                             size=9.4, after=6))
    if not links:
        blocks.append(L.Para("No analyzed papers."))

    # --- Appendix A: detailed evidence
    blocks += [L.PageBreak(), L.Heading(APPENDIX_HEADING),
               L.Para("The exact quotations below are reproduced from the stored records with their page references, literal-match and "
                      "source-location checks, and the full automated assessment.", size=9.6)]
    for link in links:
        own = [item for item in findings if item.claim.paper_id == link.paper_id]
        if not own:
            continue
        blocks.append(L.Heading(f"{labels[link.paper_id]} — {_line(link.paper.title)}", 2))
        for item in own:
            kind = _THEME[item.kind][1] if item.kind else "type not recorded"
            if not item.verbatim:
                blocks += [L.Para(f"Finding {item.claim.id[:8]} ({kind}): {item.text}", size=9.6, after=2)]
            for evidence in item.evidence:
                blocks.append(L.Callout(_line(evidence.quotation_text), tone="neutral", size=9.3,
                                        label=f"Finding {item.claim.id[:8]} · {kind} · exact quotation, PDF page {evidence.evidence_chunk.page_number} · "
                                              f"literal check: {_status(evidence.quotation_status)} · source location: {_status(evidence.source_location_status)}"))
            if item.assessment:
                detail = f"Automated assessment: {_status(item.assessment.assessment_status)}. Rationale: {_line(item.assessment.rationale)}"
                if item.assessment.uncertainty:
                    detail += f" Uncertainty: {_line(item.assessment.uncertainty)}"
                blocks.append(L.Meta(detail))
            else:
                blocks.append(L.Meta("Automated assessment: not assessed."))
            if item.human:
                blocks.append(L.Meta(f"Human review by {_line(item.human.get('reviewer'))}: {_status(item.claim.verification_result.semantic_status)}. "
                                     f"{_line(item.human.get('rationale'))}"))

    # --- Appendix B: screening records
    blocks += [L.Heading(SCREENING_HEADING),
               L.Meta("Technical ranking metadata recorded when candidates were screened during discovery, reproduced verbatim for audit. "
                      "It describes metadata-based screening only, not scientific quality.")]
    for link in links:
        score = f"{link.relevance_score:.3f}" if link.relevance_score is not None else "not recorded"
        blocks += [L.Heading(f"{labels[link.paper_id]} — {_line(link.paper.title)}", 3),
                   L.Meta(f"Why included: {_inclusion_reasons(session, job.id, link)}"),
                   L.Meta(f"Relevance score: {score}. Recorded screening note: {_line(link.decision_reason)}")]
    return blocks


def _limitations_blocks(data: dict, session: Session) -> list:
    """Research Limitations Report for a run that concluded without page-linked evidence. It states no findings or gaps."""
    job, workflow = data["job"], data["workflow"]
    links = session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id)
                            .order_by(ResearchJobPaper.relevance_score.desc(), ResearchJobPaper.paper_id)).all()
    funnel, stages, searches = workflow["selection_funnel"], workflow["stages"], data["searches"]
    abstracts = sum(1 for link in links if isinstance(link.paper.abstract, str) and link.paper.abstract.strip())
    blocks = [L.Heading("Research Limitations Report"),
              L.Badge("NO FINDINGS · NO RESEARCH GAP PROPOSED"),
              L.Para("This is a Research Limitations Report, not a research findings report. The research run reached a recorded "
                     "terminal outcome without any page-linked full-text evidence, so it contains no findings and proposes no research gap."),
              L.Meta(f"Recorded outcome: {_line(job.error_info)}"),
              L.Heading("What was searched"), L.Para(_search_summary(searches, funnel["discovered"]))]
    if searches:
        blocks.append(L.Table(["Source", "Query", "Requested", "Retrieved"],
                              [[_SOURCE_NAMES.get(run.source_name.casefold(), _line(run.source_name)), _line(run.query_text), str(run.requested_limit), str(run.retrieved_count)
                                + (f" (error: {_line(run.error_info)})" if run.error_info else "")] for run in searches],
                              [0.14, 0.56, 0.14, 0.16]))
    blocks += [L.Heading("Source material available"),
               L.Metrics([(funnel["discovered"], "Candidates discovered"), (funnel["eligible_for_full_text"], "Permitted full-text route"),
                          (funnel["successfully_prepared"], "Prepared with passages"), (funnel["finalized_for_analysis"], "Finalized")]),
               L.Meta(f"Recorded download attempts: {funnel.get('attempted_downloads', 0)}. "
                      f"Policy-approved candidates left unattempted: {funnel.get('remaining_unattempted_eligible', 0)}."),
               L.Para(f"{_cap(_count(abstracts, 'candidate has a saved abstract', 'candidates have saved abstracts'))}. Abstracts are "
                      "preliminary metadata without page citations and were not analyzed.")]
    if funnel.get("rejection_reasons"):
        blocks.append(L.Meta("Recorded exclusion categories: " + "; ".join(
            f"{count} {reason.replace('_', ' ')}" for reason, count in funnel["rejection_reasons"].items()) + "."))
    if links:
        rows = []
        for link in links:
            state = job_document_state(session, job.id, link.paper)
            rows.append([_line(link.paper.title), str(link.paper.publication_year or "n.d."), _line(state.get("message"))])
        blocks.append(L.Table(["Candidate paper", "Year", "Full-text status"], rows, [0.52, 0.09, 0.39]))
    blocks += [L.Heading("Why reliable findings could not be established"),
               L.Para("Blindspot extracts findings only from page-linked passages of permitted, validated full text. No paper with such "
                      "passages was finalized for analysis in this run."),
               L.Bullets([f"Preparation: {stages['preparation']['label']}. {_line(stages['preparation']['detail'])}",
                          f"Findings: {stages['findings']['label']}. {_line(stages['findings']['detail'])}"]),
               L.Heading("Why no research gap was identified"),
               L.Para("A research gap must be anchored in supported findings from at least two analyzed papers. With no analyzed papers and no "
                      "findings, no defensible gap can be stated. This does not show that no gap exists in the literature."),
               L.Meta(f"Research gaps: {stages['gaps']['label']}. {_line(stages['gaps']['detail'])}"),
               L.Heading("Coverage limitations"),
               L.Para("Coverage is bounded by the recorded searches, the configured candidate limit, legal full-text access and source "
                      "validation. Papers without a permitted full-text route were not read. A small or empty corpus cannot establish the "
                      "presence or absence of research gaps, or global novelty."),
               L.Heading("References")]
    for link in links:
        blocks.append(L.Para(f"{_line(link.paper.title)}. {link.paper.publication_year or 'Year not provided'}. "
                             f"{_doi_url(link.paper.doi) or link.paper.landing_page_url or 'No DOI or source URL recorded.'}", size=9.2, after=5))
    if not links:
        blocks.append(L.Para("No candidate papers were saved."))
    return blocks


def _report(session: Session, job_id: str) -> tuple[list, dict, str]:
    data = _collect(session, job_id)
    job, workflow = data["job"], data["workflow"]
    funnel, generated = workflow["selection_funnel"], datetime.now(timezone.utc).strftime("%d %B %Y")
    if workflow.get("report_kind") == LIMITATIONS_REPORT:
        cover = {"eyebrow": "BLINDSPOT RESEARCH LIMITATIONS REPORT", "title": _line(job.topic),
                 "subtitle": "Why this research run could not produce evidence-backed findings",
                 "lines": [f"Generated {generated}",
                           f"Scope: {_count(funnel['discovered'], 'candidate paper', 'candidate papers')} discovered; none finalized with page-linked full text",
                           "Contents: what was searched, what was available and why no findings or gaps are stated"],
                 "note": "This report contains no findings and proposes no research gap. A small or empty corpus cannot establish global novelty."}
        return _limitations_blocks(data, session), cover, "Research Limitations Report"
    cover = {"eyebrow": "BLINDSPOT RESEARCH REPORT", "title": _line(job.topic),
             "subtitle": "An evidence-grounded briefing built from saved research records",
             "lines": [f"Generated {generated}",
                       f"Scope: {_count(len(data['links']), 'paper', 'papers')} analyzed with verified full text, selected from "
                       f"{_count(funnel['discovered'], 'discovered candidate', 'discovered candidates')}",
                       f"Contents: {_count(len(data['findings']), 'finding', 'findings')} tied to exact source passages and "
                       f"{_count(len(data['gaps']), 'provisional research-gap candidate', 'provisional research-gap candidates')}"],
             "note": "Findings and gap candidates are provisional. Automated checks are not human review, and global novelty has not been validated."}
    return _research_blocks(data, session), cover, "Blindspot research report"


def build_pdf_report(session: Session, job_id: str) -> str:
    """The PDF report's text content (cover and body), for diagnostics."""
    blocks, cover, _label = _report(session, job_id)
    return "\n".join([cover["eyebrow"], cover["title"], cover["subtitle"], *cover["lines"], cover["note"], L.plain_text(blocks)])


def render_research_report_pdf(session: Session, job_id: str) -> bytes:
    """Render the saved records as a readable PDF without adding research content."""
    blocks, cover, label = _report(session, job_id)
    return L.render(blocks, header_text=HEADER_TEXT, footer_label=label, cover=cover)
