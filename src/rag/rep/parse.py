"""Step 1 of the pipeline: read a PDF and return a Document.

Owner: R1        Issue: REP-01 (issues/REP-01.md)

A Document has one Page per PDF page, and each Page has a list of Blocks
(pieces of text with a position on the page). See rag/schema.py.
"""

from __future__ import annotations

import time
from pathlib import Path

import pymupdf

from rag.config import ParseConfig
from rag.schema import Block, Document, Page


def _text_blocks(raw_blocks: list[dict]) -> list[Block]:
    blocks = []
    for raw in raw_blocks:
        if raw.get("type") != 0:
            continue

        lines = [
            "".join(span.get("text", "") for span in line.get("spans", []))
            for line in raw.get("lines", [])
        ]
        text = "\n".join(lines).strip()
        if not text:
            continue

        spans = [
            span
            for line in raw.get("lines", [])
            for span in line.get("spans", [])
            if span.get("text", "")
        ]
        char_count = sum(len(span["text"]) for span in spans)
        bold_chars = sum(
            len(span["text"])
            for span in spans
            if span.get("flags", 0) & 16 or "Bold" in span.get("font", "")
        )
        bbox = tuple(float(value) for value in raw["bbox"])
        blocks.append(
            Block(
                text=text,
                block_type="paragraph",
                bbox=bbox,
                font_size=max((float(span.get("size", 0.0)) for span in spans), default=0.0),
                bold=bold_chars > char_count / 2,
            )
        )
    return blocks


def _reading_order(blocks: list[Block], page_width: float) -> list[Block]:
    def sort_key(block: Block) -> tuple[float, float]:
        return block.bbox[1], block.bbox[0]

    left = []
    right = []
    full_width = []
    middle = page_width / 2

    for block in blocks:
        x0, _, x1, _ = block.bbox
        if x1 < middle:
            left.append(block)
        elif x0 > middle:
            right.append(block)
        else:
            full_width.append(block)

    if left and right:
        column_blocks = left + right
        full_width_top = min((block.bbox[1] for block in full_width), default=float("inf"))
        column_top = min(
            (block.bbox[1] for block in column_blocks if block.bbox[1] >= full_width_top),
            default=min(block.bbox[1] for block in column_blocks),
        )
        above = [block for block in full_width if block.bbox[3] <= column_top]
        below = [block for block in full_width if block.bbox[3] > column_top]
        ordered = (
            sorted(above, key=sort_key)
            + sorted(left, key=sort_key)
            + sorted(right, key=sort_key)
            + sorted(below, key=sort_key)
        )
    else:
        ordered = sorted(blocks, key=sort_key)

    for order, block in enumerate(ordered):
        block.order = order
    return ordered


def parse_pdf(path: str | Path, doc_id: str, cfg: ParseConfig) -> Document:
    """Read the PDF at `path` and return a Document.

    Rules the real version must follow:
    - one Page for every page of the PDF, even empty or broken ones;
    - a short page with images has status "no_text_layer";
    - a page that crashes gets status "failed";
    - page numbers start at 1.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found (PDFs are named <doc_id>.pdf)")

    started = time.perf_counter()
    pages = []
    with pymupdf.open(path) as pdf:
        for index in range(len(pdf)):
            width = height = 0.0
            try:
                pdf_page = pdf[index]
                width = float(pdf_page.rect.width)
                height = float(pdf_page.rect.height)
                blocks = _reading_order(
                    _text_blocks(pdf_page.get_text("dict").get("blocks", [])), width
                )
                char_count = sum(len(block.text) for block in blocks)
                has_images = bool(pdf_page.get_images())

                if char_count == 0 and not has_images:
                    status = "empty"
                    reason = ""
                elif char_count < cfg.min_chars_text_layer and has_images:
                    status = "no_text_layer"
                    reason = f"{char_count} characters, page has an image"
                else:
                    status = "ok"
                    reason = ""
                pages.append(
                    Page(
                        page=index + 1,
                        status=status,
                        blocks=blocks,
                        reason=reason,
                        width=width,
                        height=height,
                    )
                )
            except Exception as error:
                pages.append(
                    Page(
                        page=index + 1,
                        status="failed",
                        reason=str(error),
                        width=width,
                        height=height,
                    )
                )

    return Document(
        doc_id=doc_id,
        source_path=str(path),
        pages=pages,
        parse_seconds=time.perf_counter() - started,
    )
