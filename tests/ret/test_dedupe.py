from rag.ret.filters import dedupe
from rag.schema import Chunk, Hit


def _hit(chunk_id, text, rank, doc_id="d1", score=1.0):
    chunk = Chunk(
        chunk_id=chunk_id,
        doc_id=doc_id,
        text=text,
        page_start=1,
        page_end=1,
        n_tokens=5,
        chunker="fixed",
    )
    return Hit(chunk=chunk, score=score, rank=rank, method="dense")


SHARED = " ".join(f"word{i}" for i in range(8))
BETTER = SHARED + " alpha beta"  # 10 words
OVERLAP = SHARED + " gamma delta"  # 8 of its 10 words are in BETTER = 80%
OTHER = "completely different sentence about dividends and cash flow"


def test_overlapping_hit_is_dropped():
    out = dedupe([_hit("a", BETTER, 1), _hit("b", OVERLAP, 2)])
    assert [h.chunk.chunk_id for h in out] == ["a"]


def test_different_texts_both_stay():
    out = dedupe([_hit("a", BETTER, 1), _hit("b", OTHER, 2)])
    assert [h.chunk.chunk_id for h in out] == ["a", "b"]


def test_same_text_in_different_documents_both_stay():
    out = dedupe([_hit("a", BETTER, 1, doc_id="d1"), _hit("b", BETTER, 2, doc_id="d2")])
    assert len(out) == 2


def test_ranks_start_at_one_with_no_gaps():
    hits = [_hit("a", BETTER, 1), _hit("b", OVERLAP, 2), _hit("c", OTHER, 3)]
    out = dedupe(hits)
    assert [h.rank for h in out] == [1, 2]
    assert [h.chunk.chunk_id for h in out] == ["a", "c"]


def test_better_hit_is_the_one_kept():
    out = dedupe([_hit("best", BETTER, 1), _hit("worse", OVERLAP, 2)])
    assert out[0].chunk.chunk_id == "best"


def test_empty_list():
    assert dedupe([]) == []


def test_logs_dropped_ids(caplog):
    with caplog.at_level("INFO"):
        dedupe([_hit("a", BETTER, 1), _hit("b", OVERLAP, 2)])
    assert "b" in caplog.text
