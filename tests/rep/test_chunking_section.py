"""REP-08: the section chunker splits at headings and keeps tables in one piece.

The parser (REP-01), cleaner (REP-02) and heading finder (REP-07) are not on
main yet, so `fixture_doc` reads the fixture with raw PyMuPDF and takes the
headings and running headers from the expected.json file.

The limits below are in words, so the token counter is pinned to words here:
these tests keep working when REP-04 brings in the real tokenizer.
"""

import copy
import json
import logging
import re
from pathlib import Path

import pymupdf
import pytest

from rag.config import ChunkConfig, EmbedConfig
from rag.match import normalize
from rag.rep import chunking
from rag.rep.chunking import chunk_document, chunk_sections
from rag.schema import Block, Document, Page

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF = FIXTURES / "acme_ar_fy2025.pdf"
EXPECTED = json.loads((FIXTURES / "acme_ar_fy2025.expected.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def tokens_are_words(monkeypatch):
    monkeypatch.setattr(chunking, "count_tokens", lambda text, model: len(text.split()))
    monkeypatch.setattr(
        chunking,
        "token_offsets",
        lambda text, model: [m.span() for m in re.finditer(r"\S+", text)],
    )
    monkeypatch.setattr(chunking, "chunk_limit", lambda model, prefix="": 510 - len(prefix.split()))


# --- helpers ---------------------------------------------------------------


def block(text: str, block_type: str = "paragraph") -> Block:
    return Block(text=text, block_type=block_type, bbox=(0, 0, 0, 0), font_size=10.0)


def heading(text: str) -> Block:
    return block(text, "heading")


def table(*rows: str) -> Block:
    return block("\n".join(rows), "table")


def words(count: int, prefix: str = "w") -> str:
    return " ".join(f"{prefix}{i}" for i in range(count))


def make_doc(*pages: list[Block]) -> Document:
    return Document("acme", "acme.pdf", [Page(n, "ok", b) for n, b in enumerate(pages, start=1)])


def run(doc: Document, max_tokens: int = 512, **embed):
    return chunk_sections(doc, ChunkConfig(max_tokens=max_tokens), EmbedConfig(**embed))


def texts(chunks) -> list[str]:
    return [c.text for c in chunks]


@pytest.fixture
def fixture_doc() -> Document:
    headings = {normalize(h) for h in EXPECTED["headings"]}
    pages = []
    with pymupdf.open(PDF) as pdf:
        for pdf_page, expected in zip(pdf, EXPECTED["pages"], strict=True):
            raw = sorted(pdf_page.get_text("blocks"), key=lambda b: (b[1], b[0]))
            found = [b[4].strip() for b in raw if b[6] == 0]
            blocks = [
                block(t, "heading" if normalize(t) in headings else "paragraph")
                for t in found
                if t and t not in expected["header_footer"]
            ]
            pages.append(Page(expected["page"], expected["status"], blocks))
    return Document(EXPECTED["doc_id"], str(PDF), pages)


# --- the fixture report ----------------------------------------------------


def test_fixture_statement_is_one_chunk_under_its_heading(fixture_doc):
    (chunk,) = [c for c in run(fixture_doc) if c.page_start == 3]
    for text in ("Revenue from operations", "1,45,000", "Profit for the year", "18,200"):
        assert text in chunk.text
    assert chunk.section_path == [
        "Consolidated Statement of Profit and Loss for the year ended March 31, 2025"
    ]
    assert chunk.chunk_id == "acme_ar_fy2025:p3:c0002"
    assert chunk.doc_id == "acme_ar_fy2025"
    assert chunk.chunker == "section"
    assert chunk.page_end == 3


@pytest.mark.parametrize("max_tokens", [1, 5, 32, 512])
def test_fixture_limit_exact_text_and_repeatable(fixture_doc, max_tokens):
    before = copy.deepcopy(fixture_doc)
    chunks = run(fixture_doc, max_tokens)
    pages = {p.page: p.text for p in fixture_doc.pages}
    for chunk in chunks:
        assert chunk.n_tokens == len(chunk.text.split()) <= max_tokens
        assert chunk.text in pages[chunk.page_start]
    # no word is lost, repeated or moved
    assert " ".join(texts(chunks)).split() == " ".join(pages.values()).split()
    assert len({c.chunk_id for c in chunks}) == len(chunks)
    assert run(fixture_doc, max_tokens) == chunks
    assert fixture_doc == before  # the input is not changed


# --- headings and sections -------------------------------------------------


def test_heading_closes_the_chunk_and_starts_the_next():
    chunks = run(make_doc([block("intro"), heading("A"), block("a"), heading("B\nb"), block("x")]))
    assert texts(chunks) == ["intro", "A\n\na", "B\nb\n\nx"]
    assert [c.section_path for c in chunks] == [[], ["A"], ["B b"]]


def test_headings_in_a_row_share_a_chunk():
    chunks = run(make_doc([heading("Notes"), heading("Note 32"), block("text")]))
    assert texts(chunks) == ["Notes\n\nNote 32\n\ntext"]
    assert chunks[0].section_path == ["Note 32"]


def test_page_break_closes_the_chunk_but_keeps_the_section():
    doc = make_doc([heading("A"), block("one")], [block("not ok")], [block("three")])
    doc.pages[1].status = "failed"
    chunks = run(doc)
    assert texts(chunks) == ["A\n\none", "three"]
    assert [c.section_path for c in chunks] == [["A"], ["A"]]
    assert [c.chunk_id for c in chunks] == ["acme:p1:c0000", "acme:p3:c0001"]


@pytest.mark.parametrize("doc", [make_doc(), make_doc([]), make_doc([block(" \n ")])])
def test_nothing_to_chunk(doc):
    assert run(doc) == []


# --- the token limit -------------------------------------------------------


def test_overflow_starts_another_chunk_in_the_same_section():
    doc = make_doc([heading("A"), block(words(4, "x")), block(words(5, "y")), block("z")])
    chunks = run(doc, max_tokens=5)  # "A" + x is exactly 5
    assert texts(chunks) == ["A\n\n" + words(4, "x"), words(5, "y"), "z"]
    assert all(c.section_path == ["A"] for c in chunks)


def test_oversized_paragraph_is_cut_into_exact_pieces(caplog):
    text = "one  two\nthree four   five six seven"
    doc = make_doc([heading("A"), block(text), block("after")])
    with caplog.at_level(logging.WARNING):
        chunks = run(doc, max_tokens=3)
    assert texts(chunks) == ["A", "one  two\nthree", "four   five six", "seven\n\nafter"]
    assert all(c.section_path == ["A"] for c in chunks)
    assert "one  two" in caplog.text


def test_figures_are_not_cut_in_half(monkeypatch):
    """With sub-word tokens, as in the real tokenizer, cuts still fall on spaces."""

    def pieces(text, model):
        return [m.span() for m in re.finditer(r"\w+|[^\w\s]", text)]

    monkeypatch.setattr(chunking, "token_offsets", pieces)
    monkeypatch.setattr(chunking, "count_tokens", lambda text, model: len(pieces(text, model)))
    chunks = run(make_doc([block("grew to 1,45,000 crore")]), max_tokens=6)
    assert texts(chunks) == ["grew to", "1,45,000 crore"]
    # a "word" that can't fit anywhere has to be cut, and must not loop for ever
    assert texts(run(make_doc([block("1,45,000")]), max_tokens=2)) == ["1,", "45,", "000"]


def test_prefix_lowers_the_limit_and_no_room_is_an_error():
    doc = make_doc([block(words(20))])
    assert max(c.n_tokens for c in run(doc, passage_prefix=words(505))) == 5
    with pytest.raises(ValueError, match="limit"):
        run(doc, passage_prefix=words(510))


# --- tables ----------------------------------------------------------------

HEADER = "Particulars FY2025"
ROWS = ["Revenue 1,45,000", "Expenses 1,10,000", "Profit 18,200"]


def test_table_at_exactly_the_limit_stays_whole():
    doc = make_doc([heading("P&L"), block("before it"), table(HEADER, *ROWS), block("after")])
    chunks = run(doc, max_tokens=8)
    assert texts(chunks) == ["P&L\n\nbefore it", "\n".join([HEADER, *ROWS]), "after"]
    assert [c.is_table for c in chunks] == [False, True, False]


@pytest.mark.parametrize("limit, rows_per_part", [(7, [2, 1]), (4, [1, 1, 1])])
def test_oversized_table_splits_between_rows_and_repeats_the_header(limit, rows_per_part):
    doc = make_doc([heading("P&L"), table(HEADER, *ROWS), block("after")])
    first, *parts, last = run(doc, max_tokens=limit)
    assert (first.text, last.text) == ("P&L", "after")  # never mixed into a part
    assert [p.text.split("\n")[0] for p in parts] == [HEADER] * len(rows_per_part)
    assert [len(p.text.split("\n")) - 1 for p in parts] == rows_per_part
    assert [row for p in parts for row in p.text.split("\n")[1:]] == ROWS
    assert all(p.n_tokens <= limit and p.is_table for p in parts)
    assert all(p.section_path == ["P&L"] for p in parts)


def test_several_tables_on_a_page_keep_their_order():
    doc = make_doc([table(HEADER, *ROWS), table("H 1", "a 2"), table(HEADER, "b 3")])
    chunks = run(doc, max_tokens=6)
    assert texts(chunks) == [
        "\n".join([HEADER, *ROWS[:2]]),
        "\n".join([HEADER, ROWS[2]]),
        "H 1\na 2",
        f"{HEADER}\nb 3",
    ]


def test_table_that_is_only_a_header():
    assert texts(run(make_doc([table(HEADER)]))) == [HEADER]
    assert texts(run(make_doc([table("h1 h2 h3")]), max_tokens=2)) == ["h1 h2", "h3"]


def test_header_too_big_to_repeat_is_not_repeated():
    chunks = run(make_doc([table("h1 h2 h3", "a 1", "b 2")]), max_tokens=4)
    assert texts(chunks) == ["h1 h2 h3", "a 1\nb 2"]


def test_row_too_big_for_any_chunk_is_cut_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        chunks = run(make_doc([table("H", "a 1", words(5), "b 2")]), max_tokens=3)
    assert texts(chunks) == ["H\na 1", "w0 w1 w2", "w3 w4", "H\nb 2"]
    assert "w0 w1" in caplog.text


def test_section_is_the_default_strategy():
    doc = make_doc([heading("A"), block("a")])
    assert [c.chunker for c in chunk_document(doc, ChunkConfig(), EmbedConfig())] == ["section"]
