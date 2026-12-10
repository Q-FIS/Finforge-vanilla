"""Step 3: split a cleaned Document into Chunks.

Owners: R2 ("fixed" and "sentence")    Issues: REP-05, REP-06
        R3 ("section")                  Issue:  REP-08

The config's chunk.strategy picks which chunker runs. Each one is a separate
function below, so R2 and R3 can work on the same file without clashing.

Rules every chunker must follow:
- chunk.text is cut out of the cleaned text exactly (never rewritten);
- no chunk has more tokens than chunk_limit(model, passage_prefix);
- the same input always gives the same chunk ids.

STUB: "fixed" and "sentence" still make one chunk per page.
"""

from __future__ import annotations

import logging
from dataclasses import replace

from rag.config import ChunkConfig, EmbedConfig
from rag.rep.tokens import chunk_limit, count_tokens, token_offsets
from rag.schema import Block, Chunk, Document


def chunk_document(doc: Document, cfg: ChunkConfig, embed: EmbedConfig) -> list[Chunk]:
    """Run the chunker named in cfg.strategy."""
    if cfg.strategy == "fixed":
        return chunk_fixed(doc, cfg, embed)
    if cfg.strategy == "sentence":
        return chunk_sentences(doc, cfg, embed)
    return chunk_sections(doc, cfg, embed)


def chunk_fixed(doc: Document, cfg: ChunkConfig, embed: EmbedConfig) -> list[Chunk]:
    """Windows of cfg.max_tokens tokens, overlapping by cfg.overlap_tokens."""
    return one_chunk_per_page(doc, "fixed", embed)  # STUB(REP-05)


def chunk_sentences(doc: Document, cfg: ChunkConfig, embed: EmbedConfig) -> list[Chunk]:
    """Whole sentences packed up to the limit, never cutting a sentence."""
    return one_chunk_per_page(doc, "sentence", embed)  # STUB(REP-06)


def chunk_sections(doc: Document, cfg: ChunkConfig, embed: EmbedConfig) -> list[Chunk]:
    """A new chunk at every heading; a table is only split if it can't fit in one chunk.

    Chunks also end at every page break, so chunk.text is always an exact piece
    of one page's text. The one exception: the later parts of a split table
    start with a repeated header row.
    """
    limit = min(cfg.max_tokens, chunk_limit(embed.model, embed.passage_prefix))
    if limit <= 0:
        raise ValueError(f"no room for any text: the chunk limit is {limit} tokens")

    chunks: list[Chunk] = []
    section_path: list[str] = []  # kept across pages: a section can continue

    for page in doc.pages:
        if page.status != "ok":
            continue

        groups: list[tuple[list[Block], list[str]]] = []  # (blocks of a chunk, its section path)
        current: list[Block] = []
        for block in page.blocks:
            is_heading = block.block_type == "heading"
            # Headings in a row share a chunk: a title alone is no use as a search hit.
            new_section = is_heading and any(b.block_type != "heading" for b in current)
            if new_section or count_tokens(join_blocks([*current, block]), embed.model) > limit:
                groups.append((current, section_path))
                current = []
            if is_heading:
                # Not nested by font size: in the fixture that would put the 13 pt
                # P&L statement inside the 16 pt "Management Discussion and Analysis".
                section_path = [" ".join(block.text.split())]

            parts = split_block(block, limit, embed.model)
            groups.extend(([part], section_path) for part in parts[:-1])
            current.append(parts[-1])
            if len(parts) > 1 and block.block_type == "table":
                # Text added after a repeated header would not be an exact piece of the page.
                groups.append((current, section_path))
                current = []
        groups.append((current, section_path))

        for blocks, path in groups:
            text = join_blocks(blocks)
            if not text.strip():
                continue
            chunk = Chunk(
                chunk_id=f"{doc.doc_id}:p{page.page}:c{len(chunks):04d}",
                doc_id=doc.doc_id,
                text=text,
                page_start=page.page,
                page_end=page.page,
                n_tokens=count_tokens(text, embed.model),
                chunker="section",
                section_path=list(path),
                is_table=any(b.block_type == "table" for b in blocks),
            )
            chunks.append(chunk)
    return chunks


def join_blocks(blocks: list[Block]) -> str:
    """The text of some blocks in a row, joined the way Page.text does it."""
    return "\n\n".join(b.text for b in blocks)


def split_block(block: Block, limit: int, model: str) -> list[Block]:
    """The block cut into parts of at most `limit` tokens ([block] if it already fits)."""
    if count_tokens(block.text, model) <= limit:
        return [block]
    if block.block_type == "table":
        texts = split_table(block.text, limit, model)
    else:
        texts = split_text(block.text, limit, model)
    return [replace(block, text=text) for text in texts]


def split_table(text: str, limit: int, model: str) -> list[str]:
    """Split a table between rows (lines), each part starting with the header row.

    Staying within the limit comes first, because the embedding model silently
    ignores anything past it. So a row too long to share a part with the header
    goes without it, and a row too long even by itself is cut (with a warning).
    """
    header, *rows = text.split("\n")
    parts = []
    part = header
    for row in rows:
        if count_tokens(f"{part}\n{row}", model) <= limit:
            part = f"{part}\n{row}"
            continue
        parts.append(part)
        with_header = f"{header}\n{row}"
        part = with_header if count_tokens(with_header, model) <= limit else row
    parts.append(part)
    return [piece for part in parts for piece in split_text(part, limit, model)]


def split_text(text: str, limit: int, model: str) -> list[str]:
    """Cut text into exact pieces of at most `limit` tokens, between words if possible."""
    if count_tokens(text, model) <= limit:
        return [text]
    logging.warning("block over %d tokens, cutting it up: %r", limit, text[:50])
    pieces = []
    rest = text.strip()
    while count_tokens(rest, model) > limit:
        end = token_offsets(rest, model)[limit - 1][1]
        if not rest[end].isspace():  # in the middle of a word or figure: go back to a space
            last_word = rest[:end].split()[-1]
            end = len(rest[:end].removesuffix(last_word).rstrip()) or end
        pieces.append(rest[:end])
        rest = rest[end:].lstrip()
    pieces.append(rest)
    return pieces


def one_chunk_per_page(doc: Document, chunker: str, embed: EmbedConfig) -> list[Chunk]:
    """Placeholder used by the stubs above. Delete it when all three are real."""
    chunks = []
    for page in doc.pages:
        if page.status != "ok" or page.text == "":
            continue
        chunk = Chunk(
            chunk_id=f"{doc.doc_id}:p{page.page}:c{len(chunks):04d}",
            doc_id=doc.doc_id,
            text=page.text,
            page_start=page.page,
            page_end=page.page,
            n_tokens=count_tokens(page.text, embed.model),
            chunker=chunker,
        )
        chunks.append(chunk)
    return chunks
