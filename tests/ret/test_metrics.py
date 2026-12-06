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

# ── set this to True to see scores printed, False to hide them ──────────────
VERBOSE = True  # ← change to False when you want to hide output


def log(*args):
    """Print only when VERBOSE is True. Safe to leave in — won't affect pipeline."""
    if VERBOSE:
        print(*args)


# ── helpers ──────────────────────────────────────────────────────────────────


def make_chunk(
    text: str,
    *,
    doc_id: str = "doc1",
    page_start: int = 1,
    page_end: int | None = None,
    chunk_id: str | None = None,
) -> Chunk:
    # builds a fake Chunk object with the text and page we specify
    # Chunk is defined in schema.py — we're just filling its fields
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
    # builds a fake Hit object — like a fake search result
    # Hit is defined in schema.py
    return Hit(
        chunk=make_chunk(text, doc_id=doc_id, page_start=page_start, page_end=page_end),
        score=score,
        rank=rank,
        method="dense",
    )


def make_question(evidence: list[Evidence], qid: str = "Q1") -> Question:
    # builds a fake Question object with the evidence we specify
    # Question is defined in schema.py
    return Question(
        id=qid,
        question="Sample question?",
        category="single_fact_table",
        expected_status="answered" if evidence else "insufficient_evidence",
        evidence=evidence,
    )


# ── relevance() ──────────────────────────────────────────────────────────────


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
        make_hit(
            "Revenue from operations 1,45,000 and Profit for the year 16,900",
            rank=4,
            page_start=1,
            page_end=2,
        ),
    ]
    result = relevance(hits, q)
    log("\n[test_relevance_basic] rels =", result)
    # expected: hit1 matches ev1, hit2 matches nothing,
    #           hit3 matches ev2, hit4 matches ev1+ev2 but still just 1
    assert result == [1, 0, 1, 1]


def test_relevance_filters_doc_id_page_range_and_quote():
    q = make_question([Evidence("doc1", 5, "Total income 1,34,600")])
    hits = [
        make_hit("Total income 1,34,600", rank=1, doc_id="doc2", page_start=5),  # wrong doc
        make_hit("Total income 1,34,600", rank=2, doc_id="doc1", page_start=3),  # too early
        make_hit("Total income 1,34,600", rank=3, doc_id="doc1", page_start=7),  # too late
        make_hit("Total income 1,34,600", rank=4, doc_id="doc1", page_start=4),  # boundary ok
        make_hit("Total income 1,34,600", rank=5, doc_id="doc1", page_start=6),  # boundary ok
        make_hit("Total income 1,34,600", rank=6, doc_id="doc1", page_start=4, page_end=6),
        make_hit("Total income 9,99,999", rank=7, doc_id="doc1", page_start=5),  # wrong figure
    ]
    result = relevance(hits, q)
    log("\n[test_relevance_filters] rels =", result)
    assert result == [0, 0, 0, 1, 1, 1, 0]


def test_relevance_empty_inputs():
    q_with_ev = make_question([Evidence("doc1", 1, "Revenue 1,45,000")])
    q_no_ev = make_question([])
    hits = [make_hit("Revenue 1,45,000", rank=1)]

    r1 = relevance([], q_with_ev)
    r2 = relevance(hits, q_no_ev)
    r3 = relevance([], q_no_ev)

    log("\n[test_relevance_empty] no hits:", r1, "| no evidence:", r2, "| both empty:", r3)
    assert r1 == []
    assert r2 == [0]
    assert r3 == []


def test_fixture_fx02_distinguishes_standalone_from_consolidated():
    # loads the REAL question FX02 from questions.jsonl
    # evidence says: page 4, quote contains "16,900"
    questions = {q.id: q for q in load_jsonl(FIXTURES / "questions.jsonl", Question)}
    fx02 = questions["FX02"]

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

    rels = relevance([consolidated_p3, standalone_p4], fx02)
    ranks = evidence_ranks([consolidated_p3, standalone_p4], fx02)

    log("\n[test_fx02] rels =", rels)
    log("[test_fx02] evidence_ranks =", ranks)
    log("[test_fx02] hit@2 =", hit_at_k(rels, 2))
    log("[test_fx02] recall@2 =", recall_at_k(ranks, 2))
    log("[test_fx02] mrr =", mrr(rels))

    assert rels == [0, 1]
    assert ranks == [2]


# ── evidence_ranks() ─────────────────────────────────────────────────────────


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
        make_hit(
            "Revenue from operations 1,45,000 and Profit for the year 16,900",
            rank=4,
            page_start=1,
            page_end=2,
        ),
    ]
    result = evidence_ranks(hits, q)
    log("\n[test_evidence_ranks_basic] ranks =", result)
    # ev1 found at position 1, ev2 at position 3, ev3 never found
    assert result == [1, 3, None]


