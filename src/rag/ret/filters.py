"""Read company / year / basis from a question, and use them to filter chunks.

Owner: T3        Issues: RET-08, RET-09, RET-10

Example: "What was Infosys' revenue in FY 2024-25?" -> Filters(company="infosys",
fy="FY2025"). Then only chunks with those labels are searched.

STUB: nothing is extracted, nothing is filtered, nothing is removed.
"""

from __future__ import annotations

import logging
from dataclasses import replace

import numpy as np

from rag.match import coverage
from rag.schema import Chunk, Filters, Hit, RegistryEntry

logger = logging.getLogger(__name__)


def extract_filters(question: str, registry: dict[str, RegistryEntry]) -> Filters:
    """Find the company, financial year and basis the question asks about.
    Leave a field as None when the question does not say, or is ambiguous."""
    return Filters(source="extracted")  # STUB(RET-08): finds nothing yet


def allowed_mask(chunks: list[Chunk], filters: Filters) -> np.ndarray:
    """One True/False per chunk: True if the chunk matches every filter."""
    mask = np.ones(len(chunks), dtype=bool)
    for i, chunk in enumerate(chunks):
        if filters.company is not None and chunk.company != filters.company:
            mask[i] = False
        if filters.fy is not None and chunk.fy != filters.fy:
            mask[i] = False
        if filters.basis is not None and chunk.basis != filters.basis:
            mask[i] = False
    return mask


def dedupe(hits: list[Hit]) -> list[Hit]:
    """Remove hits that mostly repeat a better hit (overlapping chunks)."""
    kept: list[Hit] = []
    dropped: list[str] = []
    for hit in hits:  # hits are already best first
        repeats = any(
            k.chunk.doc_id == hit.chunk.doc_id and coverage(hit.chunk.text, k.chunk.text) > 0.5
            for k in kept
        )
        if repeats:
            dropped.append(hit.chunk.chunk_id)
        else:
            kept.append(hit)

    if dropped:
        logger.info("dedupe dropped %s", dropped)
    return [replace(h, rank=i) for i, h in enumerate(kept, start=1)]
