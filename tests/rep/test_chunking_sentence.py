"""Tests for sentence splitting and sentence-based chunking (REP-06)."""

from __future__ import annotations

import logging

import pytest

from rag.config import ChunkConfig, EmbedConfig
from rag.rep.chunking import chunk_sentences, split_sentences
from rag.rep.tokens import count_tokens
from rag.schema import Block, Document, Page


def _make_doc(pages: list[tuple[int, str, str]]) -> Document:
    """Build a Document from (page_num, status, text) tuples."""
    doc_pages = []
    for page_num, status, text in pages:
        blocks = (
            [Block(text=text, block_type="paragraph", bbox=(0.0, 0.0, 100.0, 20.0), font_size=10.0)]
            if text
            else []
        )
        doc_pages.append(Page(page=page_num, status=status, blocks=blocks))  # type: ignore[arg-type]
    return Document(doc_id="acme_ar_fy2025", source_path="acme.pdf", pages=doc_pages)


SPLIT_CASES = [
    # 1. Basic two sentences
    ("Revenue rose. Profit fell.", ["Revenue rose.", "Profit fell."]),
    # 2. Empty string
    ("", []),
    # 3. Single sentence without trailing space
    ("Revenue rose 20%.", ["Revenue rose 20%."]),
    # 4. Single sentence without ending punctuation
    ("Directors' Report", ["Directors' Report"]),
    # 5. Question mark and exclamation mark
    (
        "Did revenue rise? Yes! Margins improved.",
        ["Did revenue rise?", "Yes!", "Margins improved."],
    ),
    # 6. Rs. and Pvt. Ltd. abbreviations
    (
        "Paid Rs. 3.2 lakh to Acme Pvt. Ltd. in FY2025.",
        ["Paid Rs. 3.2 lakh to Acme Pvt. Ltd. in FY2025."],
    ),
    # 7. Decimal percentage followed by new sentence
    ("Growth was 12.5%. Margins held.", ["Growth was 12.5%.", "Margins held."]),
    # 8. Decimal numbers inside a sentence
    ("EPS rose from 4.25 to 5.50 in FY25.", ["EPS rose from 4.25 to 5.50 in FY25."]),
    # 9. Blank line splits headings / paragraphs without punctuation
    (
        "Directors' Report\n\nYour Directors present...",
        ["Directors' Report", "Your Directors present..."],
    ),
    # 10. Multiple blank lines
    ("Heading\n\n\nBody text.", ["Heading", "Body text."]),
    # 11. Next sentence starts with ₹
    (
        "Revenue grew. ₹1,45,000 crore was recorded.",
        ["Revenue grew.", "₹1,45,000 crore was recorded."],
    ),
    # 12. Next sentence starts with a digit
    ("Profit rose. 2025 was a strong year.", ["Profit rose.", "2025 was a strong year."]),
    # 13. Single newline after period
    ("First sentence.\nSecond sentence.", ["First sentence.", "Second sentence."]),
    # 14. Lowercase after period does not split
    (
        "The margin was strong. and costs fell.",
        ["The margin was strong. and costs fell."],
    ),
    # 15. No. abbreviation
    ("Resolution No. 5 was passed.", ["Resolution No. 5 was passed."]),
    # 16. Co. and Inc. abbreviations
    ("Acme Co. and Beta Inc. merged.", ["Acme Co. and Beta Inc. merged."]),
    # 17. Mr., Ms., Dr. honorifics
    (
        "Mr. Sharma, Ms. Rao, and Dr. Patel attended.",
        ["Mr. Sharma, Ms. Rao, and Dr. Patel attended."],
    ),
    # 18. viz., i.e., e.g. abbreviations
    (
        "Key segments, viz. Retail, i.e. stores, e.g. Mumbai, grew.",
        ["Key segments, viz. Retail, i.e. stores, e.g. Mumbai, grew."],
    ),
    # 19. Initials
    (
        "N. R. Narayana Murthy founded the company.",
        ["N. R. Narayana Murthy founded the company."],
    ),
    # 20. Table-like rows separated by blank lines
    (
        "Revenue | 100\n\nProfit | 20\n\nEPS | 5.0",
        ["Revenue | 100", "Profit | 20", "EPS | 5.0"],
    ),
    # 21. Abbreviation at end of sentence followed by new sentence
    (
        "We paid Acme Ltd. Next year we paid Beta Co.",
        ["We paid Acme Ltd. Next year we paid Beta Co."],
    ),
    # 22. Multiple sentences with ? and ! and ₹
    (
        "What was EBITDA? ₹500 crore! That beat guidance.",
        ["What was EBITDA?", "₹500 crore!", "That beat guidance."],
    ),
]


