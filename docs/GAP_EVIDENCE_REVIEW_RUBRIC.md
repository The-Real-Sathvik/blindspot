# Provisional-gap evidence review rubric

Use `data/reports/offline_scientific_evaluation/gap_evidence_review_packet.json` without opening `gap_evidence_system_key.json` until independent labels are complete. A candidate remains **Provisional — Not globally validated** regardless of any review label below.

For each stable `gap_case_id`, inspect every cited source excerpt and complete the empty `reviewer_labels` fields.

| Field | Allowed labels | Reviewer standard |
|---|---|---|
| `source_attribution` | `correct`, `partially_correct`, `incorrect`, `insufficient_information` | Does the quoted text occur in the named paper on the stated PDF page and support the stated finding attribution? |
| `cross_paper_comparability` | `comparable_same_question`, `related_not_directly_comparable`, `not_comparable`, `insufficient_information` | Do at least two papers address a sufficiently aligned task/question with documented method, dataset, or metric context? Generic vocabulary alone is not enough. |
| `limitation_or_future_anchor` | `valid`, `partial`, `invalid`, `not_applicable`, `insufficient_information` | Is a cited limitation or future direction actually stated, and is it not a conclusion/result misclassified as future work? |
| `logical_gap_support` | `supported`, `partially_supported`, `unsupported`, `insufficient_information` | Does the proposed research question follow from the cited findings and their uncertainty, without adding an unsupported premise? |
| `distinct_from_other_candidates` | `distinct`, `overlapping`, `duplicate`, `insufficient_information` | Is the candidate materially different from the other exported gap cases for the same topic? |
| `relevant_prior_work` | `clearly_relevant_prior_work`, `possibly_relevant_prior_work`, `irrelevant_prior_work`, `insufficient_information` | Does each novelty-challenge candidate address this specific gap? Metadata similarity alone is not full-text confirmation. |
| `overall_provisional_gap_support` | `well_supported_provisional`, `partially_supported`, `unsupported`, `insufficient_information` | Overall judgement. Use `insufficient_information` when saved records cannot establish the needed condition. |

## Reviewer safeguards

- Do not infer a missing quotation, page, dataset, metric, limitation, or prior experimental result.
- Treat `missing_evidence_flags` as missing, not as negative proof.
- `novelty_not_evaluated` means no saved bounded novelty challenge exists. It is different from a completed challenge whose outcome is `no_clear_match`; the latter is a limited search result, not proof of novelty.
- `comparability_not_recorded` means the historical gap run did not retain a comparability decision. `legacy_comparability_only` means a `comparability-v1` diagnostic was retained; it is not interchangeable with the current structured `comparability-v2` decision.
- Separate literal source attribution from semantic/logical support.
- The recorded comparability and automated assessments are Blindspot system outputs, not reviewer labels or ground truth.
- A bounded novelty challenge can only identify potential counterevidence; it never confirms worldwide novelty or that a gap is solved.
