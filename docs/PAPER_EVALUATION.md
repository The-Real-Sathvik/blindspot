# Paper evaluation package

`backend/scripts/build_paper_evaluation.py` builds the evaluation materials for the research paper. It is read-only:

- It copies the database with SQLite's online backup to `data/trial/paper_evaluation_snapshot.db` and reads only that copy.
- It calls no model and uses no network.
- It writes to `data/reports/paper_evaluation/`, which is git-ignored.

```powershell
cd D:\Blindspot\backend
..\.venv\Scripts\python.exe scripts\build_paper_evaluation.py            # build (re-runnable)
..\.venv\Scripts\python.exe scripts\build_paper_evaluation.py --score    # after reviewing
..\.venv\Scripts\python.exe scripts\build_paper_evaluation.py --score ..\data\reports\paper_evaluation\claim_review_sheet.csv --second D:\path\reviewer2.csv
```

Rebuilding overwrites the blank sheets. **Copy a sheet to a new name before filling it in**, and pass that copy to `--score`.

## Files

| File | Contents |
|---|---|
| `results_table.md` / `.csv` | Every reportable value, labelled with its evidence type, plus the list of missing results |
| `jobs_summary.csv` | One row per job: the discovery funnel, analysis set, findings by type, AI assessments, literal/location checks, V4 lines accepted and dropped, gaps |
| `gap_references.csv` | One row per gap reference: paper, DOI/URL, PDF page, recorded type, exact quotation |
| `claim_review_sheet.csv` | **Blind** sheet: finding, exact quotation, PDF page, local PDF path, and blank `R_` columns. The AI labels are deliberately absent |
| `claim_review_key.csv` | AI assessment, rationale, recorded type and database ids for each `review_id`. Do not open it while reviewing |
| `gap_review_sheet.csv` | Saved gap candidates with exact sources and blank fields for an independent novelty search (`S_` columns) |

## Claim review procedure (about 3–4 hours for the core sample)

1. Copy `claim_review_sheet.csv` to `claim_review_<yourname>.csv`. Review every row where `core_sample = yes`
   (53 rows). The core sample contains every finding the AI did not mark supported, plus up to 4 per job in a fixed
   SHA-256 order, so it is reproducible and not hand-picked.
2. For each row, open the PDF at `local_pdf_path` and go to `pdf_page`. Fill in:
   - `R_quote_on_page`: is the exact quotation on that page? (`yes`, `no` or `page_differs`)
   - `R_support`: does the quotation support the finding as worded?
     - `supported`: fully.
     - `partially_supported`: true, but overstated or missing a qualifier.
     - `not_supported`: the quote does not establish it.
     - `contradicted`: the paper says otherwise.
   - `R_type`: what kind of statement it is (`result`, `methodology`, `dataset`, `limitation`, `future_direction` or `other`).
   - `R_relevant_to_topic`: whether it is relevant to the job's topic.
   - `reviewer_id` and `review_date`.
3. Ideally a second person reviews at least the same 53 core rows independently. `--second` then reports Cohen's kappa.
4. Run `--score`. It prints the human support labels, the unsupported-claim rate, whether the quote is on the cited page,
   agreement with the AI judge (raw and kappa), the precision of AI "supported" labels, and type accuracy.

## Gap review procedure (about 30–45 minutes per gap)

For each row of `gap_review_sheet.csv`:

1. Judge the `R_` columns from the statement and the exact sources alone.
2. Run an independent search:
   - Use at least Google Scholar plus one of Semantic Scholar or OpenAlex.
   - Use 2–4 queries built from the gap question.
   - Screen at least the top 20 results per query.
   - Record the date, databases, queries, years covered and number screened.
3. Cite the closest prior work, and choose `open`, `partially_addressed`, `already_addressed` or `unclear`.

Note the `current_gap_stage_status` column: 4 of the 10 saved gaps come from older runs in jobs that the current
eligibility gate marks `not_eligible`. Report them separately, or exclude them, and say which you did.

## What the paper can report now

These values are directly measured from saved records. Report them as system behaviour on this corpus:

- Corpus and funnel: jobs, candidates discovered, papers analyzed (the share of discovered papers with verified full text).
- Findings counted by contract. Typed (V4) findings and their AI-assigned type distribution. State that the types are
  assigned by the model.
- Literal quotation check: 100% of saved quotations match the source exactly. Describe this as **an enforced
  property**: non-matching quotes are rejected before saving, so it is not an accuracy measurement. The V4
  accepted/dropped line counts show how often the guard fired.
- Gap-stage outcomes: gap found, not eligible, abstained, failed. Counts of saved gaps, and how many rest only on
  stated limitations or future work.
- Runtime and tokens per Gemini request (provider-reported).
- Design properties you can demonstrate rather than measure:
  - every finding carries a paper, page and exact quotation
  - unsupported findings are excluded from gap reasoning
  - reports are produced by deterministic templates with no LLM synthesis

These can be reported, labelled clearly:

- **AI-labelled.** The Gemini semantic-assessment distribution: the system's own judge, not ground truth.
- **AI-labelled.** The retrieval evaluation: +29.0 pp substantive-and-relevant share over a first-page baseline.
  The labels came from an AI model, which also implemented the retrieval method, so there is a conflict of interest.
  Describe it as preliminary until humans re-label `annotation_blind.csv`.
- **Heuristic.** The topic-term coverage flags, and the retrieval cue metrics (descriptive only).

## What needs further testing before it can be claimed

- Human-verified claim-support accuracy, the unsupported-claim rate, AI–human agreement and type accuracy
  (claim review sheet).
- Inter-rater reliability (needs a second reviewer).
- The novelty or validity of any proposed gap (gap review sheet). Even after review, a small corpus cannot
  establish global novelty: say "not found in our search on <date>", not "novel".
- Any comparison with direct Gemini or Gemini-with-corpus (`docs/COMPARISON_PROTOCOL.md`).
- Any comparison with ChatGPT or Claude. These have not been run at all.
- An ablation without the verification steps, and memory use.
