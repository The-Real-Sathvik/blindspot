"""Deterministic gap rules shared by Agent 2 and the job state (no model calls).

1. Typed eligibility: a paper counts toward the two-paper gap requirement only
   with a supported claim whose type is result, method, dataset, limitation or
   future direction. A claim's type counts only when the model chose it: V4
   asks for a type; V3's plain-text contract stores RESULT as a transport
   default, so V3 types are treated as untyped (background) and never qualify.
2. Anchoring: a saved gap must cite at least one supported limitation or
   future-direction claim.
3. Comparability: Agent 2 is called only for papers that share enough task,
   dataset or metric terms (see comparability()).
"""
from __future__ import annotations

from itertools import combinations
import re

from app.schemas.research import ClaimType

TYPED_CONTRACTS = frozenset({"claim-extraction-v4"})
QUALIFYING_TYPES = frozenset({ClaimType.RESULT, ClaimType.METHODOLOGY, ClaimType.DATASET, ClaimType.LIMITATION, ClaimType.FUTURE_DIRECTION})
ANCHOR_TYPES = frozenset({ClaimType.LIMITATION, ClaimType.FUTURE_DIRECTION})
NOT_ANCHORED = "not anchored to a stated limitation or future direction"


def type_is_reliable(claim_run) -> bool:
    return claim_run is not None and claim_run.prompt_template_version in TYPED_CONTRACTS


def qualifies(claim, claim_run) -> bool:
    return type_is_reliable(claim_run) and claim.claim_type in QUALIFYING_TYPES


def anchors(claim, claim_run) -> bool:
    return type_is_reliable(claim_run) and claim.claim_type in ANCHOR_TYPES


# --- Comparability ---------------------------------------------------------------
COMPARABILITY_VERSION = "comparability-v1"
STRUCTURED_COMPARABILITY_VERSION = "comparability-v2"
# A pair of papers is comparable when it shares at least this many task, dataset
# or metric terms, after removing the job topic's own words and generic research
# vocabulary. Single shared words proved non-discriminative (an unrelated pair
# shared 11 generic words such as "applied" and "environment"), so terms are
# two-word phrases, metric names and dataset-style names. Two shared terms
# rather than one guards against a single coincidental phrase.
COMPARABILITY_THRESHOLD = 2
_STOP = frozenset("""a an and are as at be been being by for from has have had in into is it its of on or that the their this to was
were will with we our can could may might should would not no than then there these those such which who whom whose while also however
thus both each other more most very using use used based via over under between within without about across after before during per""".split())
_GENERIC = frozenset("""paper study approach method methods model models result results show shows propose proposed present presents work works
system systems framework task tasks data performance problem problems research novel new existing different various first second provide
provides including include recent recently particular successfully complex describe described demonstrate demonstrates achieve achieves
effective further even large small high low significant significantly""".split())
_GENERIC_PHRASES = frozenset({"state art", "real world", "machine learning", "neural network", "neural networks", "case study",
                              "future work", "open source", "large scale", "wide range"})
# The v1 comparator remains available for historical job-state diagnostics.
# Agent 2's v2 gate is intentionally stricter: these broad domain phrases
# cannot establish a scientific comparison by themselves.
_STRUCTURED_GENERIC_PHRASES = _GENERIC_PHRASES | frozenset({"retrieval augmented", "augmented generation", "domain specific",
                                                              "question answering", "federated learning"})
_METRICS = ("accuracy", "f1", "precision", "recall", "bleu", "rouge", "bertscore", "auc", "mrr", "ndcg", "latency", "throughput",
            "perplexity", "exact match")
_DATASET = re.compile(r"\b(?:[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Z]{2,}[a-z]+[A-Za-z0-9]*|[A-Za-z]+-?\d+[A-Za-z]*)\b")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z][a-z0-9]*", text.lower())  # hyphens split: "retrieval-augmented" == "retrieval augmented"


def comparison_terms(text: str, topic: str, *, generic_phrases: frozenset[str] = _GENERIC_PHRASES) -> set[str]:
    excluded = _STOP | _GENERIC | set(_words(topic))
    words = _words(text)
    phrases = {f"{a} {b}" for a, b in zip(words, words[1:])
               if a not in excluded and b not in excluded and len(a) > 2 and len(b) > 2} - generic_phrases
    lower = text.lower()
    metrics = {"metric:" + m for m in _METRICS if re.search(rf"\b{re.escape(m)}\b", lower)}
    datasets = {"dataset:" + d.lower() for d in _DATASET.findall(text)} - {"dataset:" + w for w in _words(topic)}
    return phrases | metrics | datasets


def comparability(papers: dict[str, str], topic: str) -> dict:
    """papers: paper_id -> the text Agent 2 would receive (title, abstract, claims).

    Returns the verdict with every pair's score; comparable_papers are those
    with at least one comparable partner.
    """
    terms = {paper_id: comparison_terms(text, topic) for paper_id, text in papers.items()}
    pairs, comparable = [], set()
    for a, b in combinations(sorted(papers), 2):
        shared = sorted(terms[a] & terms[b])
        ok = len(shared) >= COMPARABILITY_THRESHOLD
        pairs.append({"papers": [a, b], "shared_terms": shared, "score": len(shared), "comparable": ok})
        if ok:
            comparable.update((a, b))
    return {"version": COMPARABILITY_VERSION, "threshold": COMPARABILITY_THRESHOLD, "pairs": pairs,
            "comparable_papers": sorted(comparable), "passed": len(comparable) >= 2}


