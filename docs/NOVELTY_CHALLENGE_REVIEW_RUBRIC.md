# Novelty-challenge scientific review rubric

Review `data/reports/offline_scientific_evaluation/blinded_novelty_review_packet.json` before opening `novelty_review_system_key.json`. The packet contains only persisted metadata and any locally recoverable abstract; it does not establish a full-text novelty finding.

For each `novelty_case_id`, assess the candidate against the **specific proposed gap**, not its broad field.

| Field | Allowed labels | Standard |
|---|---|---|
| `prior_work_relevance` | `directly_relevant`, `partially_relevant`, `irrelevant`, `insufficient_information` | Does the candidate concern the same research task and constraints, rather than merely a broad field term such as RAG, graphs, reinforcement learning, or robotics? |
| `gap_coverage` | `addressed`, `partially_addressed`, `not_addressed`, `insufficient_information` | Does the retained evidence show the complete proposed research question was experimentally investigated? Title or abstract similarity alone normally cannot establish `addressed`. |
| `research_task_match` | `yes`, `partial`, `no`, `insufficient_information` | Compare the task/question specifically. |
| `intervention_or_method_match` | `yes`, `partial`, `no`, `insufficient_information` | Compare the proposed intervention, method, or limitation. |
| `evaluation_context_match` | `yes`, `partial`, `no`, `insufficient_information` | Compare dataset, evaluation setting, population, or operational context only when actually documented. |
| `experimental_coverage_evidence` | `documented`, `partial`, `not_documented`, `insufficient_information` | Distinguish an implemented/evaluated solution from a survey, proposal, or generic discussion. |

## Metadata states

- `abstract_complete_as_returned`: the exact abstract text returned by the source adapter was retained for this future screening record. This does not independently prove the source did not truncate it.
- `abstract_missing`: the source adapter returned no abstract.
- `abstract_empty`: the source adapter returned an empty or whitespace-only abstract.
- `abstract_truncated`: retained only when a source explicitly identifies truncation; otherwise `abstract_truncated` is unknown and remains null in provenance.
- `screening_evidence_not_retained`: a historical record predates evidence retention. It must not be reconstructed from a later search or from a similar local paper.

`missing_metadata_flags` must lower confidence, never be filled in from title similarity. A bounded novelty challenge can identify possible counterevidence but never proves a gap globally novel or solved.

## Current screening limitation

The persisted production heuristic labels a candidate `addressed` from multiple matched gap concepts plus intervention/evaluation wording in an abstract. It does **not** yet separately prove coverage of the precise task, intervention, and evaluation setting. The new retained evidence makes that limitation independently reviewable; it does not change the screening decision rule.
