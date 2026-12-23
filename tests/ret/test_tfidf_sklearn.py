import numpy as np
import pytest
from sklearn.feature_extraction.text import TfidfVectorizer

from rag.ret.tfidf import TfidfIndex, tokenize
from rag.schema import Chunk


def make_chunk(chunk_id: str, text: str) -> Chunk:
    """Create a Chunk object for testing."""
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
def chunks():
    """Provide a small collection of test documents."""
    texts = [
        "revenue increased significantly during the year",
        "profit margins improved due to lower costs",
        "company reported revenue and net profit growth",
        "operating expenses increased during the year",
        "cash flow from operating activities remained strong",
        "total assets increased compared with previous year",
        "the company reduced its debt significantly",
        "net profit declined due to higher expenses",
        "revenue growth was driven by domestic sales",
        "capital expenditure increased during the year",
        "cash reserves remained stable throughout the year",
        "the company reported strong operating performance",
        "debt reduction improved the balance sheet",
        "sales increased while operating costs declined",
        "profit growth reflected improved business performance",
    ]

    return [make_chunk(f"C{i + 1}", text) for i, text in enumerate(texts)]


@pytest.fixture
def sklearn_vectorizer():
    """Configure sklearn to use our tokenizer."""
    return TfidfVectorizer(
        tokenizer=tokenize,
        lowercase=False,
        token_pattern=None,
        smooth_idf=True,
        norm="l2",
    )


def test_tfidf_weights_match_sklearn(chunks, sklearn_vectorizer):
    """Check whether our TF-IDF weights match sklearn."""

    # Build our handwritten TF-IDF index.
    our_index = TfidfIndex.build(chunks)

    # Build sklearn's TF-IDF matrix using the same documents.
    sklearn_matrix = sklearn_vectorizer.fit_transform([chunk.text for chunk in chunks])

    # Compare every word weight in every document.
    for chunk_number, our_vector in enumerate(our_index.vectors):
        for word, our_weight in our_vector.items():
            sklearn_weight = sklearn_matrix[
                chunk_number,
                sklearn_vectorizer.vocabulary_[word],
            ]

            assert our_weight == pytest.approx(
                sklearn_weight,
                abs=1e-6,
            ), (
                f"Weight mismatch for word {word!r} "
                f"in chunk {chunks[chunk_number].chunk_id}: "
                f"ours={our_weight}, sklearn={sklearn_weight}"
            )


def test_top_10_retrieval_matches_sklearn(chunks, sklearn_vectorizer):
    """Check whether our retrieval rankings match sklearn."""

    # Build our handwritten TF-IDF index.
    our_index = TfidfIndex.build(chunks)

    # Fit sklearn on the same documents.
    sklearn_matrix = sklearn_vectorizer.fit_transform([chunk.text for chunk in chunks])

    # Twenty test queries.
    questions = [
        "revenue growth",
        "net profit",
        "operating expenses",
        "cash flow",
        "total assets",
        "company debt",
        "sales growth",
        "capital expenditure",
        "cash reserves",
        "operating performance",
        "balance sheet",
        "profit margins",
        "domestic sales",
        "business performance",
        "debt reduction",
        "higher expenses",
        "reduced debt",
        "cash operating activities",
        "revenue increased",
        "costs and expenses",
    ]

    for question in questions:
        # Retrieve results using our implementation.
        our_hits = our_index.search(question, k=10)

        # Transform the query using sklearn's fitted vocabulary and IDF.
        query_vector = sklearn_vectorizer.transform([question])

        # Calculate similarity between the query and every document.
        sklearn_scores = (sklearn_matrix @ query_vector.T).toarray().ravel()

        # Sort by descending score, preserving document order for ties.
        sklearn_top_10 = np.argsort(
            -sklearn_scores,
            kind="stable",
        )[:10]

        # Extract our retrieved chunk IDs.
        our_top_10 = [hit.chunk.chunk_id for hit in our_hits]

        # Extract sklearn's retrieved chunk IDs.
        sklearn_top_10_ids = [chunks[i].chunk_id for i in sklearn_top_10]

        # Both implementations should return identical rankings.
        assert our_top_10 == sklearn_top_10_ids, (
            f"Ranking mismatch for query: {question!r}\n"
            f"Our ranking: {our_top_10}\n"
            f"Sklearn ranking: {sklearn_top_10_ids}"
        )
