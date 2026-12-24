"""Compare dense retrieval with FAISS exact inner-product search."""

import faiss
import numpy as np

from rag.ret.retrieve import DenseIndex
from rag.schema import Chunk


def test_faiss_parity():
    rng = np.random.default_rng(42)
    dim = 384
    k = 5
    # Use reproducible unit vectors while real embeddings and dev questions are pending.
    vectors = rng.standard_normal((128, dim), dtype=np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    query_vectors = rng.standard_normal((50, dim), dtype=np.float32)
    query_vectors /= np.linalg.norm(query_vectors, axis=1, keepdims=True)
    chunks = [
        Chunk(
            chunk_id=f"report:p{page}:c0000",
            doc_id="report",
            text=f"page {page}",
            page_start=page,
            page_end=page,
            n_tokens=2,
            chunker="fixed",
        )
        for page in range(1, len(vectors) + 1)
    ]
    dense_index = DenseIndex.build(chunks, vectors, "test-model")

    index = faiss.IndexFlatIP(dim)
    index.add(vectors)
    faiss_scores, faiss_rows = index.search(query_vectors, k)

    for query_number, query in enumerate(query_vectors):
        hits = dense_index.search(query, k)
        expected_ids = [chunks[row].chunk_id for row in faiss_rows[query_number]]
        assert [hit.chunk.chunk_id for hit in hits] == expected_ids, f"query {query_number}"
        np.testing.assert_allclose(
            [hit.score for hit in hits],
            faiss_scores[query_number],
            atol=1e-5,
            rtol=0,
            err_msg=f"query {query_number}",
        )
