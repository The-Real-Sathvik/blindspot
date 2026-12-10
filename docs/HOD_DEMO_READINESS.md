# HOD demo readiness and scientific reliability

## Confirmed topic-fidelity defect and correction

The topic *“Wastewater surveillance for forecasting influenza hospital admissions”* contains four required constraints: wastewater surveillance, influenza, hospital admissions, and forecasting. The previous generic fallback treated its terms as ranking hints rather than required constraints. A COVID-only wastewater forecasting paper could therefore become `confirmed_match` despite omitting influenza.

`discovery_quality.py` now treats those four concepts as required for this constrained topic family. Explicit COVID-19/SARS-CoV-2 text without affirmative influenza/flu evidence is a `confirmed_mismatch`; a candidate lacking an outcome constraint remains `uncertain`, not mismatched. Synonyms such as *flu*, *sewage monitoring*, *hospitalisation*, and *predicts* remain valid positive evidence. Existing saved jobs are unchanged.

## Read-only health check

```powershell
cd D:\Blindspot\backend
..\.venv\Scripts\python.exe scripts\demo_readiness_check.py
..\.venv\Scripts\python.exe scripts\demo_readiness_check.py --api-url http://127.0.0.1:8000
```

The JSON report marks every check `pass`, `warning`, or `fail` without printing secrets or calling a provider. It checks imports, SQLite integrity/revision/jobs, saved document paths, configuration presence, configured limits, frontend build output, and optionally an already-running `/api/health` endpoint. A `warning` does not become a pass by narration.

## Demonstration paths

### A. Live — only with separate explicit authorization

1. Enter a tightly scoped topic and grant cloud-research consent.
2. Show discovered candidates and the final source-verified analysis set; explain that accessible but off-topic papers are excluded.
3. Show evidence preparation and one source excerpt with paper and PDF-page provenance.
4. Show findings as source-grounded and automated-semantic-assessment status separately.
5. If two distinct, comparable papers have eligible findings, show a provisional gap and its evidence; otherwise show the factual abstention reason.
6. View/export the PDF. State that novelty screening is bounded and does not prove global novelty.

### B. Saved — recommended HOD path

Open job `7debf9fc-8108-4152-930b-c12549685650` (**RAG for Document preparation**). The job audit records it as a current-pipeline historical run with four finalized papers, 358 evidence passages, 15 findings, one provisional gap, and one saved novelty challenge. Present it as a historical/provisional result, not a validated scientific conclusion. Open the supporting quotations, comparability record, and novelty-evidence limitation before showing the report.

## Five-minute script

1. **0:00–0:30 — Scope.** “Blindspot is evidence-first: it can abstain when sources are unavailable or papers are not comparable.”
2. **0:30–1:20 — Discovery and selection.** Show the selected analysis papers; expand rejected/unavailable candidates only if asked.
3. **1:20–2:10 — Evidence.** Open one finding’s source excerpt. Point out paper title, PDF page, quotation, and validation status.
4. **2:10–3:00 — Findings.** Explain literal provenance versus automated semantic support; neither is human scientific proof.
5. **3:00–4:00 — Gap reasoning.** Show the two-paper/comparability requirement, provisional label, and uncertainty.
6. **4:00–4:40 — Novelty challenge.** Show that prior-work metadata screening is bounded and may be incomplete; never call a gap globally novel.
7. **4:40–5:00 — Report.** View/export the PDF and state the system’s limits and abstention behavior.

## Startup commands

```powershell
cd D:\Blindspot\backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In another PowerShell window:

```powershell
cd D:\Blindspot\frontend
npm.cmd run dev -- --host 127.0.0.1
```

Before the demo, build and run focused checks:

```powershell
cd D:\Blindspot\frontend
npm.cmd run build

cd D:\Blindspot
.venv\Scripts\python.exe -m pytest backend/tests/test_discovery_quality.py backend/tests/test_job_state.py backend/tests/test_report_integrity.py -q
```

## Known limits

- A one-paper final set must result in an honest no-gap/insufficient-cross-paper explanation.
- Automated semantic assessments and novelty outcomes are not independent human validation.
- Historical novelty candidates predating evidence retention cannot be reconstructed as though their original abstracts were saved.
- Browser rendering must be checked on the actual demo workstation; this document does not claim a screenshot or runtime check.
