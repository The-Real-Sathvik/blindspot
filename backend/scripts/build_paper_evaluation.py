"""Read-only evaluation package for the Blindspot research paper.

Build (default): snapshot the database (SQLite online backup), then write to data/reports/paper_evaluation/
  jobs_summary.csv          one row per research job: discovery, analysis set, findings, checks, gaps
  gap_references.csv        every saved provisional gap with each exact supporting reference
  claim_review_sheet.csv    BLIND sheet for human review of claims (no AI labels shown), exact PDF citations
  claim_review_key.csv      the AI labels and identifiers for the same rows (do not open while reviewing)
  gap_review_sheet.csv      saved gap candidates with sources and blank independent novelty-search fields
  results_table.md / .csv   measured values, each marked by evidence type, with missing results listed
No model calls, no network, no writes to the real database.

Score (after review): python scripts/build_paper_evaluation.py --score
  reads the filled claim_review_sheet.csv (and a second reviewer's copy, if given with --second) and the key,
  and prints human-vs-AI agreement, unsupported-claim rate, type accuracy and inter-rater agreement.

Run from backend/:  ..\\.venv\\Scripts\\python.exe scripts\\build_paper_evaluation.py
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import statistics
import sys
import warnings
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

warnings.filterwarnings("ignore")
BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
OUT = ROOT / "data" / "reports" / "paper_evaluation"
SNAPSHOT = ROOT / "data" / "trial" / "paper_evaluation_snapshot.db"
RETRIEVAL = ROOT / "data" / "reports" / "retrieval_eval"
ANNOTATION_STATUS = ROOT / "data" / "reports" / "phase_4b_3a_v2_annotation_review" / "review_status.json"

SUPPORT_LABELS = ["supported", "partially_supported", "not_supported", "contradicted"]
TYPE_LABELS = ["result", "methodology", "dataset", "limitation", "future_direction", "other"]
NOVELTY_LABELS = ["open", "partially_addressed", "already_addressed", "unclear"]


def snapshot(source: Path) -> Path:
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(SNAPSHOT)
    src.backup(dst)
    dst.close(); src.close()
    return SNAPSHOT


def _order(value: str) -> str:
    """Deterministic pseudo-random order (no RNG state): the SHA-256 of an identifier."""
    return hashlib.sha256(value.encode()).hexdigest()


def _write(path: Path, header: list[str], rows: list[list]) -> None:
    # UTF-8 with BOM so Excel on Windows shows Unicode quotations correctly.
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def _pct(n: int, d: int) -> str:
    return f"{n}/{d} ({100 * n / d:.1f}%)" if d else f"{n}/0 (n/a)"


def build(db_path: Path) -> None:
    from sqlalchemy import select
    from app.db.session import create_session_factory, create_sqlite_engine
    from app.models.research import (AutomatedProvisionalGap, AutomatedSemanticAssessment, CandidateGap, ExtractedClaim, ModelRun,
                                     ResearchJob, ResearchJobPaper, SearchRun, SourceDocument)
    from app.schemas.research import AgentRole, ClaimType
    from app.services.gap_rules import type_is_reliable
    from app.services.human_semantic_review import current_human_review
    from app.services.job_state import project
    from app.services.research_report import _coverage, _paper_labels

    OUT.mkdir(parents=True, exist_ok=True)
    copy = snapshot(db_path)
    factory = create_session_factory(create_sqlite_engine(f"sqlite:///{copy}"))
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with factory() as session:
        jobs = session.scalars(select(ResearchJob).order_by(ResearchJob.created_at)).all()
        job_rows, claims_all, gap_rows, gap_sheet = [], [], [], []
        totals = Counter()
        runtimes, tokens = {}, {}
        gap_stage_outcomes, kinds = Counter(), Counter()
        coverage_flags = []
        for job in jobs:
            workflow = project(session, job.id)
            selected = set(workflow["analysis_paper_ids"])
            kinds[workflow["report_kind"] or "blocked (409)"] += 1
            links = session.scalars(select(ResearchJobPaper).where(ResearchJobPaper.research_job_id == job.id,
                                                                   ResearchJobPaper.paper_id.in_(selected))).all()
            labels = _paper_labels(links)
            claims = session.scalars(select(ExtractedClaim).join(ModelRun).where(
                ModelRun.research_job_id == job.id, ModelRun.agent_role == AgentRole.CLAIM_EXTRACTION,
                ExtractedClaim.paper_id.in_(selected)).order_by(ExtractedClaim.created_at, ExtractedClaim.id)).all()
            latest = {}
            for item in session.scalars(select(AutomatedSemanticAssessment).join(ExtractedClaim).join(
                    ModelRun, ExtractedClaim.model_run_id == ModelRun.id).where(ModelRun.research_job_id == job.id)
                    .order_by(AutomatedSemanticAssessment.assessed_at.desc())).all():
                latest.setdefault(item.claim_id, item)
            runs = session.scalars(select(ModelRun).where(ModelRun.research_job_id == job.id)).all()
            extraction_runs = [r for r in runs if r.agent_role == AgentRole.CLAIM_EXTRACTION]
            accepted = sum(int((r.model_config or {}).get("accepted_lines") or 0) for r in extraction_runs)
            dropped = sum(int((r.model_config or {}).get("dropped_lines") or 0) for r in extraction_runs)
            outcomes = Counter((r.outcome_status.value if r.outcome_status else r.status.value) for r in extraction_runs)
            for run in runs:
                if run.runtime_seconds is not None and (run.model_config or {}).get("provider") == "gemini":
                    runtimes.setdefault(run.agent_role.value, []).append(run.runtime_seconds)
                diag = (run.model_config or {}).get("response_diagnostics") or {}
                if diag.get("total_tokens"):
                    tokens.setdefault(run.agent_role.value, []).append(int(diag["total_tokens"]))
            typed = [c for c in claims if c.model_run is not None and type_is_reliable(c.model_run)]
            type_counts = Counter(c.claim_type.value for c in typed)
            status_counts = Counter(latest[c.id].assessment_status.value if c.id in latest else "not_assessed" for c in claims)
            quote = Counter(e.quotation_status.value for c in claims for e in c.evidence_links)
            location = Counter(e.source_location_status.value for c in claims for e in c.evidence_links)
            human = sum(1 for c in claims if current_human_review(c))
            gaps = session.scalars(select(AutomatedProvisionalGap).where(AutomatedProvisionalGap.research_job_id == job.id)
                                   .order_by(AutomatedProvisionalGap.created_at)).all()
            human_gaps = session.scalars(select(CandidateGap).where(CandidateGap.research_job_id == job.id)).all()
            searches = session.scalars(select(SearchRun).where(SearchRun.research_job_id == job.id)).all()
            stage = workflow["stages"]["gaps"]["status"]
            if workflow["report_kind"] == "research":
                gap_stage_outcomes[stage] += 1
                if links:
                    coverage = _coverage(session, job.topic, links, labels)
                    coverage_flags.append((job.id[:8], coverage["missing_all"]))
            funnel = workflow["selection_funnel"]
            job_rows.append([job.id[:8], job.topic, job.status.value, workflow["report_kind"] or "blocked", len(searches),
                             funnel["discovered"], funnel["successfully_prepared"], funnel["finalized_for_analysis"], len(links),
                             workflow["evidence_chunk_count"], len(claims), len(typed), len(claims) - len(typed),
                             *(type_counts.get(t.value, 0) for t in (ClaimType.RESULT, ClaimType.METHODOLOGY, ClaimType.DATASET,
                                                                     ClaimType.LIMITATION, ClaimType.FUTURE_DIRECTION)),
                             sum(type_counts.get(t.value, 0) for t in (ClaimType.RESEARCH_PROBLEM, ClaimType.OBJECTIVE,
                                                                      ClaimType.EXPLICIT_GAP, ClaimType.CONTRIBUTION)),
                             *(status_counts.get(s, 0) for s in ("supported", "partially_supported", "contradicted",
                                                                 "insufficient_evidence", "not_assessed")),
                             quote.get("valid", 0), sum(quote.values()) - quote.get("valid", 0),
                             location.get("valid", 0), sum(location.values()) - location.get("valid", 0),
                             accepted, dropped, outcomes.get("claims_extracted", 0), outcomes.get("no_claims", 0),
                             sum(n for k, n in outcomes.items() if k not in {"claims_extracted", "no_claims"}),
                             human, len(gaps) + len(human_gaps), stage,
                             sum(1 for r in runs if (r.model_config or {}).get("provider") == "gemini")])
            if stage != "gap_found":
                totals.update(gaps_in_now_ineligible_jobs=len(gaps))
            totals.update(jobs=1, claims=len(claims), typed=len(typed), gaps=len(gaps), human_reviews=human,
                          accepted=accepted, dropped=dropped, quotes=sum(quote.values()), quotes_valid=quote.get("valid", 0),
                          locations_valid=location.get("valid", 0))
            totals.update({f"status:{k}": v for k, v in status_counts.items()})
            totals.update({f"type:{k}": v for k, v in type_counts.items()})
            if workflow["report_kind"] == "research":
                totals.update(ready_jobs=1, discovered=funnel["discovered"], analyzed=len(links))

            for claim in claims:
                link = next((l for l in links if l.paper_id == claim.paper_id), None)
                paper = claim.paper
                for evidence in sorted(claim.evidence_links, key=lambda e: e.id):
                    doc = session.get(SourceDocument, evidence.evidence_chunk.source_document_id)
                    assessment = latest.get(claim.id)
                    claims_all.append({
                        "claim_id": claim.id, "evidence_id": evidence.id, "job": job.id[:8], "topic": job.topic,
                        "paper": paper.title, "source": (f"https://doi.org/{paper.doi}" if paper.doi else paper.landing_page_url or ""),
                        "local_pdf": doc.local_path if doc else "", "page": evidence.evidence_chunk.page_number,
                        "claim": claim.claim_text, "quote": evidence.quotation_text,
                        "type": claim.claim_type.value, "type_reliable": "yes" if claim in typed else "no (V3 transport default)",
                        "contract": claim.model_run.prompt_template_version if claim.model_run else "",
                        "ai_status": assessment.assessment_status.value if assessment else "not_assessed",
                        "ai_rationale": assessment.rationale if assessment else "", "quotation_status": evidence.quotation_status.value,
                        "source_location_status": evidence.source_location_status.value, "label": labels.get(claim.paper_id, "")})

            for number, gap in enumerate(gaps, start=1):
                refs = sorted(gap.references, key=lambda r: (r.role, r.paper_id))
                rendered, types = [], []
                for index, ref in enumerate(refs, start=1):
                    claim = session.get(ExtractedClaim, ref.claim_id)
                    evidence = next((e for e in claim.evidence_links if e.id == ref.claim_evidence_id), None)
                    reliable = claim.model_run is not None and type_is_reliable(claim.model_run)
                    types.append(claim.claim_type.value if reliable else "untyped")
                    source = f"https://doi.org/{claim.paper.doi}" if claim.paper.doi else (claim.paper.landing_page_url or "")
                    page = evidence.evidence_chunk.page_number if evidence else ""
                    quote_text = " ".join((evidence.quotation_text if evidence else "").split())
                    gap_rows.append([f"{job.id[:8]}-G{number}", job.id[:8], job.topic, gap.statement, ref.role, index, claim.paper.title,
                                     source, page, types[-1], claim.claim_text, quote_text,
                                     latest[claim.id].assessment_status.value if claim.id in latest else "not_assessed"])
                    rendered.append(f"[{index}] {claim.paper.title} ({source or 'no DOI/URL'}), PDF p. {page}, recorded type "
                                    f"{types[-1]}: \"{quote_text}\"")
                gap_sheet.append([f"{job.id[:8]}-G{number}", job.id[:8], job.topic, gap.statement, gap.rationale, gap.uncertainty, stage,
                                  len({r.paper_id for r in refs}), ", ".join(types),
                                  "yes" if types and all(t in {"limitation", "future_direction"} for t in types) else "no",
                                  "\n".join(rendered), *[""] * 11])

    # --- jobs_summary.csv
    _write(OUT / "jobs_summary.csv",
           ["job", "topic", "stored_status", "report_kind", "search_queries", "candidates_discovered", "prepared_with_passages",
            "finalized_for_analysis", "analyzed_papers", "evidence_passages", "findings", "findings_typed_v4", "findings_untyped_v3",
            "type_result", "type_methodology", "type_dataset", "type_limitation", "type_future_direction", "type_other",
            "ai_supported", "ai_partially_supported", "ai_contradicted", "ai_insufficient_evidence", "ai_not_assessed",
            "quotes_literal_valid", "quotes_literal_invalid", "source_location_valid", "source_location_invalid",
            "v4_lines_accepted", "v4_lines_dropped", "extraction_runs_with_claims", "extraction_runs_abstained",
            "extraction_runs_failed", "human_reviewed_findings", "provisional_gaps", "gap_stage_status", "gemini_requests"], job_rows)

    # --- gap_references.csv (long format: one row per supporting reference)
    _write(OUT / "gap_references.csv",
           ["gap_id", "job", "topic", "gap_statement", "role", "ref_no", "paper_title", "doi_or_url", "pdf_page", "recorded_type",
            "finding_text", "exact_quotation", "ai_assessment"], gap_rows)

    # --- claim review sheet (blind) and key
    claims_all.sort(key=lambda row: _order(row["evidence_id"]))
    core, per_job = set(), Counter()
    for row in claims_all:  # core sample: every non-supported finding plus up to 4 per job, deterministic order
        if row["ai_status"] != "supported" or per_job[row["job"]] < 4:
            core.add(row["evidence_id"]); per_job[row["job"]] += 1
    blind, key = [], []
    for number, row in enumerate(claims_all, start=1):
        review_id = f"C{number:03d}"
        blind.append([review_id, "yes" if row["evidence_id"] in core else "no", row["job"], row["topic"], row["paper"], row["source"],
                      row["local_pdf"], row["page"], row["claim"], " ".join(row["quote"].split()), "", "", "", "", "", "", ""])
        key.append([review_id, row["claim_id"], row["evidence_id"], row["contract"], row["type"], row["type_reliable"], row["ai_status"],
                    row["ai_rationale"], row["quotation_status"], row["source_location_status"]])
    _write(OUT / "claim_review_sheet.csv",
           ["review_id", "core_sample", "job", "topic", "paper_title", "doi_or_url", "local_pdf_path", "pdf_page", "finding_text",
            "exact_quotation", "R_quote_on_page (yes|no|page_differs)", f"R_support ({'|'.join(SUPPORT_LABELS)})",
            f"R_type ({'|'.join(TYPE_LABELS)})", "R_relevant_to_topic (yes|no)", "R_notes", "reviewer_id", "review_date"], blind)
    _write(OUT / "claim_review_key.csv",
           ["review_id", "claim_id", "claim_evidence_id", "extraction_contract", "recorded_type", "type_reliable", "ai_assessment",
            "ai_rationale", "literal_check", "source_location_check"], key)

    # --- gap review sheet
    _write(OUT / "gap_review_sheet.csv",
           ["gap_id", "job", "topic", "gap_statement", "recorded_rationale", "recorded_uncertainty", "current_gap_stage_status", "supporting_papers",
            "supporting_types", "rests_only_on_plans_or_limitations", "supporting_sources_exact",
            "R_well_formed_question (yes|no)", "R_follows_from_cited_evidence (yes|partly|no)", "R_specific_to_topic (yes|partly|no)",
            "S_search_date", "S_databases (e.g. Google Scholar; Semantic Scholar; OpenAlex)", "S_queries_used", "S_years_covered",
            "S_results_screened", "S_closest_prior_work (citations)", f"S_novelty_judgement ({'|'.join(NOVELTY_LABELS)})",
            "reviewer_id_and_notes"], gap_sheet)

    # --- results table
    retrieval = {}
    for name in ("annotation_labelled_ai", "annotation_labelled_ai_fresh"):
        path = RETRIEVAL / f"{name}.csv"
        if path.exists():
            from scripts.evaluate_evidence_retrieval import evaluate_labels  # noqa: E402  (local, read-only scorer)
            keyfile = json.loads((RETRIEVAL / "annotation_key.json").read_text(encoding="utf-8"))
            with path.open(encoding="utf-8-sig") as handle:
                reader = csv.reader(handle); next(reader)
                retrieval[name] = evaluate_labels([(r[0], r[4], r[5]) for r in reader if len(r) >= 6], keyfile)
    annotation = json.loads(ANNOTATION_STATUS.read_text(encoding="utf-8")) if ANNOTATION_STATUS.exists() else {"records": []}
    reviewed = sum(1 for r in annotation["records"] if r.get("decision") not in (None, "not_yet_reviewed"))
    t = totals
    statuses = {k.split(":", 1)[1]: v for k, v in t.items() if k.startswith("status:")}
    types = {k.split(":", 1)[1]: v for k, v in t.items() if k.startswith("type:")}
    plans_only = sum(1 for row in gap_sheet if row[9] == "yes")
    uncovered = [job for job, missing in coverage_flags if missing]
    rows = [
        ("Saved research jobs", str(t["jobs"]), "Directly measured", "research_jobs"),
        ("Jobs with a normal research report / limitations report / blocked (409)",
         f"{kinds.get('research', 0)} / {kinds.get('limitations', 0)} / {kinds.get('blocked (409)', 0)}", "Directly measured", "job_state.report_kind"),
        ("Candidate papers discovered (report-ready jobs)", f"{t['discovered']} across {t['ready_jobs']} jobs", "Directly measured", "research_job_papers"),
        ("Papers analyzed with verified full text (report-ready jobs)", _pct(t["analyzed"], t["discovered"]), "Directly measured", "analysis_selected"),
        ("Findings saved (analysis set, all jobs)", str(t["claims"]), "Directly measured", "extracted_claims"),
        ("Findings with a reliable recorded type (V4)", _pct(t["typed"], t["claims"]), "Directly measured", "prompt_template_version"),
        ("Type distribution of typed findings", ", ".join(f"{k} {v}" for k, v in sorted(types.items())), "AI-labelled (type assigned by Gemini)", "claim_type"),
        ("Saved quotations passing the literal (exact-match) check", _pct(t["quotes_valid"], t["quotes"]), "Directly measured (deterministic)",
         "claim_evidence.quotation_status; rejected quotes are never saved, so this is 100% by construction"),
        ("V4 candidate finding lines accepted vs dropped at extraction", f"{t['accepted']} accepted, {t['dropped']} dropped",
         "Directly measured (deterministic validation)", "model_runs.model_config"),
        ("Automated semantic assessment of findings",
         ", ".join(f"{k} {v}" for k, v in sorted(statuses.items())), "AI-labelled (Gemini judge)", "automated_semantic_assessments (latest)"),
        ("Provisional gaps saved", f"{t['gaps']} in {sum(1 for r in job_rows if r[34])} jobs; {t['gaps_in_now_ineligible_jobs']} of them "
         "were saved before the current eligibility gate, which now marks those jobs not_eligible", "Directly measured", "automated_provisional_gaps"),
        ("Gap-stage outcomes (report-ready jobs)", ", ".join(f"{k} {v}" for k, v in sorted(gap_stage_outcomes.items())), "Directly measured", "job_state stages"),
        ("Gaps whose supporting findings are only stated limitations or future work", _pct(plans_only, len(gap_sheet)),
         "Directly measured from AI-assigned types", "gap references + claim_type"),
        ("Report-ready jobs where a topic term appears in no analyzed paper", _pct(len(uncovered), len(coverage_flags)),
         "Heuristically estimated (lexical whole-word match)", "saved titles, abstracts, passages"),
        ("Gemini runtime per request, median seconds (by agent)",
         "; ".join(f"{k} {statistics.median(v):.1f} s (n={len(v)})" for k, v in sorted(runtimes.items())), "Directly measured", "model_runs.runtime_seconds"),
        ("Gemini total tokens per request, median (by agent)",
         "; ".join(f"{k} {statistics.median(v):.0f} (n={len(v)})" for k, v in sorted(tokens.items())), "Directly measured (provider-reported)", "response_diagnostics"),
    ]
    for name, result in retrieval.items():
        rows.append((f"Evidence retrieval vs first-page baseline: substantive-and-relevant share ({name})",
                     f"{result['arms']['baseline']['substantive_and_relevant_share']:.3f} -> {result['arms']['retrieval']['substantive_and_relevant_share']:.3f} "
                     f"(+{result['gain_pp']} pp); papers better/worse/tied {result['per_distinct_paper']['retrieval_better']}/"
                     f"{result['per_distinct_paper']['baseline_better']}/{result['per_distinct_paper']['tied']}",
                     "AI-labelled (blinded labels by an AI model, not a human)", f"data/reports/retrieval_eval/{name}.csv"))
    rows.append(("Retrieval cue/section metrics (page-1 selection 100% -> 18.8%)", "see retrieval_eval/summary.json",
                 "Heuristically estimated (same lexicons the scorer optimises; descriptive only)", "summary.json"))
    rows.append(("Findings with a saved human semantic review", _pct(t["human_reviews"], t["claims"]), "Independently human-verified", "verification_results"))
    rows.append(("Claim-extraction reference annotations human-approved", _pct(reviewed, len(annotation["records"])), "Independently human-verified",
                 "phase_4b_3a_v2_annotation_review/review_status.json"))
    missing = [
        "Human-judged claim support accuracy and AI-judge agreement (fill claim_review_sheet.csv, then --score)",
        "Unsupported-claim rate judged by humans",
        "Accuracy of AI-assigned finding types",
        "Human labels for the retrieval evaluation (annotation_blind.csv)",
        "Independent novelty search for each provisional gap (gap_review_sheet.csv)",
        "Inter-rater agreement (needs a second reviewer on the core sample)",
        "Controlled comparison with direct Gemini and Gemini-with-corpus (docs/COMPARISON_PROTOCOL.md)",
        "Ablation without evidence verification",
        "Any comparison with ChatGPT or Claude",
        "Memory consumption (not recorded for cloud runs)",
    ]
    _write(OUT / "results_table.csv", ["measure", "value", "evidence_type", "source"], [list(r) for r in rows] +
           [[m, "MISSING", "Still missing", ""] for m in missing])
    md = [f"# Blindspot evaluation results table", "", f"Generated {generated} from a read-only snapshot of the database. "
          "Values are counts from saved records; no model was called.", "",
          "| Measure | Value | Evidence type | Source |", "|---|---|---|---|"]
    md += [f"| {m} | {v} | {e} | {s} |" for m, v, e, s in rows]
    md += [f"| {m} | **MISSING** | Still missing | |" for m in missing]
    md += ["", "Topic-coverage flags (report-ready jobs with a topic term absent from every analyzed paper): "
           + ("; ".join(f"{job}: {', '.join(m)}" for job, m in coverage_flags if m) or "none")]
    (OUT / "results_table.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} | jobs {t['jobs']} | findings {t['claims']} | review rows {len(blind)} (core {len(core)}) | gaps {len(gap_sheet)}")


def _kappa(a: list[str], b: list[str]) -> float | None:
    pairs = [(x, y) for x, y in zip(a, b) if x and y]
    if not pairs:
        return None
    n = len(pairs)
    observed = sum(x == y for x, y in pairs) / n
    ca, cb = Counter(x for x, _ in pairs), Counter(y for _, y in pairs)
    expected = sum(ca[k] * cb.get(k, 0) for k in ca) / (n * n)
    return None if expected == 1 else round((observed - expected) / (1 - expected), 3)


def _read(path: Path) -> dict:
    with path.open(encoding="utf-8-sig") as handle:
        return {row["review_id"]: row for row in csv.DictReader(handle)}


def score(sheet: Path, second: Path | None) -> None:
    rows, key = _read(sheet), _read(OUT / "claim_review_key.csv")
    col = lambda row, prefix: next((v.strip().lower() for k, v in row.items() if k.startswith(prefix)), "")
    done = {rid: row for rid, row in rows.items() if col(row, "R_support")}
    bad = [rid for rid, row in done.items() if col(row, "R_support") not in SUPPORT_LABELS]
    if bad:
        raise SystemExit(f"Invalid R_support labels in: {', '.join(bad[:10])}")
    n = len(done)
    human = Counter(col(r, "R_support") for r in done.values())
    agree = sum(1 for rid, r in done.items() if col(r, "R_support") == key[rid]["ai_assessment"])
    ai_supported = [rid for rid in done if key[rid]["ai_assessment"] == "supported"]
    precision = sum(1 for rid in ai_supported if col(done[rid], "R_support") == "supported")
    quote_ok = sum(1 for r in done.values() if col(r, "R_quote_on_page") == "yes")
    typed = [rid for rid in done if key[rid]["type_reliable"] == "yes" and col(done[rid], "R_type")]
    type_ok = sum(1 for rid in typed if col(done[rid], "R_type") == key[rid]["recorded_type"])
    result = {"reviewed_rows": n,
              "human_support_labels": dict(human),
              "unsupported_claim_rate_(not_supported+contradicted)": _pct(human["not_supported"] + human["contradicted"], n),
              "quote_found_on_cited_page": _pct(quote_ok, n),
              "ai_judge_exact_agreement": _pct(agree, n),
              "ai_judge_kappa": _kappa([col(done[r], "R_support") for r in done], [key[r]["ai_assessment"] for r in done]),
              "precision_of_ai_supported": _pct(precision, len(ai_supported)),
              "recorded_type_accuracy_(V4 only)": _pct(type_ok, len(typed))}
    if second:
        other = _read(second)
        shared = [rid for rid in done if col(other.get(rid, {}), "R_support")]
        result["inter_rater_support_kappa"] = _kappa([col(done[r], "R_support") for r in shared], [col(other[r], "R_support") for r in shared])
        result["inter_rater_rows"] = len(shared)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=str(BACKEND / "blindspot.db"))
    parser.add_argument("--score", nargs="?", const=str(OUT / "claim_review_sheet.csv"), help="Score a filled claim_review_sheet.csv")
    parser.add_argument("--second", help="A second reviewer's filled copy, for inter-rater agreement")
    args = parser.parse_args()
    score(Path(args.score), Path(args.second) if args.second else None) if args.score else build(Path(args.db))
