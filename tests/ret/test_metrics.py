"""RET-11: retrieval evaluation metrics."""

from pathlib import Path

import pytest

from rag.ret.metrics import (
    evidence_ranks,
    full_support_at_k,
    hit_at_k,
    mrr,
    ndcg_at_k,
    recall_at_k,
    relevance,
)
from rag.schema import Chunk, Evidence, Hit, Question, load_jsonl

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def make_chunk(
    text: str,
    *,
    doc_id: str = "doc1",
    page_start: int = 1,
    page_end: int | None = None,
    chunk_id: str | None = None,
) -> Chunk:
    end = page_start if page_end is None else page_end
    cid = chunk_id or f"{doc_id}:p{page_start}:c0001"
    return Chunk(
        chunk_id=cid,
        doc_id=doc_id,
        text=text,
        page_start=page_start,
        page_end=end,
        n_tokens=10,
        chunker="fixed",
    )


def make_hit(
    text: str,
    *,
    rank: int = 1,
    score: float = 1.0,
    doc_id: str = "doc1",
    page_start: int = 1,
    page_end: int | None = None,
) -> Hit:
    return Hit(
        chunk=make_chunk(text, doc_id=doc_id, page_start=page_start, page_end=page_end),
        score=score,
        rank=rank,
        method="dense",
    )


def make_question(evidence: list[Evidence], qid: str = "Q1") -> Question:
    return Question(
        id=qid,
        question="Sample question?",
        category="single_fact_table",
        expected_status="answered" if evidence else "insufficient_evidence",
        evidence=evidence,
    )


# ---------------------------------------------------------------------------
# relevance()
# ---------------------------------------------------------------------------


def test_relevance_basic_and_multi_evidence():
    q = make_question(
        [
            Evidence("doc1", 1, "Revenue from operations 1,45,000"),
            Evidence("doc1", 2, "Profit for the year 16,900"),
            Evidence("doc1", 3, "Operating margin 18.5%"),
        ]
    )
    hits = [
        make_hit("Revenue from operations 1,45,000", rank=1, page_start=1),
        make_hit("Unrelated commentary about market trends", rank=2, page_start=2),
        make_hit("Profit for the year 16,900", rank=3, page_start=2),
        # Matches two evidence items at once, yet still scores 1 (not 2)
        make_hit(
            "Revenue from operations 1,45,000 and Profit for the year 16,900",
            rank=4,
            page_start=1,
            page_end=2,
        ),
    ]
    assert relevance(hits, q) == [1, 0, 1, 1]


def test_relevance_filters_doc_id_page_range_and_quote():
    q = make_question([Evidence("doc1", 5, "Total income 1,34,600")])
    hits = [
        # Wrong document
        make_hit("Total income 1,34,600", rank=1, doc_id="doc2", page_start=5),
        # Outside +-1 page range (too early, too late)
        make_hit("Total income 1,34,600", rank=2, doc_id="doc1", page_start=3),
        make_hit("Total income 1,34,600", rank=3, doc_id="doc1", page_start=7),
        # Within +-1 page range (boundaries 4 and 6) and inside multi-page span
        make_hit("Total income 1,34,600", rank=4, doc_id="doc1", page_start=4),
        make_hit("Total income 1,34,600", rank=5, doc_id="doc1", page_start=6),
        make_hit("Total income 1,34,600", rank=6, doc_id="doc1", page_start=4, page_end=6),
        # Right doc and page, wrong text/figures
        make_hit("Total income 9,99,999", rank=7, doc_id="doc1", page_start=5),
    ]
    assert relevance(hits, q) == [0, 0, 0, 1, 1, 1, 0]


def test_relevance_empty_inputs():
    q_with_ev = make_question([Evidence("doc1", 1, "Revenue 1,45,000")])
    q_no_ev = make_question([])
    hits = [make_hit("Revenue 1,45,000", rank=1)]

    assert relevance([], q_with_ev) == []
    assert relevance(hits, q_no_ev) == [0]
    assert relevance([], q_no_ev) == []


def test_fixture_fx02_distinguishes_standalone_from_consolidated():
    questions = {q.id: q for q in load_jsonl(FIXTURES / "questions.jsonl", Question)}
    fx02 = questions["FX02"]  # standalone profit on page 4: "Profit for the year 16,900 14,300"

    consolidated_p3 = make_hit(
        "Consolidated Statement of Profit and Loss\nProfit for the year 18,200 15,400",
        rank=1,
        doc_id="acme_ar_fy2025",
        page_start=3,
    )
    standalone_p4 = make_hit(
        "Standalone Statement of Profit and Loss\nProfit for the year 16,900 14,300",
        rank=2,
        doc_id="acme_ar_fy2025",
        page_start=4,
    )

    assert relevance([consolidated_p3, standalone_p4], fx02) == [0, 1]
    assert evidence_ranks([consolidated_p3, standalone_p4], fx02) == [2]


# ---------------------------------------------------------------------------
# evidence_ranks()
# ---------------------------------------------------------------------------


def test_evidence_ranks_basic_multiple_hits_and_missing():
    q = make_question(
        [
            Evidence("doc1", 1, "Revenue from operations 1,45,000"),
            Evidence("doc1", 2, "Profit for the year 16,900"),
            Evidence("doc1", 3, "Operating margin 18.5%"),
        ]
    )
    hits = [
        make_hit("Revenue from operations 1,45,000", rank=1, page_start=1),
        make_hit("Unrelated text", rank=2, page_start=1),
        make_hit("Profit for the year 16,900", rank=3, page_start=2),
        # Duplicate match for E1 and E2 at a worse rank must not overwrite best rank
        make_hit(
            "Revenue from operations 1,45,000 and Profit for the year 16,900",
            rank=4,
            page_start=1,
            page_end=2,
        ),
    ]
    assert evidence_ranks(hits, q) == [1, 3, None]