def _profile_terms(profile: dict, topic: str) -> dict[str, set[str]]:
    """Extract only documented comparison facets; absence remains absence."""
    metadata = " ".join((profile.get("title") or "", profile.get("abstract") or ""))
    findings = profile.get("findings") or ()
    by_type: dict[str, str] = {}
    for finding in findings:
        kind = str(finding.get("claim_type") or "")
        text = " ".join((str(finding.get("claim") or ""), str(finding.get("quotation") or "")))
        by_type[kind] = by_type.get(kind, "") + " " + text
    # ``comparison_terms`` also exposes metric/dataset tokens for the legacy
    # diagnostic. They must not leak into task or method similarity: a
    # CamelCase model name is not evidence of a shared evaluation dataset.
    facet_terms = lambda text: {
        term for term in comparison_terms(text, topic, generic_phrases=_STRUCTURED_GENERIC_PHRASES)
        if not term.startswith(("metric:", "dataset:"))
    }
    task = facet_terms(metadata)
    method = facet_terms(by_type.get("methodology", ""))
    dataset_text = by_type.get("dataset", "")
    result_text = by_type.get("result", "")
    # Dataset identifiers and metrics are accepted only from typed findings,
    # never guessed from a title or generic domain vocabulary.
    dataset = {term for term in comparison_terms(dataset_text, topic, generic_phrases=_STRUCTURED_GENERIC_PHRASES) if term.startswith("dataset:")}
    metrics = {term for term in comparison_terms(result_text + " " + dataset_text, topic, generic_phrases=_STRUCTURED_GENERIC_PHRASES) if term.startswith("metric:")}
    # Deterministic comparison context is deliberately separate from findings:
    # it is only supplied when a retained, page-linked source excerpt names a
    # narrow comparison facet.  It cannot become a gap citation by itself.
    context = profile.get("comparison_context") or ()
    for item in context:
        facet, term = item.get("facet"), item.get("term")
        if not isinstance(term, str) or not term:
            continue
        if facet == "task": task.add("context:" + term)
        elif facet == "method": method.add("context:" + term)
        elif facet == "dataset": dataset.add("context:" + term)
        elif facet == "metric": metrics.add("context:" + term)
    return {"task": task, "method": method, "dataset": dataset, "metric": metrics,
            "evaluation_detail": dataset | metrics}


def structured_comparability(papers: dict[str, dict], topic: str) -> dict:
    """Classify paper pairs without treating generic vocabulary as a shared task.

    ``comparable_same_question`` needs either an explicitly shared evaluation
    environment or two specific task phrases plus documented evaluation detail
    from both papers.  Related terminology is retained as uncertainty, never
    promoted to a direct comparison.
    """
    terms = {paper_id: _profile_terms(profile, topic) for paper_id, profile in papers.items()}
    pairs, comparable = [], set()
    for left, right in combinations(sorted(papers), 2):
        a, b = terms[left], terms[right]
        shared_task = sorted(a["task"] & b["task"])
        shared_method = sorted(a["method"] & b["method"])
        shared_dataset = sorted(a["dataset"] & b["dataset"])
        shared_metrics = sorted(a["metric"] & b["metric"])
        both_evaluated = bool(a["evaluation_detail"] and b["evaluation_detail"])
        # A shared dataset alone does not establish that two papers ask the
        # same question: the same benchmark can be used for unrelated tasks.
        # It becomes direct comparison evidence only alongside a documented
        # task, method, or metric relationship.  Otherwise retain it as a
        # related-but-uncertain connection.
        direct = bool(shared_dataset and (shared_task or shared_method or shared_metrics)) or (len(shared_task) >= 2 and both_evaluated)
        related = not direct and bool(shared_task or shared_method or shared_metrics)
        classification = "comparable_same_question" if direct else ("related_not_directly_comparable" if related else "insufficient_information")
        pairs.append({"papers": [left, right], "classification": classification, "comparable": direct,
                      "shared_task_terms": shared_task, "shared_method_terms": shared_method,
                      "shared_dataset_terms": shared_dataset, "shared_metric_terms": shared_metrics,
                      "both_have_evaluation_detail": both_evaluated,
                      # Kept for job-state compatibility with the v1 diagnostic.
                      "shared_terms": sorted(set(shared_task) | set(shared_method) | set(shared_dataset) | set(shared_metrics)),
                      "score": len(shared_task) + len(shared_method) + len(shared_dataset) + len(shared_metrics)})
        if direct:
            comparable.update((left, right))
    return {"version": STRUCTURED_COMPARABILITY_VERSION, "threshold": COMPARABILITY_THRESHOLD, "pairs": pairs,
            "comparable_papers": sorted(comparable), "passed": len(comparable) >= 2}
