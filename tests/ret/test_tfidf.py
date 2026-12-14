import math

import numpy as np
import pytest

from rag.ret.tfidf import TfidfIndex
from rag.schema import Chunk


def make_chunk(chunk_id: str, text: str) -> Chunk:
    return Chunk(
        chunk_id=chunk_id,
        doc_id="test_doc",
        text=text,
        page_start=1,
        page_end=1,
        n_tokens=10,
        chunker="fixed",
    )


@pytest.fixture
def tiny_chunks():
    return [
        make_chunk("C1", "revenue increased revenue"),
        make_chunk("C2", "revenue profit increased"),
        make_chunk("C3", "profit declined"),
    ]


def test_df_and_idf(tiny_chunks):
    index = TfidfIndex.build(tiny_chunks)

    assert index.df["revenue"] == 2
    assert index.df["increased"] == 2
    assert index.df["profit"] == 2
    assert index.df["declined"] == 1

    n = 3

    expected_revenue_idf = math.log((n + 1) / (2 + 1)) + 1
    expected_declined_idf = math.log((n + 1) / (1 + 1)) + 1

    assert index.idf["revenue"] == pytest.approx(expected_revenue_idf)
    assert index.idf["declined"] == pytest.approx(expected_declined_idf)


def test_common_word_has_lower_idf(tiny_chunks):
    index = TfidfIndex.build(tiny_chunks)

    assert index.idf["revenue"] < index.idf["declined"]


def test_vectors_are_normalized(tiny_chunks):
    index = TfidfIndex.build(tiny_chunks)

    for vector in index.vectors:
        norm = math.sqrt(sum(weight**2 for weight in vector.values()))

        assert norm == pytest.approx(1.0)


def test_search_ranking(tiny_chunks):
    index = TfidfIndex.build(tiny_chunks)

    hits = index.search("revenue profit", k=3)

    assert [hit.chunk.chunk_id for hit in hits] == ["C2", "C1", "C3"]
    assert [hit.rank for hit in hits] == [1, 2, 3]
    assert all(hit.method == "tfidf" for hit in hits)


def test_search_respects_k(tiny_chunks):
    index = TfidfIndex.build(tiny_chunks)

    hits = index.search("revenue profit", k=2)

    assert len(hits) == 2
    assert [hit.rank for hit in hits] == [1, 2]


def test_allowed_filter(tiny_chunks):
    index = TfidfIndex.build(tiny_chunks)

    allowed = np.array([True, False, True])

    hits = index.search("revenue profit", k=3, allowed=allowed)

    assert [hit.chunk.chunk_id for hit in hits] == ["C1", "C3"]
    assert [hit.rank for hit in hits] == [1, 2]
