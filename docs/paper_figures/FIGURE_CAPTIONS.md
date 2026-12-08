# Blindspot paper figures: captions and sources

Figures for "Blindspot: A Multi-Agent AI Research Assistant for Evidence-Grounded
Research Gap Discovery". All figures are white-background, flat, single-accent
(orange `#E0782F`) and readable in grayscale.

| File | Format | Size |
|---|---|---|
| `fig1_system_architecture.svg` / `.png` | vector / PNG export | 900×700 viewBox; 3600×2800 px |
| `fig2_research_workflow.svg` / `.png` | vector / PNG export | 900×676 viewBox; 3600×2704 px |
| `fig3_website_screenshot.png` | real screenshot | 2960×2799 px (~413 dpi at 7.16 in) |
| `fig4_evidence_retrieval.svg` / `.png` | vector / PNG export | 560×384 viewBox; 2240×1536 px |

Fig. 1 and Fig. 2 are sized for a two-column (`figure*`) float, Fig. 4 for a
single column. Run `make_figures.py` again (from this folder, using the project
`.venv`) to regenerate the SVGs. The script checks every label against its box
and reports any overflow.

---

## Captions (IEEE style)

**Fig. 1.** System architecture of Blindspot. A FastAPI backend runs a
sequential, consent-gated pipeline. Candidate papers are discovered and ranked
through the OpenAlex API. Open-access PDFs are fetched only from approved hosts
(arXiv, PubMed Central, PLOS) and processed locally with PyMuPDF. Two Gemini
agents and a batched semantic assessment (highlighted) are the only cloud model
calls. The extraction agent proposes typed findings, and their quotation, page
and character offsets are checked locally against the source text. The
gap-proposal agent runs only after the finding-quality, eligibility and
comparability gates pass, and its cited references are re-validated. Records,
evidence and outcomes are stored in SQLite and shown in the web workspace and
report. Novelty validation is not implemented and is shown as future work
(dashed).

**Fig. 2.** Autonomous research workflow with abstention branches. Each
decision that fails ends in an explicitly recorded outcome rather than a silent
drop. A refused request runs nothing. A discovery failure is marked retriable.
With no verified full text, the run produces a Research Limitations report.
Insufficient evidence, non-comparable papers, an agent abstention, or an
unanchored or failed gap proposal all yield "no gap" with the reason recorded,
and the report is still produced. Highlighted steps issue Gemini requests. A
saved gap is always labelled provisional and not globally validated.

**Fig. 3.** Blindspot web workspace for a completed, saved research job
(unmodified screenshot; cropped only). (a) Stage tracker and typed findings,
with the evidence panel open for a limitation finding: the exact quotation,
its source paper, PDF page and an AI-assessed support label. (b) The research
gap card, showing the eligibility count (3 of 3 analyzed papers with a
qualifying supported finding; 2 required), the proposed gap with its rationale,
and the label "Provisional — Not globally validated".

**Fig. 4.** Evidence sentence selection: first-page baseline versus ranked
retrieval. The chart shows the share of selected sentences in each label
category: baseline n = 44, ranked retrieval n = 42, 86 sentences from 13
papers. The labels are AI-assigned (offline evaluation). These are
sentence-selection metrics only, not human-confirmed claim accuracy or
validated gap novelty. Paired sign test across papers on the primary metric:
p = 0.0703.

---

## Verified sources

All content was checked against the repository before drawing. Nothing in the
figures was invented.

**Fig. 1 and Fig. 2 (architecture and workflow)**

- `backend/app/main.py` covers these checks on `POST /api/jobs/{id}/run`:
  - Cloud consent is required; without it the endpoint returns HTTP 403.
  - The request budget is at most 8 requests and 4,096 output tokens; over budget returns HTTP 409.
  - A processing lock gives HTTP 409 if a job is already running.
- `backend/app/services/autonomous_research.py` defines the stage order:
  - discovery, then shortlist preparation;
  - bounded recovery (at most 3 replacement papers);
  - full-text topic screening, then V4 extraction (at most 3 papers, at most 5 lines each, or ABSTAIN);
  - batched semantic assessment, then the gap stage;
  - final report readiness. A run without verified full text still completes, with a limitations report.
- Discovery uses `OpenAlexSourceAdapter` through `QualityDiscoveryService`: at most 5 expanded queries and a shortlist of 3–5 papers.
  - arXiv is **not** a discovery source. It is one of the PDF hosts approved by `web_fulltext.approved_pdf_url` (arXiv, PMC, PLOS).
- `backend/app/services/automated_provisional_gaps.py` defines the gap-stage outcomes:
  - eligibility gives `insufficient_evidence` (no request sent);
  - `structured_comparability` gives `not_comparable` (recorded locally);
  - Agent 2 can produce `abstained`, `not_anchored` or `failed`;
  - otherwise reference resolution and re-validation run before persistence.
- `backend/app/services/novelty_challenge.py` is used only by its own test, and its docstring says "not a novelty validator". It is therefore drawn as future work.

**Fig. 3 (screenshot)**

- Captured from the real running app (Vite frontend and FastAPI backend, started temporarily and then stopped). The browser was headless Chrome with a throwaway profile, and only GET requests were made.
- The saved job is `db002bb6…`: "Evaluating Factual Faithfulness, Citation Accuracy, and Evidence Retrieval Quality in Retrieval-Augmented Generation Systems".
- No UI was mocked or edited. The two panels were cropped and placed side by side, and the labels (a)/(b) were added.
- No secrets, local paths or personal data are visible. The avatar letter is a hard-coded UI placeholder.

**Fig. 4 (chart values)**

- Source file: `data/reports/retrieval_eval/annotation_labelled_ai_fresh.csv`, scored with `backend/scripts/evaluate_evidence_retrieval.py` (`evaluate_labels`).
- Each plotted percentage is asserted against its count inside `make_figures.py`:

| Metric | Baseline | Ranked retrieval |
|---|---|---|
| Substantive + topic-relevant | 4/44 (9.1%) | 16/42 (38.1%) |
| Topic-relevant | 14/44 (31.8%) | 16/42 (38.1%) |
| Results sentences | 3/44 (6.8%) | 13/42 (31.0%) |
| Future-work sentences | 1/44 (2.3%) | 3/42 (7.1%) |
| Limitation sentences | 0/44 (0%) | 0/42 (0%) |

## Limitations to state in the paper

- **Fig. 4 labels are AI-assigned, not human-assigned.** They are not an
  independent ground truth. The scoring script itself notes that its
  automatic metrics are "NOT independent of the scorer". Human re-labelling is
  needed before any accuracy claim.
- **A second AI labelling disagrees in places.** It is in
  `annotation_labelled_ai.csv`. Ranked-retrieval topic relevance is 40.5% there
  (38.1% in the plotted file), results sentences are 28.6% (31.0%), and baseline
  future-work sentences are 0% (2.3%). Report which file was used.
- **The improvement is not statistically significant.** The sample is small
  (13 papers) and the sign test gives p = 0.0703, above 0.05.
- **No figure measures claim accuracy or gap novelty.** Human review of the
  30-claim sample (`claim_review_30.csv`) is still pending. A small corpus
  cannot establish global research novelty.
- **Fig. 3 shows one job and does not represent typical output quality.**