@pytest.mark.parametrize(("text", "expected"), SPLIT_CASES)
def test_split_sentences(text: str, expected: list[str]) -> None:
    spans = split_sentences(text)
    assert all(
        isinstance(s, int) and isinstance(e, int) and 0 <= s < e <= len(text) for s, e in spans
    )
    assert [text[s:e] for s, e in spans] == expected


def test_chunk_sentences_empty_or_non_ok_pages() -> None:
    doc = _make_doc([(1, "empty", ""), (2, "failed", "Ignored text."), (3, "ok", "")])
    chunks = chunk_sentences(doc, ChunkConfig(strategy="sentence"), EmbedConfig())
    assert chunks == []


def test_chunk_sentences_respects_limit_and_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("rag.rep.chunking.chunk_limit", lambda *_: 8)
    text = "Alpha one two. Beta three four. Gamma five six. Delta seven eight. Epsilon nine ten."
    doc = _make_doc([(1, "ok", text)])
    cfg = ChunkConfig(strategy="sentence", overlap_sentences=1)
    embed = EmbedConfig()

    chunks = chunk_sentences(doc, cfg, embed)
    assert len(chunks) >= 3

    sentence_texts = [text[s:e] for s, e in split_sentences(text)]
    for idx, chunk in enumerate(chunks):
        assert chunk.chunker == "sentence"
        assert chunk.doc_id == "acme_ar_fy2025"
        assert chunk.chunk_id == f"acme_ar_fy2025:p{chunk.page_start}:c{idx:04d}"
        assert chunk.n_tokens <= 8
        assert count_tokens(chunk.text, embed.model) == chunk.n_tokens
        assert any(chunk.text.startswith(s) for s in sentence_texts)
        assert any(chunk.text.endswith(s) for s in sentence_texts)


def test_chunk_sentences_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("rag.rep.chunking.chunk_limit", lambda *_: 4)
    text = "One two. Three four. Five six. Seven eight."
    doc = _make_doc([(1, "ok", text)])

    chunks_overlap_1 = chunk_sentences(
        doc, ChunkConfig(strategy="sentence", overlap_sentences=1), EmbedConfig()
    )
    assert len(chunks_overlap_1) == 3
    assert chunks_overlap_1[0].text == "One two. Three four."
    assert chunks_overlap_1[1].text == "Three four. Five six."
    assert chunks_overlap_1[2].text == "Five six. Seven eight."

    chunks_overlap_0 = chunk_sentences(
        doc, ChunkConfig(strategy="sentence", overlap_sentences=0), EmbedConfig()
    )
    assert len(chunks_overlap_0) == 2
    assert chunks_overlap_0[0].text == "One two. Three four."
    assert chunks_overlap_0[1].text == "Five six. Seven eight."


def test_chunk_sentences_oversized_sentence_splits_and_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("rag.rep.chunking.chunk_limit", lambda *_: 5)
    long_sentence = "word1 word2 word3 word4 word5 word6 word7 word8 word9 word10 word11."
    doc = _make_doc([(1, "ok", long_sentence)])

    with caplog.at_level(logging.WARNING):
        chunks = chunk_sentences(
            doc, ChunkConfig(strategy="sentence", overlap_tokens=0), EmbedConfig()
        )

    assert len(chunks) == 3
    assert all(c.n_tokens <= 5 for c in chunks)
    assert all(c.chunker == "sentence" for c in chunks)
    assert any(long_sentence[:50] in rec.message for rec in caplog.records)


def test_chunk_sentences_multipage_spans(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("rag.rep.chunking.chunk_limit", lambda *_: 20)
    doc = _make_doc(
        [
            (1, "ok", "Page one sentence."),
            (2, "no_text_layer", ""),
            (3, "ok", "Page three sentence."),
        ]
    )
    chunks = chunk_sentences(doc, ChunkConfig(strategy="sentence"), EmbedConfig())
    assert len(chunks) == 1
    assert chunks[0].page_start == 1
    assert chunks[0].page_end == 3
    assert chunks[0].chunk_id == "acme_ar_fy2025:p1:c0000"
