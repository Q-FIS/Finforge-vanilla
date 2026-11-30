"""Keyword search with TF-IDF, written by hand.

Owner: T1        Issues: RET-01, RET-02 (issues/RET-01.md, issues/RET-02.md)

TF-IDF scores a chunk higher when it contains the question's words,
especially rare words. It is our baseline next to the embedding search.

STUB: search() returns the first k chunks with score 0.
"""

from __future__ import annotations

import math
import re
from collections import Counter

import numpy as np

from rag.schema import Chunk, Hit

_STOPWORDS = {
    "the",
    "of",
    "and",
    "a",
    "an",
    "in",
    "to",
    "for",
    "was",
    "is",
    "on",
    "by",
    "with",
    "as",
    "at",
}

_TOKEN_PATTERN = (
    r"\d{4}-\d{2}"
    r"|\d[\d,]*(?:\.\d+)?"
    r"|[a-z][a-z0-9]*"
    r"|₹|%"
)


def tokenize(text: str, remove_stopwords: bool = False) -> list[str]:
    """Tokenize text while preserving financial terms and numbers."""
    text = text.lower()
    tokens = re.findall(_TOKEN_PATTERN, text)

    tokens = [token.rstrip(",") for token in tokens]

    if remove_stopwords:
        tokens = [token for token in tokens if token not in _STOPWORDS]

    return tokens


class TfidfIndex:
    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks
        self.vocabulary: set[str] = set()
        self.df: Counter[str] = Counter()
        self.idf: dict[str, float] = {}
        self.vectors: list[dict[str, float]] = []

    @classmethod
    def build(cls, chunks: list[Chunk]) -> TfidfIndex:
        """Build the index from all chunks."""
        index = cls(chunks)

        tokenized_chunks = [tokenize(chunk.text) for chunk in chunks]

        for tokens in tokenized_chunks:
            index.df.update(set(tokens))

        index.vocabulary = set(index.df.keys())

        # Calculating IDF
        n = len(chunks)

        index.idf = {word: math.log((n + 1) / (df + 1)) + 1 for word, df in index.df.items()}

        # Calculating raw vectors
        raw_vectors = []

        for tokens in tokenized_chunks:
            tf = Counter(tokens)

            vector = {word: count * index.idf[word] for word, count in tf.items()}

            raw_vectors.append(vector)

        # normalizing
        for vector in raw_vectors:
            norm = math.sqrt(sum(weight**2 for weight in vector.values()))

            if norm > 0:
                vector = {word: weight / norm for word, weight in vector.items()}

            index.vectors.append(vector)

        return index
        # return cls(chunks)  # STUB(RET-02): nothing is computed yet

    def search(self, query: str, k: int, allowed: np.ndarray | None = None) -> list[Hit]:
        """The k chunks most similar to `query`, best first.

        `allowed` is an optional list of True/False, one per chunk. When it
        is given, only chunks marked True may be returned (filtering).
        """
        query_tokens = tokenize(query)
        query_tf = Counter(query_tokens)

        query_vector = {
            word: count * self.idf[word] for word, count in query_tf.items() if word in self.idf
        }

        norm = math.sqrt(sum(weight**2 for weight in query_vector.values()))

        if norm > 0:
            query_vector = {word: weight / norm for word, weight in query_vector.items()}

        # Calculating Scores
        scores = []

        for chunk_vector in self.vectors:
            score = sum(
                query_vector[word] * chunk_vector[word]
                for word in query_vector
                if word in chunk_vector
            )

            scores.append(score)

        # Allowed and top k
        ranked_indices = [i for i in range(len(self.chunks)) if allowed is None or allowed[i]]

        ranked_indices.sort(key=lambda i: scores[i], reverse=True)

        ranked_indices = ranked_indices[:k]

        # hits = []
        # for i, chunk in enumerate(self.chunks):  # STUB(RET-02): no scoring yet
        #     if allowed is not None and not allowed[i]:
        #         continue
        #     hits.append(Hit(chunk=chunk, score=0.0, rank=len(hits) + 1, method="tfidf"))
        #     if len(hits) == k:
        #         break

        hits = [
            Hit(
                chunk=self.chunks[i],
                score=float(scores[i]),
                rank=rank,
                method="tfidf",
            )
            for rank, i in enumerate(ranked_indices, start=1)
        ]

        return hits