def test_evidence_ranks_filters_doc_and_page():
    q = make_question([Evidence("doc1", 4, "Net exceptional items (384)")])
    hits = [
        make_hit("Net exceptional items (384)", rank=1, doc_id="other_doc", page_start=4),
        make_hit("Net exceptional items (384)", rank=2, doc_id="doc1", page_start=2),
        make_hit("Net exceptional items (384)", rank=3, doc_id="doc1", page_start=6),
        make_hit("Net exceptional items (384)", rank=4, doc_id="doc1", page_start=5),
    ]
    result = evidence_ranks(hits, q)
    log("\n[test_evidence_ranks_filters] ranks =", result)
    assert result == [4]


def test_evidence_ranks_empty_inputs():
    q_with_ev = make_question(
        [
            Evidence("doc1", 1, "Revenue 1,45,000"),
            Evidence("doc1", 2, "Profit 16,900"),
        ]
    )
    q_no_ev = make_question([])
    hits = [make_hit("Revenue 1,45,000", rank=1)]

    r1 = evidence_ranks([], q_with_ev)
    r2 = evidence_ranks(hits, q_no_ev)
    r3 = evidence_ranks([], q_no_ev)

    log("\n[test_evidence_ranks_empty] no hits:", r1, "| no ev:", r2, "| both empty:", r3)
    assert r1 == [None, None]
    assert r2 == []
    assert r3 == []


def test_evidence_ranks_uses_list_position_consistent_with_run_py():
    q = make_question([Evidence("doc1", 2, "Profit for the year 16,900")])
    hits = [
        make_hit("Unrelated text", rank=1, page_start=1),
        make_hit("Profit for the year 16,900", rank=5, page_start=2),  # rank=5 but position=2
    ]
    rels = relevance(hits, q)
    ranks = evidence_ranks(hits, q)
    relevant_ranks_like_run_py = [i + 1 for i, rel in enumerate(rels) if rel == 1]

    log("\n[test_list_position] rels =", rels)
    log("[test_list_position] ranks =", ranks)
    log("[test_list_position] run.py would compute relevant_ranks as:", relevant_ranks_like_run_py)

    assert relevant_ranks_like_run_py == [2]
    assert ranks == [2]
    assert hit_at_k(rels, 2) == 1.0
    assert recall_at_k(ranks, 2) == 1.0


# ── metric functions ──────────────────────────────────────────────────────────


def test_ret_11_worked_example():
    # this is the exact [0,1,0,1,0] example from the issue spec
    rels = [0, 1, 0, 1, 0]
    log("\n[worked_example] rels =", rels)
    log("[worked_example] hit@1 =", hit_at_k(rels, 1))
    log("[worked_example] hit@2 =", hit_at_k(rels, 2))
    log("[worked_example] hit@5 =", hit_at_k(rels, 5))
    log("[worked_example] mrr   =", mrr(rels))
    log("[worked_example] ndcg@5=", ndcg_at_k(rels, 5))

    assert hit_at_k(rels, 1) == 0.0
    assert hit_at_k(rels, 2) == 1.0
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
    log("\n[recall] ranks =", ranks)
    log("[recall] recall@3 =", recall_at_k(ranks, 3))
    log("[recall] recall@5 =", recall_at_k(ranks, 5))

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
    log("\n[mrr] first at rank 1:", mrr([1, 0, 0]))
    log("[mrr] first at rank 2:", mrr([0, 1, 0, 1]))
    log("[mrr] none found:", mrr([0, 0, 0]))

    assert mrr([1, 0, 0]) == 1.0
    assert mrr([0, 1, 0, 1]) == 0.5
    assert mrr([0, 0, 1]) == pytest.approx(1 / 3)
    assert mrr([0, 0, 0]) == 0.0
    assert mrr([]) == 0.0


def test_ndcg_at_k():
    assert ndcg_at_k([1, 1, 0, 0], 4) == pytest.approx(1.0)
    assert ndcg_at_k([1, 1, 1], 3) == pytest.approx(1.0)
    assert ndcg_at_k([0, 0, 1], 3) == pytest.approx(0.5)
    assert ndcg_at_k([0, 1, 0, 1], 2) == pytest.approx(0.3868528072)
    assert ndcg_at_k([1, 0], 10) == pytest.approx(1.0)
    assert ndcg_at_k([0, 0, 0], 3) == 0.0
    assert ndcg_at_k([], 3) == 0.0


@pytest.mark.parametrize("bad_k", [0, -1, -5])
def test_nonpositive_k_returns_zero(bad_k):
    assert hit_at_k([1, 1], bad_k) == 0.0
    assert recall_at_k([1, 2], bad_k) == 0.0
    assert full_support_at_k([1, 2], bad_k) == 0.0
    assert ndcg_at_k([1, 1], bad_k) == 0.0
