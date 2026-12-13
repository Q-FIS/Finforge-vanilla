# How long does an exact top-20 search take?

With a 100 ms budget for 95% of searches on this machine, **10,000 chunks** was the largest tested size both indexes handled within budget, and both exceeded it at the next measurement of **100,000 chunks**.

| Chunks | Index | Vector bytes | Build (ms) | Median search (ms) | 95th percentile search (ms) |
| ---: | --- | ---: | ---: | ---: | ---: |
| **0 (real corpus in this checkout)** | — | 0 | — | — | — |
| 1,000 | DenseIndex | 1,536,000 | 0.0077 | 0.108 | 0.148 |
| 1,000 | FAISS IndexFlatIP | 1,536,000 | 2.4651 | 0.073 | 0.091 |
| 10,000 | DenseIndex | 15,360,000 | 0.0100 | 0.686 | 0.954 |
| 10,000 | FAISS IndexFlatIP | 15,360,000 | 5.8962 | 0.771 | 1.041 |
| 100,000 | DenseIndex | 153,600,000 | 0.0088 | 11.545 | 110.381 |
| 100,000 | FAISS IndexFlatIP | 153,600,000 | 362.3482 | 48.086 | 148.071 |
| 1,000,000 | DenseIndex | 1,536,000,000 | 6.7871 | 609.616 | 1,063.391 |
| 1,000,000 | FAISS IndexFlatIP | 1,536,000,000 | 3,604.8890 | 582.033 | 977.728 |

The real-corpus row marks the size only. The [registry](../../data/registry.csv) contains just its header, and the configured PDF directory is empty. All timed rows use synthetic vectors.

## How to reproduce the measurements

Run `uv run python scripts/search_speed.py` from the repository root. This run used Windows x64 on an Intel Core i7-13650HX, Python 3.12.10, NumPy 2.5.5 and FAISS 1.16.0, with one search thread per index. Windows reported low available memory and active paging during the million-chunk run.

Both indexes searched the same 384-dimensional unit vectors (seed 42) with the same 100 independently generated unit queries (seed 43). After five warm-up calls per index and size, the script timed each top-20 query separately with `time.perf_counter()`. The timings include returning results to Python.

Build timing starts after the vectors and chunk references are ready. DenseIndex keeps references to its inputs, while FAISS allocates its own storage and copies the vectors during `add`. Vector storage is `N × 384 × 4` bytes per index. Process memory also includes metadata, temporary arrays and, during the FAISS build, the input matrix.
