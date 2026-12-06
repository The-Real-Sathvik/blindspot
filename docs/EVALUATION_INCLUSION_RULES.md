# Evaluation inclusion rules and workspace curation

Two separate things are described here. They must not be mixed:

- **Scientific evaluation:** which saved jobs count in the paper, and how. These rules are fixed before any further
  analysis. They apply to the database, not to what the sidebar shows.
- **Workspace curation:** which jobs the sidebar lists by default. This is a display preference only. It never
  deletes, edits or re-labels a job, and it has no effect on any evaluation export.

The per-job classification comes from `backend/scripts/audit_jobs.py`. It is read-only, works on a database snapshot,
and writes `data/reports/job_audit/job_audit.csv` and `.md`.

## 1. Outcome classes (one per job, from stored records only)

| Class | Rule |
|---|---|
| Never started / empty | stored status `pending`, and no search, paper or model run ever recorded |
| Incomplete or interrupted | stored status `pending`/`processing` without a research report, or `completed` with no findings and no insufficient-evidence outcome |
| Failed | stored status `failed` or `retriable_error` |
| Completed with insufficient evidence | completed, with the recorded insufficient-full-text outcome |
| Completed with findings and gaps | findings saved, and the gap stage currently records `gap_found` |
| Completed with findings but no gap | findings saved, and the gap stage is `not_eligible`, `abstained`, `failed` or not run. The audit's reason column states which |

Additional flags:

- **pipeline:** `current` (V4 typed extraction), `legacy` (V1–V3) or `none`.
- **repeat:** a repeated topic name is **not** a duplicate. Every execution of a repeated topic is its own record,
  marked `repeat_topic_distinct_execution`. A record is marked `exact_redundant_record` only when it is provably empty
  (no search, paper or model run) **and** another job has the same normalised topic.
- **No-gap is never treated as failure.** A gap stage that *failed* (58d83312) is reported as a gap-stage failure.
  It is not reported as a no-gap finding, and its findings remain valid.
- **Manual-workflow jobs:** jobs from the older step-by-step workflow can have findings and a report while their
  stored status is still `pending` (6c8dc7b3). They are classified by their saved evidence, and the status mismatch is
  shown in the `status_note` column. The stored status itself is not changed.

## 2. Inclusion rules for the paper

1. **Totals include every saved job** (currently 32), including empty, failed, incomplete and development records. No
   job is removed from any dataset.
2. **Primary set:** completed jobs run with the current (V4) pipeline. Headline results come from this set:
   finding types, gap-stage outcomes and claim review.
3. **Secondary set:** completed legacy (V1–V3) jobs. Report them separately; never pool them with the primary set
   for type-based measures, because V3 types are a transport default, not a classification.
4. **Rates use honest denominators.**
   - Outcome rates (gap found, not eligible, abstained, failed) are computed over every executed job in the set,
     including abstentions and failures.
   - Incomplete and failed jobs appear in failure and completion rates.
5. **Excluded from outcome rates, but counted and listed in totals:**
   - never-started records (no execution)
   - development fixtures whose topic names a controlled development phase (1ee62113 is the only one)
6. **Repeats:** every execution is counted. When a topic-level analysis needs one run per topic, use the earliest
   completed run in the same pipeline version. This rule is fixed now, and the "best" run is never chosen after
   seeing the results.
7. **Gaps saved by older runs:** 4 of the 10 saved gaps are in jobs that the current eligibility gate marks
   `not_eligible`. Report them as a separate line. Do not count them as current-pipeline gaps.
8. **Hiding a job in the sidebar has no effect on any of the above.**

## 3. Workspace curation (sidebar)

- **Default "Active" list:** every job except records with no research activity. A record has no research activity
  when its stored status is `pending`, it is not running, and no search and no paper is recorded
  (`neverStarted()` in `frontend/src/workspace-filter.js`). The audit's `sidebar_default` column uses the same rule.
  A job you have just created stays in Active until its first search is recorded.
- **Manual archive:** the Archive button on a workspace hides it from Active. The archive is a list of job ids in this
  browser's `localStorage` (key `blindspot.archivedWorkspaces`). No database write and no migration is involved.
- **Archived view:** lists both kinds, with the reason. Any archived workspace can be opened. **Restore** returns a
  manually archived job to Active.
- **To restore everything:**
  - Press Restore on each item.
  - Or, in the browser console, run `localStorage.removeItem('blindspot.archivedWorkspaces')` and reload.
  - Automatically hidden records reappear on their own as soon as they gain any search or paper.
- Completed jobs, including valid no-gap outcomes, failed runs and repeated topics, are never hidden automatically.

The audit currently hides two records by default:

| Job | Topic | Reason |
|---|---|---|
| 9a09b190 | AI-based fake news detection on social media | Never started: no search, paper or model run. Provably redundant with three other jobs on the same topic. |
| 1ee62113 | Phase 4B.3B controlled development extraction: covid-dataset | Development fixture: no search or papers. Its two development extraction runs (V1, V2) are kept in the database. |

## 4. Is more current-version testing justified?

Yes, modestly. The current-pipeline evidence is narrow:

- 10 jobs in all: 6 found a gap, 2 abstained, 1 was not eligible and 1 had a failed gap stage.
- Nine are in machine learning or NLP. Four are about RAG, hallucination or faithfulness, two of them near-duplicate
  topics on RAG faithfulness and citation accuracy.
- Each job analyzed 1–4 papers.
- These topics were chosen during development, not in advance, so the gap rate on them may not generalise.

### Proposed topics, fixed before any run

The topics below are chosen now, before any result is seen. They cover several fields and include topics where
"no gap" or "insufficient evidence" is the correct outcome. Run each **once** with the current pipeline. Record every
outcome, including failures, and do not swap or re-run a topic because of its result. A re-run is allowed only for a
documented infrastructure failure, and both runs are kept. Each run uses paid Gemini inference, so each run needs
explicit consent first.

| # | Topic | Field | Expectation stated in advance |
|---|---|---|---|
| T1 | Federated learning for medical image segmentation | Medical imaging / ML | Abundant open-access literature; analyzable |
| T2 | Physics-informed neural networks for solving partial differential equations | Scientific computing | Abundant arXiv full text; analyzable |
| T3 | Satellite imagery and machine learning for crop yield prediction | Agriculture / remote sensing | Analyzable; outside NLP |
| T4 | Effect of daylight saving time transitions on road traffic accidents | Epidemiology | Mixed open access; "insufficient evidence" or "no gap" are legitimate outcomes |
| T5 | Average-case time complexity of quicksort | Algorithms (settled theory) | Well-established; the correct outcome is likely no gap. This tests whether gaps are invented |
| T6 | Code-switching in bilingual children's narrative writing | Linguistics / education | Social science; tests discovery and extraction outside computer science |

Report these runs as a separate, pre-registered set alongside the existing primary set. Do not merge them silently.
