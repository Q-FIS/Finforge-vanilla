"""Benchmark exact top-20 search. Run with `uv run python scripts/search_speed.py`."""

import platform
import time
from collections.abc import Callable

import faiss
import numpy as np
from threadpoolctl import threadpool_limits

from rag.ret.retrieve import DenseIndex
from rag.schema import Chunk

DIMENSIONS = 384
SEARCHES = 100
K = 20
SEED = 42
SIZES = (1_000, 10_000, 100_000, 1_000_000)


def unit_vectors(rng: np.random.Generator, count: int) -> np.ndarray:
    """Normalize in blocks to bound the workspace at one million vectors."""
    vectors = rng.standard_normal((count, DIMENSIONS), dtype=np.float32)
    for start in range(0, count, 10_000):
        block = vectors[start : start + 10_000]
        block /= np.linalg.norm(block, axis=1, keepdims=True)
    return vectors


def measure_searches(search: Callable, queries: np.ndarray) -> tuple[float, float]:
    """Warm up, then time each query separately in milliseconds."""
    for query in queries[:5]:
        search(query)
    durations_ms = []
    for query in queries:
        start = time.perf_counter()
        search(query)
        durations_ms.append((time.perf_counter() - start) * 1_000)
    median, p95 = np.percentile(durations_ms, [50, 95])
    return median, p95


def benchmark_dense(vectors: np.ndarray, queries: np.ndarray) -> None:
    n = len(vectors)
    vector_bytes = vectors.nbytes
    # Search ranks vector rows. Only the final Hit objects need chunk metadata.
    chunks = [Chunk("synthetic", "benchmark", "", 1, 1, 0, "fixed")] * n

    start = time.perf_counter()
    dense = DenseIndex.build(chunks, vectors, "synthetic")
    build_ms = (time.perf_counter() - start) * 1_000
    median, p95 = measure_searches(lambda q: dense.search(q, K), queries)
    print(
        f"| {n:,} | DenseIndex | {vector_bytes:,} | {build_ms:.4f} | {median:.3f} | {p95:.3f} |",
        flush=True,
    )


def benchmark_size(n: int, queries: np.ndarray) -> None:
    vectors = unit_vectors(np.random.default_rng(SEED), n)
    benchmark_dense(vectors, queries)
    vector_bytes = vectors.nbytes
    start = time.perf_counter()
    flat = faiss.IndexFlatIP(DIMENSIONS)
    flat.add(vectors)
    build_ms = (time.perf_counter() - start) * 1_000
    del vectors  # FAISS now owns a copy.
    median, p95 = measure_searches(lambda q: flat.search(q, K), queries[:, None, :])
    print(
        f"| {n:,} | IndexFlatIP | {vector_bytes:,} | {build_ms:.4f} | {median:.3f} | {p95:.3f} |",
        flush=True,
    )


def main() -> None:
    print(
        f"{platform.system()} {platform.machine()}, Python {platform.python_version()}, "
        f"NumPy {np.__version__}, FAISS {faiss.__version__}, one search thread\n"
    )
    print("| Chunks | Index | Vector bytes | Build (ms) | Median (ms) | p95 (ms) |")
    print("| ---: | --- | ---: | ---: | ---: | ---: |")
    faiss.omp_set_num_threads(1)
    with threadpool_limits(limits=1, user_api="blas"):
        queries = unit_vectors(np.random.default_rng(SEED + 1), SEARCHES)
        for n in SIZES:
            benchmark_size(n, queries)


if __name__ == "__main__":
    main()
