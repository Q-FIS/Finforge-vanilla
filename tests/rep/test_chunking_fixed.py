"""Tests for REP-05 fixed-size overlapping token chunking."""

import pytest

from rag.config import ChunkConfig, EmbedConfig
from rag.rep.chunking import chunk_fixed
from rag.rep.tokens import chunk_limit, token_offsets
from rag.schema import Block, Document, Page

MODEL = "BAAI/bge-small-en-v1.5"


def make_page(page_number: int, text: str) -> Page:
    """Create a page containing the supplied text."""
    blocks = []

    if text:
        blocks.append(
            Block(
                text=text,
                block_type="paragraph",
                bbox=(0.0, 0.0, 100.0, 20.0),
                font_size=10.0,
            )
        )

    return Page(
        page=page_number,
        status="ok",
        blocks=blocks,
    )


def make_document(text: str, doc_id: str = "test_doc") -> Document:
    """Create a one-page document."""
    return Document(
        doc_id=doc_id,
        source_path="",
        pages=[make_page(1, text)],
    )


def get_token_texts(text: str) -> list[str]:
    """Extract token text using the project's token offsets."""
    offsets = token_offsets(text, MODEL)
    return [text[start:end] for start, end in offsets]


@pytest.mark.parametrize("max_tokens", [32, 64, 512])
def test_chunks_do_not_exceed_token_limit(max_tokens: int) -> None:
    """Every chunk must stay within the effective token limit."""
    text = " ".join(f"token{i}" for i in range(1200))
    doc = make_document(text)

    cfg = ChunkConfig(
        strategy="fixed",
        max_tokens=max_tokens,
        overlap_tokens=5,
    )
    embed = EmbedConfig(model=MODEL)

    limit = min(
        cfg.max_tokens,
        chunk_limit(embed.model, embed.passage_prefix),
    )

    chunks = chunk_fixed(doc, cfg, embed)

    assert chunks
    assert all(chunk.n_tokens <= limit for chunk in chunks)


def test_neighbouring_chunks_have_exact_overlap() -> None:
    """Adjacent chunks must share exactly overlap_tokens tokens."""
    overlap = 5
    text = " ".join(f"token{i}" for i in range(200))
    doc = make_document(text)

    cfg = ChunkConfig(
        strategy="fixed",
        max_tokens=32,
        overlap_tokens=overlap,
    )
    embed = EmbedConfig(model=MODEL)

    chunks = chunk_fixed(doc, cfg, embed)

    assert len(chunks) > 1

    for previous, current in zip(chunks, chunks[1:], strict=False):
        previous_tokens = get_token_texts(previous.text)
        current_tokens = get_token_texts(current.text)

        assert previous_tokens[-overlap:] == current_tokens[:overlap]


def test_chunk_text_is_preserved_from_original_document() -> None:
    """Chunk text must be an exact substring of the original text."""
    text = " ".join(f"token{i}" for i in range(150))
    doc = make_document(text)

    cfg = ChunkConfig(
        strategy="fixed",
        max_tokens=32,
        overlap_tokens=5,
    )
    embed = EmbedConfig(model=MODEL)

    chunks = chunk_fixed(doc, cfg, embed)

    assert chunks
    assert all(chunk.text in text for chunk in chunks)


def test_chunk_can_cross_page_boundary() -> None:
    """A chunk spanning two pages must record both page numbers."""
    page_one_text = " ".join(f"page1token{i}" for i in range(8))
    page_two_text = " ".join(f"page2token{i}" for i in range(12))

    doc = Document(
        doc_id="two_page_doc",
        source_path="",
        pages=[
            make_page(1, page_one_text),
            make_page(2, page_two_text),
        ],
    )

    cfg = ChunkConfig(
        strategy="fixed",
        max_tokens=10,
        overlap_tokens=2,
    )
    embed = EmbedConfig(model=MODEL)

    chunks = chunk_fixed(doc, cfg, embed)

    assert any(chunk.page_start == 1 and chunk.page_end == 2 for chunk in chunks)


def test_chunk_ids_are_deterministic() -> None:
    """Running the chunker twice must produce identical chunk IDs."""
    text = " ".join(f"token{i}" for i in range(150))
    doc = make_document(text, doc_id="stable_doc")

    cfg = ChunkConfig(
        strategy="fixed",
        max_tokens=32,
        overlap_tokens=5,
    )
    embed = EmbedConfig(model=MODEL)

    first_run = chunk_fixed(doc, cfg, embed)
    second_run = chunk_fixed(doc, cfg, embed)

    assert [chunk.chunk_id for chunk in first_run] == [chunk.chunk_id for chunk in second_run]


def test_empty_document_returns_empty_list() -> None:
    """A document without usable text must produce no chunks."""
    doc = Document(
        doc_id="empty_doc",
        source_path="",
        pages=[
            Page(
                page=1,
                status="empty",
                blocks=[],
            )
        ],
    )

    cfg = ChunkConfig(
        strategy="fixed",
        max_tokens=32,
        overlap_tokens=5,
    )
    embed = EmbedConfig(model=MODEL)

    assert chunk_fixed(doc, cfg, embed) == []
