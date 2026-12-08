"""Draw a reproducible 30-claim human-review sample from claim_review_sheet.csv (read-only).

Population: current-pipeline (V4) findings only, the paper's primary set (docs/EVALUATION_INCLUSION_RULES.md).
Legacy V3 findings are excluded because their recorded types are a transport default, not a classification.
Strata: the recorded claim type. Allocation: every type gets min(its size, 3), and the rest is proportional
(largest remainder). Within a stratum, candidates are put in a seeded random order. Each pick takes the next
candidate whose job, then paper, is least represented so far, so the sample spreads across jobs and papers.
The sampling never looks at Gemini's assessment labels.

Writes, refusing to overwrite unless --force:
  claim_review_30.csv       blind reviewer sheet (no AI labels, no recorded type, no core_sample flag, shuffled order)
  claim_review_30_key.csv   hidden key: stratum, weight, recorded type, AI assessment (do not open while reviewing)
  sampling_method.md        method, seed, input hashes, achieved coverage

Run from backend/:  ..\\.venv\\Scripts\\python.exe scripts\\sample_claim_review.py
Score a filled copy:  ..\\.venv\\Scripts\\python.exe scripts\\build_paper_evaluation.py --score <filled copy>
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import random
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "data" / "reports" / "paper_evaluation"
SEED = 20261206
SIZE = 30
FLOOR = 3
REVIEW_PREFIXES = ("R_", "reviewer_id", "review_date")


def read(path: Path) -> tuple[list[str], list[dict]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames), list(reader)


def allocate(sizes: dict[str, int], total: int, floor: int) -> dict[str, int]:
    quota = {k: min(n, floor) for k, n in sizes.items()}
    rest = total - sum(quota.values())
    spare = {k: sizes[k] - quota[k] for k in sizes}
    pool = sum(spare.values())
    if rest <= 0 or pool == 0:
        return quota
    exact = {k: rest * spare[k] / pool for k in sizes}
    for k in sizes:
        quota[k] += int(exact[k])
    for k in sorted(sizes, key=lambda k: (-(exact[k] - int(exact[k])), k))[: total - sum(quota.values())]:
        quota[k] += 1
    return quota


def sample(rows: list[dict], key: dict, seed: int = SEED, size: int = SIZE) -> list[dict]:
    rng = random.Random(seed)
    strata: dict[str, list[dict]] = {}
    for row in sorted(rows, key=lambda r: r["review_id"]):  # fixed input order before shuffling
        strata.setdefault(key[row["review_id"]]["recorded_type"], []).append(row)
    for members in strata.values():
        rng.shuffle(members)
    quota = allocate({k: len(v) for k, v in strata.items()}, size, FLOOR)
    chosen, jobs, papers = [], Counter(), Counter()
    left = dict(quota)
    while any(left.values()):
        for stratum in sorted(left, key=lambda k: (quota[k], k)):  # rare strata pick first in every round
            if not left[stratum]:
                continue
            pool = [r for r in strata[stratum] if r not in chosen]
            best = min(pool, key=lambda r: (jobs[r["job"]], papers[(r["job"], r["paper_title"])], pool.index(r)))
            chosen.append(best); jobs[best["job"]] += 1; papers[(best["job"], best["paper_title"])] += 1
            left[stratum] -= 1
    return chosen, quota, {k: len(v) for k, v in strata.items()}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--force", action="store_true", help="overwrite existing sample files")
    args = parser.parse_args()
    sheet_path, key_path = FOLDER / "claim_review_sheet.csv", FOLDER / "claim_review_key.csv"
    outputs = [FOLDER / n for n in ("claim_review_30.csv", "claim_review_30_key.csv", "sampling_method.md")]
    if not args.force and any(p.exists() for p in outputs):
        raise SystemExit("Sample files already exist; pass --force to regenerate (copy any filled sheet first).")
    header, rows = read(sheet_path)
    _, key_rows = read(key_path)
    key = {r["review_id"]: r for r in key_rows}
    if {r["review_id"] for r in rows} != set(key):
        raise SystemExit("Sheet and key review_ids differ; rebuild with build_paper_evaluation.py.")
    if any(v.strip() for r in rows for k, v in r.items() if k.startswith(REVIEW_PREFIXES)):
        raise SystemExit("The source sheet already contains reviewer answers; sample from the blank sheet.")
    current = [r for r in rows if key[r["review_id"]]["type_reliable"] == "yes" and "v4" in key[r["review_id"]]["extraction_contract"]]
    legacy = len(rows) - len(current)
    chosen, quota, sizes = sample(current, key)

    order = list(chosen)
    random.Random(SEED + 1).shuffle(order)  # presentation order: not grouped by type, job or AI label
    blind_header = ["sample_no"] + [h for h in header if h != "core_sample"]
    with outputs[0].open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(blind_header)
        for number, row in enumerate(order, start=1):
            writer.writerow([number] + [row[h] for h in header if h != "core_sample"])
    with outputs[1].open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["sample_no", "review_id", "stratum_recorded_type", "stratum_population", "stratum_sampled",
                         "design_weight", "extraction_contract", "ai_assessment", "claim_id", "claim_evidence_id"])
        for number, row in enumerate(order, start=1):
            k = key[row["review_id"]]
            stratum = k["recorded_type"]
            writer.writerow([number, row["review_id"], stratum, sizes[stratum], quota[stratum],
                             f"{sizes[stratum] / quota[stratum]:.4f}", k["extraction_contract"], k["ai_assessment"],
                             k["claim_id"], k["claim_evidence_id"]])

    jobs_all, papers_all = {r["job"] for r in current}, {(r["job"], r["paper_title"]) for r in current}
    jobs_hit, papers_hit = Counter(r["job"] for r in chosen), Counter((r["job"], r["paper_title"]) for r in chosen)
    lines = [
        "# Claim review sample: method", "",
        f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC} by `backend/scripts/sample_claim_review.py`. "
        "Read-only: no database, application code or original sheet was changed, and no model was called.", "",
        "## Inputs", "",
        f"- `claim_review_sheet.csv`: {len(rows)} data rows plus 1 header line. SHA-256 `{sha(sheet_path)}`",
        f"- `claim_review_key.csv`: {len(key)} rows. SHA-256 `{sha(key_path)}`",
        "- The review_ids are stable only while the database is unchanged. If the source sheet is rebuilt, the hashes "
        "above identify the exact version that was sampled.", "",
        "## Population", "",
        f"- **Included:** {len(current)} current-pipeline (V4) findings from {len(jobs_all)} jobs and {len(papers_all)} "
        "analyzed papers. This is the primary set in `docs/EVALUATION_INCLUSION_RULES.md`.",
        f"- **Excluded:** {legacy} legacy (V3) findings. Their recorded types are a transport default, so they cannot be "
        "stratified by type and are reported separately. None of them is sampled.",
        "- **Absent category:** no V4 finding has the type `other`, so that stratum is empty. The reviewer can still answer `other`.", "",
        "## Design", "",
        f"- **Seed:** `{SEED}` for selection and `{SEED + 1}` for presentation order, using Python's `random.Random`.",
        f"- **Strata:** the recorded claim type. Each stratum gets min(size, {FLOOR}) claims, and the remaining places "
        "are allocated in proportion to stratum size (largest remainder).",
        "- **Within a stratum:** the order is seeded and random. Each pick takes the next claim whose job, then paper, "
        "is least represented so far. Rare strata pick first in each round.",
        "- **Gemini's assessments are never used for sampling.** The sample is not enriched for disagreements, so it "
        "estimates accuracy rather than hunting for errors.",
        "- **The blind sheet hides:**",
        "  - Gemini's assessment and rationale",
        "  - the recorded type (the reviewer judges type independently)",
        "  - the original `core_sample` flag, which was set for every claim Gemini did not mark supported and so would hint at the AI label",
        "- **Row order** is shuffled, so rows are not grouped by type or job.", "",
        "| Stratum (recorded type) | Population | Sampled | Design weight |", "|---|---|---|---|"]
    lines += [f"| {k} | {sizes[k]} | {quota[k]} | {sizes[k] / quota[k]:.3f} |" for k in sorted(sizes, key=lambda k: -sizes[k])]
    lines += ["", "## Coverage achieved", "",
              f"- **Jobs:** {len(jobs_hit)} of {len(jobs_all)}. Claims per job: "
              + ", ".join(f"{j} {n}" for j, n in sorted(jobs_hit.items())),
              f"- **Papers:** {len(papers_hit)} of {len(papers_all)}. At most {max(papers_hit.values())} claims from any one paper.",
              "",
              "## How to review", "",
              "1. Copy `claim_review_30.csv` to a new name, for example `claim_review_30_<initials>.csv`. Fill in only the copy.",
              "2. For each row, open `local_pdf_path` at `pdf_page`. Fill in the `R_` columns, `reviewer_id` and `review_date`. "
              "The label definitions are in `docs/PAPER_EVALUATION.md`.",
              "3. Do not open `claim_review_30_key.csv` until every row is labelled.",
              "4. Score the filled copy:",
              "   `..\\.venv\\Scripts\\python.exe scripts\\build_paper_evaluation.py --score <copy>`",
              "   A second reviewer's copy can be added with `--second`.", "",
              "## Reporting", "",
              "- **Unweighted results** describe these 30 claims. To estimate rates for all V4 findings, weight each row by "
              "`design_weight` from the key: methodology and dataset claims are over-represented by design.",
              "- **Sample size:** with n = 30, a 95% interval on a proportion is roughly ±15–18 percentage points. Report "
              "Wilson intervals.",
              "- **Wording for the paper:** call this a limited sample of 30 claims, reviewed independently by a human, drawn "
              f"from {len(current)} current-pipeline findings across {len(jobs_all)} topics. Do not present it as a "
              "general accuracy result for Blindspot."]
    outputs[2].write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"population {len(current)} (legacy excluded {legacy}) | sampled {len(chosen)} | jobs {len(jobs_hit)}/{len(jobs_all)} "
          f"| papers {len(papers_hit)}/{len(papers_all)} | quota {quota}")


if __name__ == "__main__":
    main()
