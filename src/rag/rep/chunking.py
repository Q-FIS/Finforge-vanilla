"""Step 3: split a cleaned Document into Chunks.

Owners: R2 ("fixed" and "sentence")    Issues: REP-05, REP-06
        R3 ("section")                  Issue:  REP-08

The config's chunk.strategy picks which chunker runs. Each one is a separate
function below, so R2 and R3 can work on the same file without clashing.

Rules every chunker must follow:
- chunk.text is cut out of the cleaned text exactly (never rewritten);
- no chunk has more tokens than chunk_limit(model, passage_prefix);
- the same input always gives the same chunk ids.

STUB: right now every chunker makes one chunk per page.
"""

from __future__ import annotations

import re

from rag.config import ChunkConfig, EmbedConfig
from rag.rep.tokens import count_tokens
from rag.schema import Chunk, Document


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
    """A new chunk at every heading; tables are never split."""
    return one_chunk_per_page(doc, "section", embed)  # STUB(REP-08)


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


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Return (start, end) character positions for each sentence."""

    if not text:
        return []

    # Abbreviations that must not end a sentence.
    abbreviations = {
        "Rs.",
        "Ltd.",
        "Pvt.",
        "No.",
        "Co.",
        "Inc.",
        "Mr.",
        "Ms.",
        "Dr.",
        "viz.",
        "i.e.",
        "e.g.",
    }

    sentences = []
    start = 0
    i = 0
    n = len(text)

    while i < n:
        # A blank line always ends a sentence.
        if text.startswith("\n\n", i):
            end = i

            if start < end:
                sentences.append((start, end))

            i += 2

            # Skip additional whitespace before the next sentence.
            while i < n and text[i].isspace():
                i += 1

            start = i
            continue

        char = text[i]

        if char not in ".?!":
            i += 1
            continue

        # Check that punctuation is followed by whitespace.
        if i + 1 >= n or not text[i + 1].isspace():
            i += 1
            continue

        # Find the next non-whitespace character.
        next_pos = i + 1

        while next_pos < n and text[next_pos].isspace():
            next_pos += 1

        if next_pos >= n:
            i += 1
            continue

        next_char = text[next_pos]

        # The next sentence must start with uppercase, digit or ₹.
        if not (next_char.isupper() or next_char.isdigit() or next_char == "₹"):
            i += 1
            continue

        # Question marks and exclamation marks are not abbreviations.
        if char == ".":
            # Avoid splitting decimal numbers such as 12.5.
            if i > 0 and i + 1 < n:
                if text[i - 1].isdigit() and text[i + 1].isdigit():
                    i += 1
                    continue

            # Check known abbreviations.
            is_abbreviation = False

            for abbreviation in abbreviations:
                if text[max(0, i - len(abbreviation) + 1) : i + 1] == abbreviation:
                    is_abbreviation = True
                    break

            if is_abbreviation:
                i += 1
                continue

            # Avoid splitting initials such as N. R.
            prefix = text[start : i + 1]
            if re.search(r"\b[A-Z]\.\s+[A-Z]$", prefix):
                i += 1
                continue

        # Record the sentence, including its ending punctuation.
        end = i + 1
        sentences.append((start, end))

        # Start the next sentence after whitespace.
        start = next_pos
        i = next_pos

    # Add any remaining text.
    if start < n:
        sentences.append((start, n))

    return sentences
