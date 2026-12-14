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

import logging
from bisect import bisect_right

from rag.config import ChunkConfig, EmbedConfig
from rag.rep.tokens import chunk_limit, count_tokens, token_offsets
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
    """Pack whole sentences into chunks with sentence-level overlap."""

    # Build full text and page positions, reusing REP-05's approach.
    full_text = ""
    page_starts = []

    for page in doc.pages:
        if page.status != "ok" or not page.text:
            continue

        if full_text:
            full_text += "\n\n"

        page_starts.append((len(full_text), page.page))
        full_text += page.text

    if not full_text:
        return []

    starts = [s for s, _ in page_starts]

    def get_page(position: int) -> int:
        return page_starts[bisect_right(starts, position) - 1][1]

    limit = min(cfg.max_tokens, chunk_limit(embed.model, embed.passage_prefix))
    sentences = split_sentences(full_text)

    chunks = []
    i = 0

    while i < len(sentences):
        start_index = i
        start = sentences[i][0]
        end = sentences[i][1]

        # Handle a sentence that exceeds the token limit.
        if count_tokens(full_text[start:end], embed.model) > limit:
            logging.warning("Sentence exceeds chunk limit: %.50s", full_text[start:end])

            offsets = token_offsets(full_text[start:end], embed.model)
            step = limit - cfg.overlap_tokens

            if step <= 0:
                raise ValueError("overlap_tokens must be smaller than the token limit")

            for first in range(0, len(offsets), step):
                last = min(first + limit, len(offsets)) - 1
                window_start = start + offsets[first][0]
                window_end = start + offsets[last][1]

                text = full_text[window_start:window_end]
                page_start = get_page(window_start)
                page_end = get_page(window_end - 1)

                chunks.append(
                    Chunk(
                        chunk_id=f"{doc.doc_id}:p{page_start}:c{len(chunks):04d}",
                        doc_id=doc.doc_id,
                        text=text,
                        page_start=page_start,
                        page_end=page_end,
                        n_tokens=last - first + 1,
                        chunker="sentence",
                    )
                )

                if last == len(offsets) - 1:
                    break

            i += 1
            continue

        # Add sentences while the token limit is not exceeded.
        while i + 1 < len(sentences):
            candidate_end = sentences[i + 1][1]
            candidate = full_text[start:candidate_end]

            if count_tokens(candidate, embed.model) > limit:
                break

            i += 1
            end = candidate_end

        text = full_text[start:end]
        page_start = get_page(start)
        page_end = get_page(end - 1)

        chunks.append(
            Chunk(
                chunk_id=f"{doc.doc_id}:p{page_start}:c{len(chunks):04d}",
                doc_id=doc.doc_id,
                text=text,
                page_start=page_start,
                page_end=page_end,
                n_tokens=count_tokens(text, embed.model),
                chunker="sentence",
            )
        )

        # Done if this chunk already reached the last sentence.
        if i == len(sentences) - 1:
            break

        # Move forward, retaining the requested sentence overlap.
        next_i = max(start_index + 1, i + 1 - cfg.overlap_sentences)

        # Drop overlap sentences until the next new sentence fits with them.
        while (
            next_i <= i
            and count_tokens(
                full_text[sentences[next_i][0] : sentences[i + 1][1]],
                embed.model,
            )
            > limit
        ):
            next_i += 1

        i = next_i

    return chunks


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

            # Avoid splitting after a single capital letter (initials such as "N. R.").
            if i > 0 and text[i - 1].isupper() and (i == 1 or not text[i - 2].isalnum()):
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
