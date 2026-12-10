# Phase 5A: offline scientific evaluation

`backend/scripts/build_offline_scientific_evaluation.py` creates a local, read-only evaluation package from a SQLite online-backup snapshot. It never starts a research job, calls Gemini, downloads a paper, or writes to the working database.

```powershell
cd D:\Blindspot\backend
..\.venv\Scripts\python.exe scripts\build_offline_scientific_evaluation.py
```

Outputs are gitignored under `data/reports/offline_scientific_evaluation/`:

- `evaluation_manifest.json` — stable claim and gap identifiers, source/page/offset provenance, pipeline version, subset, missing-data markers, and the metric ledger.
- `blinded_claim_annotation_packet.csv` — reviewer-facing finding evidence. It omits Blindspot's claim type, automated semantic judgement, topic-relevance classification, and provenance outcome.
- `claim_annotation_key.csv` — separate identity and system-label key; keep closed until reviewer labels are frozen.
- `blinded_gap_annotation_packet.csv` — independent review of provisional gaps.
- `offline_evaluation_report.md` — measured deterministic coverage/citation results and explicit `not yet measured` scientific-accuracy metrics.

## Evaluation subsets

- `development`: a document in the existing reference annotation development split. It must never be described as independent validation.
- `held_out`: a document in the existing held-out reference annotation split. It is retained as a label only; the builder does not send it to an LLM.
- `historical_observational`: all other saved records. These can be audited, but have no independent truth label merely because they were persisted.

The frozen sample is deterministic by case ID. It selects up to three **ordinary** source-grounded finding-evidence cases per job and additionally retains every flagged non-supported automated assessment, so difficult negatives are not silently omitted or allowed to displace ordinary cases. `evaluation_manifest.json` records eligible and selected ordinary/flagged counts separately; flagged cases are explicit oversampling, not part of the ordinary quota denominator. It validates unique case IDs and reports missing human labels as unavailable rather than estimating accuracy.

## What is and is not measured

The package can directly report finalized-analysis coverage, deterministic quotation/location validity, and stored provider-call counts. It does **not** infer semantic support, type correctness, topic relevance, informativeness, comparability, duplicate gaps, novelty-candidate relevance, or correct abstention. Those metrics are marked `not yet measured` until an independent reviewer completes the blinded packet. Automated Gemini assessments are system outputs, never ground truth.

Novelty challenge candidates remain metadata-screening evidence only; neither `addressed` nor `no_clear_match` establishes that a gap is globally resolved or novel.

## Gap-evidence missingness

The gap packet makes historical validation coverage explicit. `novelty_not_evaluated` means no novelty challenge record was saved; it is not emitted for a completed bounded search whose outcome was `no_clear_match`. `comparability_not_recorded` means the source gap run had no saved comparability payload. `legacy_comparability_only` means the record contains `comparability-v1`, which is retained for audit but is not current structured `comparability-v2` evidence. `gap_evidence_missing_summary.json` counts these flags deterministically across all exported cases.

## Novelty-challenge evaluation

The same builder exports `blinded_novelty_review_packet.json`, `novelty_review_system_key.json`, `novelty_evaluation_report.json`, and `novelty_failure_analysis.json`. The blind packet excludes Blindspot's screening outcome and rationale. When a local `Paper` can be matched by DOI, arXiv ID, or OpenAlex ID, it distinguishes a missing abstract from an empty abstract. Otherwise it reports that the metadata screen did not retain the abstract text, rather than inventing it. See `docs/NOVELTY_CHALLENGE_REVIEW_RUBRIC.md` for reviewer labels and limitations.
