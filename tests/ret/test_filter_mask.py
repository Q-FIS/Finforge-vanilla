import numpy as np

from rag.ret.filters import allowed_mask
from rag.schema import Chunk, Filters


def _chunk(i, company, fy, basis):
    return Chunk(
        chunk_id=f"d:p{i}:c{i:04d}",
        doc_id="d",
        text=f"text {i}",
        page_start=i,
        page_end=i,
        n_tokens=5,
        chunker="fixed",
        company=company,
        fy=fy,
        basis=basis,
    )


CHUNKS = [
    _chunk(1, "acme", "FY2025", "consolidated"),
    _chunk(2, "acme", "FY2024", "standalone"),
    _chunk(3, "infosys", "FY2025", "standalone"),
    _chunk(4, "acme", "FY2025", "standalone"),
    _chunk(5, "acme", "FY2025", "standalone"),
    _chunk(6, "infosys", "FY2024", "consolidated"),
]


def _list(mask):
    return mask.tolist()


def test_no_filters_all_true():
    assert _list(allowed_mask(CHUNKS, Filters())) == [True] * 6


def test_company_only():
    m = allowed_mask(CHUNKS, Filters(company="acme"))
    assert _list(m) == [True, True, False, True, True, False]


def test_fy_only():
    m = allowed_mask(CHUNKS, Filters(fy="FY2025"))
    assert _list(m) == [True, False, True, True, True, False]


def test_basis_only():
    m = allowed_mask(CHUNKS, Filters(basis="standalone"))
    assert _list(m) == [False, True, True, True, True, False]


def test_all_three_together():
    m = allowed_mask(CHUNKS, Filters(company="acme", fy="FY2025", basis="standalone"))
    assert _list(m) == [False, False, False, True, True, False]


def test_company_and_basis_matches_example():
    m = allowed_mask(CHUNKS, Filters(company="acme", basis="standalone"))
    assert _list(m) == [False, True, False, True, True, False]


def test_filter_matching_nothing_gives_all_false():
    m = allowed_mask(CHUNKS, Filters(company="tcs"))
    assert _list(m) == [False] * 6


def test_empty_chunk_list_gives_empty_array():
    m = allowed_mask([], Filters(company="acme"))
    assert isinstance(m, np.ndarray)
    assert m.shape == (0,)


def test_mask_dtype_is_bool():
    assert allowed_mask(CHUNKS, Filters()).dtype == bool
