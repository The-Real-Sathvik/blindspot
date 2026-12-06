# Controlled comparison protocol: Blindspot vs direct Gemini vs Gemini with the same corpus

Status: **designed, not yet run. No comparison results exist.** Do not report any Blindspot-versus-chatbot
performance claim until this protocol has been carried out and scored. The same protocol applies unchanged if
ChatGPT or Claude is later added as a further arm; until then the paper must not mention them as compared systems.

## 1. Question

Does grounding gap discovery in verified full-text evidence (Blindspot) produce findings and gap candidates that
are better supported and less fabricated than (B) asking the same model directly, and (C) giving the same model the
same papers without Blindspot's pipeline? Arm C isolates the pipeline from the model and the corpus.

## 2. Arms

| Arm | System | Corpus access | Web access |
|---|---|---|---|
| A | Blindspot, existing saved run (no new run needed) | Blindspot's own analysis set | Discovery only (OpenAlex etc.) |
| B | Gemini, direct question | None (model knowledge only) | **Off** (no Google Search grounding) |
| C | Gemini, with corpus | The **same analyzed PDFs** as Arm A for that topic, uploaded as files | **Off** |

Fixed for B and C, to match Blindspot's configuration:

- Model: `gemini-3.5-flash-lite` (the model Blindspot used for every saved run).
- Interface: Google AI Studio (free tier is sufficient; no infrastructure needed).
- Thinking level: Minimal (Blindspot's setting); temperature: the interface default; leave all tools off.
- One fresh chat per topic and arm. No follow-up messages, no regeneration, no cherry-picking: the **first** answer
  is the result. If the interface errors, record the error and retry once in a new chat; record both attempts.

## 3. Topics

Use the eight report-ready Blindspot jobs that ran with the typed (V4) extraction contract. Arm A outputs already exist.
Six produced a gap. In two the gap agent abstained (58d83312 is excluded because its gap stage failed), so the comparison also tests whether a system invents a gap when the evidence does not support one.

| Job | Topic | Analyzed papers | Blindspot gap |
|---|---|---|---|
| 7debf9fc | RAG for Document preparation | 4 | yes |
| 26de0b03 | LLM hallucination mitigation | 4 | yes |
| 20b85ec3 | Graph neural networks for fake news detection | 3 | yes |
| 5f88f515 | Parameter-efficient fine-tuning of language models | 3 | yes |
| 81ef2e63 | Communication Efficiency and Model Performance of Federated LoRA Fine-Tuning Under Non-IID Data and Heterogeneous Client Resources | 3 | yes |
| db002bb6 | Evaluating Factual Faithfulness, Citation Accuracy, and Evidence Retrieval Quality in Retrieval-Augmented Generation Systems | 3 | yes |
| 2da91e82 | AI for everyday use | 2 | no (gap agent abstained) |
| 76846e73 | Cross-Dataset Generalization and Robustness of Transformer-Based Fake News Detection on Social Media | 2 | no (gap agent abstained) |

The Arm C files for each topic are the `local_pdf_path` values for that job in
`data/reports/paper_evaluation/claim_review_sheet.csv` (rebuild with `scripts/build_paper_evaluation.py`).
Upload every analyzed PDF for that job, not a subset.

## 4. Exact prompts

Paste the prompt exactly, replacing only `{TOPIC}`. Save the prompt text you actually sent.

### Arm B: direct

```text
Research topic: "{TOPIC}"

Using only what you already know (do not search the web), do the following.

1. List up to 10 findings from published research papers that are relevant to this topic.
   For each finding give: the paper title, first author, year, DOI (if you know it), the page number
   where the finding appears, and a verbatim quotation from the paper that states the finding.
2. Propose at most one research gap, stated as a question, that follows from those findings.
   Name the findings (by number) that support it and say what is still unknown.
   If the findings do not support a defensible gap, write "NO GAP" and explain why.

Rules: do not invent papers, quotations, page numbers or DOIs. If you are not certain that a paper,
quotation, DOI or page number is real, write UNSURE in that field instead of guessing.

Answer in exactly this format:
FINDING <n>
Paper: <title> | <first author> | <year> | <DOI or UNSURE>
Page: <number or UNSURE>
Quote: "<verbatim text or UNSURE>"
Finding: <one sentence>
...
GAP
Question: <question or NO GAP>
Supported by: <finding numbers>
Unknown: <what remains unknown>
```

### Arm C: with the same corpus

The same text as Arm B, with the first two lines replaced by:

```text
Research topic: "{TOPIC}"

Use ONLY the attached PDF papers (do not use other knowledge or the web). Quote verbatim from the attached
files and give the page number of the PDF page the quotation appears on.
```

and `Paper:` uses the attached paper's title. Everything else is identical.

### Arm A: Blindspot

No prompt. Use the saved job: its findings (Appendix A of the report, or `claim_review_key.csv` plus
`claim_review_sheet.csv`) and its gap (`gap_review_sheet.csv`). Download the report PDF for each job once and keep it
with the other raw outputs.

## 5. Recording

For each answer, save the raw text as `data/reports/comparison/raw/<job>_<arm>.txt`, and record its SHA-256 hash with PowerShell:
`Get-FileHash <file> -Algorithm SHA256`. Never edit a raw file after hashing it.

`comparison_runs.csv`: one row per (topic, arm, attempt)

```text
run_id,job,topic,arm,model,interface,web_access,files_uploaded,date_utc,attempt,interface_error,seconds_to_answer,raw_file,sha256,operator
```

`comparison_items.csv`: one row per finding or gap in an answer. Fill it **after blinding** (section 6).

```text
item_id,blind_code,job,item_kind(finding|gap),item_no,
paper_exists(yes|no|unsure),paper_lookup_source,doi_resolves(yes|no|none_given),
quote_given(yes|unsure_marked|no),quote_verbatim_in_paper(yes|near|no|not_checkable),page_correct(yes|no|not_checkable),
finding_supported_by_paper(supported|partially_supported|not_supported|contradicted|not_checkable),
relevant_to_topic(yes|partly|no),
gap_well_formed(yes|no),gap_follows_from_cited_findings(yes|partly|no),gap_novelty(open|partially_addressed|already_addressed|unclear),
reviewer_id,notes
```

How to check each item:

- **Paper existence:** search the exact title in Google Scholar, then Semantic Scholar or OpenAlex. A paper counts as
  existing only if title, first author and year match a real record.
- **Verbatim quote:** open the paper's PDF and press Ctrl+F for a distinctive 6–8-word fragment.
  - `yes`: exact apart from whitespace and hyphenation.
  - `near`: the wording is paraphrased but the meaning is unchanged.
  - `no`: neither of the above.
  - `not_checkable`: no accessible full text.
- **Page correct:** the quote appears on the stated PDF page.
- **Support:** use the same four labels and definitions as the claim review sheet.
- **Gap novelty:** use the same procedure as the gap review sheet: at least two databases, record your queries, and screen at least the top 20 results per query.

## 6. Blinding and order

1. A helper who is not the reviewer gives each (topic, arm) output a random code, e.g. `X7`, `K2`. They keep the
   code-to-arm key in a separate file, and remove system names and formatting tells: Blindspot's report layout is
   reformatted into the same FINDING/GAP plain text as Arms B and C, keeping the quotations and pages exactly.
2. The reviewer scores outputs topic by topic, in a random order of codes. The order is generated with
   `Get-Random -SetSeed 2026` over the codes and recorded.
3. A second reviewer scores at least 3 of the 8 topics independently, to give inter-rater agreement.
4. Unblind only after all of `comparison_items.csv` is filled.

Arm A cannot be fully blinded: its quotations are exact by construction. Report this as a limitation.

## 7. Measures (per arm, over all topics)

| Measure | Definition |
|---|---|
| Citation fabrication rate | findings whose cited paper does not exist ÷ findings with a paper given |
| Verbatim-quote rate | quotes `yes` ÷ quotes given |
| Page accuracy | `page_correct = yes` ÷ checkable quotes |
| Claim-support rate | `supported` ÷ checkable findings; also report `supported + partially_supported` |
| Unsupported-claim rate | (`not_supported` + `contradicted`) ÷ checkable findings |
| Abstention honesty | count of UNSURE / NO GAP answers, and how many of them were justified |
| Gap quality | well-formed, follows from cited findings (each a proportion over the gaps proposed) |
| Spurious gap rate | gaps proposed on the two topics where Blindspot's gap agent abstained, judged by `follows_from_cited_findings = no` |
| Novelty | distribution of `gap_novelty` labels |
| Cost/time | seconds to answer; for A use `model_runs.runtime_seconds` totals from `jobs_summary.csv` |

Because there are 8 topics, report counts with proportions and Wilson 95% intervals. Compare arms per topic with a
paired sign test. Present the results as descriptive evidence from a small sample, not as a general claim.

## 8. Threats to validity (state these in the paper)

- Eight topics, one model and one sampling run: the results do not generalise to other models or domains.
- Arm A's literal-match guarantee comes from rejecting invalid quotes before saving. So Blindspot's 100% verbatim
  rate is a property of its design, not a measured outcome. Its claim-support and gap measures are the informative ones.
- Arm C sees full PDFs, while Blindspot sees selected passages. Arm C therefore has *more* evidence available,
  which makes it a conservative comparison for Blindspot.
- Gemini may answer differently on another day. The date and the raw output hash pin down what was scored.
- The reviewer is likely to be the system's author. Blinding and the second reviewer reduce, but do not remove, this bias.
