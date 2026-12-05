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
_METRICS = ("accuracy", "f1", "precision", "recall", "bleu", "rouge", "bertscore", "auc", "mrr", "ndcg", "latency", "throughput",
            "perplexity", "exact match")
_DATASET = re.compile(r"\b(?:[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Z]{2,}[a-z]+[A-Za-z0-9]*|[A-Za-z]+-?\d+[A-Za-z]*)\b")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z][a-z0-9]*", text.lower())  # hyphens split: "retrieval-augmented" == "retrieval augmented"


def comparison_terms(text: str, topic: str) -> set[str]:
    excluded = _STOP | _GENERIC | set(_words(topic))
    words = _words(text)
    phrases = {f"{a} {b}" for a, b in zip(words, words[1:])
               if a not in excluded and b not in excluded and len(a) > 2 and len(b) > 2} - _GENERIC_PHRASES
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
