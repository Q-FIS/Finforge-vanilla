"""Step 3: split a cleaned Document into Chunks.

Owners: R2 ("fixed" and "sentence")    Issues: REP-05, REP-06
        R3 ("section")                  Issue:  REP-08

The config's chunk.strategy picks which chunker runs. Each one is a separate
function below, so R2 and R3 can work on the same file without clashing.

Rules every chunker must follow:
- chunk.text is cut out of the cleaned text exactly (never rewritten);
- no chunk has more tokens than chunk_limit(model, passage_prefix);
- the same input always gives the same chunk ids.

STUB: "sentence" and "section" still make one chunk per page (REP-06, REP-08).
"""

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

    # Build the full text and record where each page starts.
    parts = []
    page_starts = []
    position = 0

    for page in doc.pages:
        if page.status != "ok":
            continue

        if parts:
            position += 2  # Account for the "\n\n" separator.

        page_starts.append((position, page.page))
        parts.append(page.text)
        position += len(page.text)

    # Return an empty list if there is no usable text.
    if not parts:
        return []

    full_text = "\n\n".join(parts)

    # Get character offsets for every token.
    offsets = token_offsets(full_text, embed.model)

    if not offsets:
        return []

    # Calculate the effective token limit and step.
    limit = min(
        cfg.max_tokens,
        chunk_limit(embed.model, embed.passage_prefix),
    )
    step = limit - cfg.overlap_tokens

    if step <= 0:
        raise ValueError("overlap_tokens must be smaller than the token limit")

    # Prepare page starting positions for binary search.
    starts = [start for start, _ in page_starts]

    def get_page(position: int) -> int:
        """Find the page containing a character position."""
        index = bisect_right(starts, position) - 1
        return page_starts[index][1]

    chunks = []

    # Create overlapping token windows.
    for first in range(0, len(offsets), step):
        last = min(first + limit, len(offsets)) - 1

        # Extract the exact original text using character offsets.
        text = full_text[offsets[first][0] : offsets[last][1]]

        # Determine the starting and ending pages.
        page_start = get_page(offsets[first][0])
        page_end = get_page(offsets[last][1] - 1)

        # Create the chunk.
        chunk = Chunk(
            chunk_id=f"{doc.doc_id}:p{page_start}:c{len(chunks):04d}",
            doc_id=doc.doc_id,
            text=text,
            page_start=page_start,
            page_end=page_end,
            n_tokens=last - first + 1,
            chunker="fixed",
        )

        chunks.append(chunk)

        # Stop after processing the final window.
        if last == len(offsets) - 1:
            break

    return chunks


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
