"""RET-12: verify our retrieval metrics against the ranx evaluation library."""

from pathlib import Path

import pytest
from ranx import Qrels, Run, evaluate

from rag.ret.metrics import hit_at_k, mrr, ndcg_at_k, relevance
from rag.schema import Chunk, Hit, Question, load_jsonl

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _make_hits(
    qid: str,
    special_pages: dict[int, tuple[int, str]],
    n_hits: int = 10,
) -> list[Hit]:
    """Build `n_hits` descending-score Hits for `qid`, overriding specific 1-based ranks."""
    hits: list[Hit] = []
    for rank in range(1, n_hits + 1):
        page, text = special_pages.get(
            rank,
            (2, f"Unrelated management commentary for {qid} rank {rank}."),
        )
        chunk = Chunk(
            chunk_id=f"acme_ar_fy2025:p{page}:c{rank:04d}",
            doc_id="acme_ar_fy2025",
            text=text,
            page_start=page,
            page_end=page,
            n_tokens=16,
            chunker="fixed",
        )
        # Strictly decreasing scores so ranx.Run preserves the exact list order of `hits`.
        score = round(1.1 - rank * 0.1, 4)
        hits.append(Hit(chunk=chunk, score=score, rank=rank, method="dense"))
    return hits


def test_metrics_match_ranx_to_9_decimal_places():
    questions = {q.id: q for q in load_jsonl(FIXTURES / "questions.jsonl", Question)}

    # 5 fixture questions, 10 hits each, covering top-5 hits, consolidated trap,
    # a hit outside top 5 (rank 7), an unanswerable question (FX04), and rank-1 hit.
    hits_by_qid: dict[str, list[Hit]] = {
        "FX01": _make_hits(
            "FX01",
            {
                2: (3, "Revenue from operations 1,45,000 1,20,000"),
                4: (1, "Revenue from operations grew 20.8% to ₹1,45,000 crore"),
            },
        ),
        "FX02": _make_hits(
            "FX02",
            {
                1: (
                    3,
                    "Consolidated Statement of Profit and Loss\nProfit for the year 18,200 15,400",
                ),
                3: (
                    4,
                    "Standalone Statement of Profit and Loss\nProfit for the year 16,900 14,300",
                ),
            },
        ),
        "FX03": _make_hits(
            "FX03",
            {
                7: (1, "The Company had 23,450 employees as on March 31, 2025."),
            },
        ),
        "FX04": _make_hits("FX04", {}),
        "FX05": _make_hits(
            "FX05",
            {
                1: (5, "Net exceptional items (384)"),
            },
        ),
    }

    qrels_dict: dict[str, dict[str, int]] = {}
    run_dict: dict[str, dict[str, float]] = {}
    our_hits: list[float] = []
    our_mrrs: list[float] = []
    our_ndcgs: list[float] = []

    for qid, hits in hits_by_qid.items():
        question = questions[qid]
        rels = relevance(hits, question)

        our_hits.append(hit_at_k(rels, 5))
        our_mrrs.append(mrr(rels))
        our_ndcgs.append(ndcg_at_k(rels, 5))

        qrels_dict[qid] = {
            hit.chunk.chunk_id: 1 for hit, rel in zip(hits, rels, strict=True) if rel == 1
        }
        run_dict[qid] = {hit.chunk.chunk_id: hit.score for hit in hits}

    our_hit_5 = sum(our_hits) / len(questions)
    our_mrr = sum(our_mrrs) / len(questions)
    our_ndcg_5 = sum(our_ndcgs) / len(questions)

    ranx_scores = evaluate(
        Qrels(qrels_dict),
        Run(run_dict),
        ["hit_rate@5", "mrr", "ndcg@5"],
    )

    # Sanity-check that we are comparing non-trivial fractional averages.
    assert 0.0 < our_hit_5 < 1.0
    assert 0.0 < our_mrr < 1.0
    assert 0.0 < our_ndcg_5 < 1.0

    # Our recall counts evidence items and ranx's counts relevant chunks, so they differ
    # whenever multiple chunks match one evidence item (or vice versa) and are not compared.
    assert our_hit_5 == pytest.approx(ranx_scores["hit_rate@5"], abs=1e-9)
    assert our_mrr == pytest.approx(ranx_scores["mrr"], abs=1e-9)
    assert our_ndcg_5 == pytest.approx(ranx_scores["ndcg@5"], abs=1e-9)