def test_evidence_ranks_filters_doc_and_page():
    q = make_question([Evidence("doc1", 4, "Net exceptional items (384)")])
    hits = [
        make_hit("Net exceptional items (384)", rank=1, doc_id="other_doc", page_start=4),
        make_hit("Net exceptional items (384)", rank=2, doc_id="doc1", page_start=2),
        make_hit("Net exceptional items (384)", rank=3, doc_id="doc1", page_start=6),
        make_hit("Net exceptional items (384)", rank=4, doc_id="doc1", page_start=5),
    ]
    assert evidence_ranks(hits, q) == [4]


def test_evidence_ranks_empty_inputs():
    q_with_ev = make_question(
        [Evidence("doc1", 1, "Revenue 1,45,000"), Evidence("doc1", 2, "Profit 16,900")]
    )
    q_no_ev = make_question([])
    hits = [make_hit("Revenue 1,45,000", rank=1)]

    assert evidence_ranks([], q_with_ev) == [None, None]
    assert evidence_ranks(hits, q_no_ev) == []
    assert evidence_ranks([], q_no_ev) == []


def test_evidence_ranks_uses_list_position_consistent_with_run_py():
    # If dedupe/filtering leaves stale Hit.rank values (e.g., 1 and 5),
    # run.py slices hits[:k] and computes relevant_ranks by 1-based list position.
    q = make_question([Evidence("doc1", 2, "Profit for the year 16,900")])
    hits = [
        make_hit("Unrelated text", rank=1, page_start=1),
        make_hit("Profit for the year 16,900", rank=5, page_start=2),
    ]
    rels = relevance(hits, q)
    ranks = evidence_ranks(hits, q)
    relevant_ranks_like_run_py = [i + 1 for i, rel in enumerate(rels) if rel == 1]

    assert relevant_ranks_like_run_py == [2]
    assert ranks == [2]
    assert hit_at_k(rels, 2) == 1.0
    assert recall_at_k(ranks, 2) == 1.0


# ---------------------------------------------------------------------------
# Metric functions & RET-11.md worked example
# ---------------------------------------------------------------------------


def test_ret_11_worked_example():
    rels = [0, 1, 0, 1, 0]
    assert hit_at_k(rels, 1) == 0.0
    assert hit_at_k(rels, 2) == 1.0
    assert hit_at_k(rels, 3) == 1.0
    assert hit_at_k(rels, 5) == 1.0
    assert mrr(rels) == 0.5
    assert ndcg_at_k(rels, 5) == pytest.approx(0.6509209356)


def test_hit_at_k():
    assert hit_at_k([0, 0, 1], 2) == 0.0
    assert hit_at_k([0, 0, 1], 3) == 1.0
    assert hit_at_k([0, 0, 1], 10) == 1.0
    assert hit_at_k([0, 0, 0], 3) == 0.0
    assert hit_at_k([1, 1, 1], 1) == 1.0
    assert hit_at_k([], 3) == 0.0


def test_recall_at_k():
    ranks = [1, 4, None]
    assert recall_at_k(ranks, 3) == pytest.approx(1 / 3)
    assert recall_at_k(ranks, 5) == pytest.approx(2 / 3)
    assert recall_at_k([1, 2], 2) == 1.0
    assert recall_at_k([None, None], 5) == 0.0
    assert recall_at_k([], 5) == 0.0


def test_full_support_at_k():
    assert full_support_at_k([1, 2, 3, None], 2) == 0.0
    assert full_support_at_k([1, 2, 3, None], 3) == 0.0
    assert full_support_at_k([1, 2, 3, None], 5) == 0.0
    assert full_support_at_k([1, 2, 3], 2) == 0.0
    assert full_support_at_k([1, 2, 3], 3) == 1.0
    assert full_support_at_k([1, 2, 3], 10) == 1.0
    assert full_support_at_k([], 5) == 0.0


def test_mrr():
    assert mrr([1, 0, 0]) == 1.0
    assert mrr([0, 1, 0, 1]) == 0.5
    assert mrr([0, 0, 1]) == pytest.approx(1 / 3)
    assert mrr([0, 0, 0]) == 0.0
    assert mrr([]) == 0.0


def test_ndcg_at_k():
    # Ideal ordering -> 1.0
    assert ndcg_at_k([1, 1, 0, 0], 4) == pytest.approx(1.0)
    assert ndcg_at_k([1, 1, 1], 3) == pytest.approx(1.0)
    # Reversed ordering: [0, 0, 1] at k=3 -> (1/log2(4)) / (1/log2(2)) = 0.5
    assert ndcg_at_k([0, 0, 1], 3) == pytest.approx(0.5)
    # K smaller than list length: relevant item beyond K penalizes IDCG@K
    # [0, 1, 0, 1], k=2 -> DCG = 1/log2(3), IDCG = 1/log2(2) + 1/log2(3)
    assert ndcg_at_k([0, 1, 0, 1], 2) == pytest.approx(0.3868528072)
    # K larger than list length
    assert ndcg_at_k([1, 0], 10) == pytest.approx(1.0)
    # No relevant hits or empty
    assert ndcg_at_k([0, 0, 0], 3) == 0.0
    assert ndcg_at_k([], 3) == 0.0


@pytest.mark.parametrize("bad_k", [0, -1, -5])
def test_nonpositive_k_returns_zero(bad_k):
    assert hit_at_k([1, 1], bad_k) == 0.0
    assert recall_at_k([1, 2], bad_k) == 0.0
    assert full_support_at_k([1, 2], bad_k) == 0.0
    assert ndcg_at_k([1, 1], bad_k) == 0.0
