"""Measure retrieval: did we find the evidence, and how high was it ranked?

Owner: T4        Issue: RET-11 (issues/RET-11.md)

Two helper functions turn a question's evidence into numbers, and five
metric functions turn those numbers into scores between 0 and 1.
"""

from __future__ import annotations

import math

from rag.match import is_relevant
from rag.schema import Evidence, Hit, Question


def _matches(hit: Hit, ev: Evidence) -> bool:
    """True when `hit` is in the same doc, within +-1 page of `ev`, and matches the quote."""
    return (
        ev.doc_id == hit.chunk.doc_id
        and hit.chunk.page_start - 1 <= ev.page <= hit.chunk.page_end + 1
        and is_relevant(ev.quote, hit.chunk.text)
    )


def relevance(hits: list[Hit], question: Question) -> list[int]:
    """One number per hit, in rank order: 1 if the hit is relevant, else 0.

    A hit is relevant if, for some evidence item of the question from the
    same document and a nearby page (+-1), rag.match.is_relevant(quote,
    hit.chunk.text) is True.
    """
    return [1 if any(_matches(hit, ev) for ev in question.evidence) else 0 for hit in hits]


def evidence_ranks(hits: list[Hit], question: Question) -> list[int | None]:
    """One entry per evidence item: the best (1-based) position in `hits` of a
    hit that contains it, or None if no hit does.

    Uses 1-based list position (matching `run.py`'s `relevant_ranks` and `hits[:k]`
    context slicing) rather than `hit.rank`, so deduplication cannot introduce gaps.
    """
    return [
        next((pos for pos, hit in enumerate(hits, start=1) if _matches(hit, ev)), None)
        for ev in question.evidence
    ]


def hit_at_k(rels: list[int], k: int) -> float:
    """1.0 if any of the first k hits is relevant, else 0.0."""
    if k <= 0:
        return 0.0
    return 1.0 if any(rels[:k]) else 0.0


def recall_at_k(ranks: list[int | None], k: int) -> float:
    """The share of evidence items found within the first k hits."""
    if not ranks or k <= 0:
        return 0.0
    found = sum(1 for r in ranks if r is not None and r <= k)
    return found / len(ranks)


def full_support_at_k(ranks: list[int | None], k: int) -> float:
    """1.0 only if EVERY evidence item was found within the first k hits."""
    if not ranks or k <= 0:
        return 0.0
    return 1.0 if all(r is not None and r <= k for r in ranks) else 0.0


def mrr(rels: list[int]) -> float:
    """1 / (rank of the first relevant hit), or 0.0 if there is none."""
    for pos, rel in enumerate(rels, start=1):
        if rel:
            return 1.0 / pos
    return 0.0


def ndcg_at_k(rels: list[int], k: int) -> float:
    """How good the ranking of the first k hits is, from 0.0 to 1.0."""
    if k <= 0 or not rels:
        return 0.0
    dcg = sum(rel / math.log2(i + 1) for i, rel in enumerate(rels[:k], start=1))
    ideal = sorted(rels, reverse=True)[:k]
    idcg = sum(rel / math.log2(i + 1) for i, rel in enumerate(ideal, start=1))
    if idcg == 0.0:
        return 0.0
    return dcg / idcg
