# Phase 5E: evidence-first scientific acceptance protocol

This is a frozen, **offline-prepared** protocol. It authorizes no network, provider, migration, or research-job action. The three topics and mode definitions are fixed in [`phase_5e_acceptance_manifest.json`](phase_5e_acceptance_manifest.json).

## Preflight status on 2026-12-08

| Check | Offline evidence | Status |
|---|---|---|
| Migration file | `backend/alembic/versions/20261208_0017_novelty_screening_evidence.py` exists and follows `20261207_0016`. | Code verified; database revision not verified offline. |
| Retained novelty columns | The migration adds `screening_evidence` and `screening_evidence_version`. | Not verified in the working database; do not run a new novelty challenge until migration status is checked. |
| Existing records | `data/reports/job_audit/job_audit.csv` lists preserved historical jobs; offline reports retain 10 gaps and one challenge. | Snapshot evidence only. |
| Git checkpoint | `3089dd5 feat: implement bounded multi-gap research discovery` is the current committed `HEAD` observed during preparation. | Verified; working tree has uncommitted Phase 5 work. |
| Python/dependencies | The sandbox's `.venv` launcher points to a missing Python 3.12 path. | Not ready in this sandbox; verify the real workstation interpreter before a run. |
| Current limits | `AutonomousAnalysisLimits` defaults to 3 papers / 1 gap / 8 requests / 4096 output tokens. | Code verified. |
| Active work | No listener on port 8000 was observed during preparation. | Point-in-time observation only; repeat immediately before live work. |

No preflight item is permission to repair, migrate, or restart anything automatically.

## Frozen topics and eligibility

The three topics are absent from the saved-job audit and exact repository-text audit performed when the manifest was frozen. This establishes only that they are not known saved/development topics in those records. Before any run, query the current database read-only for normalized-topic and documented development-run overlap; if a match is found, disqualify that topic and record the reason rather than substituting another topic silently.

Use exactly the critical concepts and exclusions listed in the manifest. A paper that is accessible but misses an essential constraint is not an analyzed paper. Full-text availability cannot override severe topic mismatch.

## Bounded modes

| Mode | Deep papers | Gap attempts | Request cap | Reserved output cap | Purpose |
|---|---:|---:|---:|---:|---|
| Default control | 3 | 1 | 8 | 4096 | First live scientific acceptance run. |
| Extended analysis | 5 | 3 | 13 | 6656 | Only after control behaviour is documented. |
| Stress acceptance | 8 | 5 | 21 | 10752 | Capacity/safety verification; sequential only. |

The request minima are `2 × analysis papers + gap attempts`: extraction plus assessment for each paper, then gap requests. The application must reject an under-provisioned plan before a provider call. Environment overrides are explicit opt-in; defaults must never change silently.

## Offline acceptance gate

Before requesting any live run, execute mocked tests that cover:

1. Critical-concept topic fidelity, ranking, legal source policy, bounded recovery, and no silent selected-paper substitution.
2. V4 literal quotation/page/offset provenance, finding-quality and finding-level topic-relevance gates.
3. Automated assessment isolation, structured comparability-v2, multi-gap deduplication, no-gap abstention, and resume checkpoints.
4. Shared request/output budget across extraction, assessment, and gaps; no retry/fallback beyond configured caps.
5. Novelty screening evidence retention, zero-candidate completed searches, historical null retention, and report/UI/API rendering.
6. Same finalized analysis-paper IDs in job state, Agent 1/2 inputs, and PDF report.

An offline failure blocks its corresponding live mode until a targeted, reviewed correction and regression test exist. Passing software tests are an **operational prerequisite**, not evidence of scientific accuracy.

## Future live protocol — requires explicit authorization

For one topic and one selected mode only:

1. Record UTC time, Git commit, migration revision, environment-independent mode values, and explicit cloud consent.
2. Confirm a fresh backend, no active job, provider quota/key availability without printing credentials, and the server-enforced budget.
3. Create exactly one job; record its ID before discovery. Do not alter the frozen topic after results appear.
4. Record candidate count, rejected-topic reasons, approved source URLs, acquisition attempts, terminal failures, prepared papers, and final analysis-paper IDs.
5. Record every extraction and assessment ModelRun: status, model/version, input/output tokens, latency, abstention/failure category, and accepted/rejected finding count.
6. Record comparability-v2 pairs and grounds. A noncomparable or one-paper result is an expected transparent abstention, not a failure to hide.
7. For each gap attempt, record references, duplicate handling, outcome, and retained novelty-screening evidence. Never call novelty screening again for a completed same-version record.
8. Download/view the PDF report and compare its selected papers, evidence counts, findings, gaps, uncertainty, and novelty wording to the API/job-state projection.
9. Freeze outputs, generate blinded claim/gap/novelty packets, and obtain independent scientific review before reporting accuracy.

Stop immediately on a provider-budget refusal, source identity/provenance mismatch, repeated terminal checkpoint, malformed model output, or unexpected migration/schema mismatch. Do not tune prompts or repeat the topic under this protocol.

## Acceptance criteria

### Operational pass

- Zero accepted findings have an invalid quotation, document/paper association, page, or offset.
- Agent 2 receives only source-valid, quality-eligible, directly relevant, adequately assessed findings from distinct finalized papers.
- No paper, claim, gap, or novelty candidate crosses job boundaries; no finalized analysis paper is silently omitted from the report.
- Resume yields no duplicate ModelRun, gap, novelty challenge, or source acquisition after a terminal outcome.
- Request/output use never exceeds the selected server budget.
- UI, API state, and PDF give the same selected-paper IDs and truthful incomplete/abstained/failure status.

### Scientific pass — not established by one run

- Independent reviewers confirm source attribution and semantic support on the frozen packets.
- At least two comparable papers support any proposed provisional gap; limitations/future-work anchors are actually stated.
- Independent reviewers judge no gap as globally novel; novelty challenges are described only as bounded metadata/full-text evidence with explicit limits.
- Relevant-candidate precision, gap-support labels, and abstention correctness are reported with numerator, denominator, reviewer source, and subset. Blank labels remain `not yet measured`.

## Failure classification and expected denominators

| Category | Record | Expected denominator |
|---|---|---|
| Source coverage | discovered candidates, acquisition outcomes, finalized papers | candidates discovered for the job |
| Citation validity | accepted claim-evidence links | accepted evidence links |
| Claim support/type/relevance | blinded, independently reviewed findings | completed reviewer labels only |
| Comparability | distinct finalized-paper pairs considered by v2 gate | eligible pair count |
| Provisional-gap support/duplicates | saved gaps reviewed independently | saved gaps for the job |
| Novelty relevance/coverage | persisted novelty candidates and reviewed labels | candidates with reviewer labels; separate per-gap attempted-search denominator |
| Abstention correctness | jobs independently assessed for enough evidence | independently labelled completed jobs |
| Resource safety | ModelRuns and persisted budget ledger | one selected acceptance job |

Use `not_yet_measured` whenever its independent-label denominator is zero. Do not turn an absent gap into a claim that no scientific gap exists.

## Readiness assessment

The code-level plan and server-limit definitions are ready for mocked verification. Live readiness is **blocked** until the workstation verifies Python/dependencies, current Alembic revision `20261208_0017`, retained screening-evidence columns, no active job, and focused offline tests. This protocol intentionally does not authorize a live run.
