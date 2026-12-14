"""Read company / year / basis from a question, and use them to filter chunks.

Owner: T3        Issues: RET-08, RET-09, RET-10

Example: "What was Infosys' revenue in FY 2024-25?" -> Filters(company="infosys",
fy="FY2025"). Then only chunks with those labels are searched.

STUB: nothing is extracted, nothing is filtered, nothing is removed.
"""

from __future__ import annotations

import re

import numpy as np

from rag.schema import Chunk, Filters, Hit, RegistryEntry

_DASH = r"[-–—]"  # hyphen, en dash, em dash
_ORD = r"(?:st|nd|rd|th)?"

_RANGE_RE = re.compile(
    rf"(?:\bFY\s*|\bfinancial\s+year\s+)?(?<!\d)(\d{{4}})\s*{_DASH}\s*(\d{{4}}|\d{{2}})\b",
    re.IGNORECASE,
)
_DATE_RES = [
    re.compile(rf"\b\d{{1,2}}{_ORD}\s+(?:of\s+)?March,?\s+(\d{{4}})\b", re.IGNORECASE),
    re.compile(rf"\bMarch\s+\d{{1,2}}{_ORD},?\s+(\d{{4}})\b", re.IGNORECASE),
]
_FY_RE = re.compile(r"\bFY\s*(\d{4}|\d{2})\b", re.IGNORECASE)


def _find_company(question: str, registry: dict[str, RegistryEntry]) -> str | None:
    matches: list[tuple[int, int, str]] = []  # (start, end, company id)
    for entry in registry.values():
        for alias in entry.aliases:
            pattern = r"\b" + re.escape(alias) + r"\b"
            for m in re.finditer(pattern, question, re.IGNORECASE):
                matches.append((m.start(), m.end(), entry.company))

    # drop any match that sits inside a longer match ("Acme" inside "Acme Chemicals")
    kept = [
        (s, e, c)
        for (s, e, c) in matches
        if not any(s2 <= s and e <= e2 and (e2 - s2) > (e - s) for (s2, e2, _) in matches)
    ]
    companies = {c for (_, _, c) in kept}
    return companies.pop() if len(companies) == 1 else None


def _range_end_year(start: int, end_txt: str) -> int | None:
    end = int(end_txt) if len(end_txt) == 4 else int(str(start)[:2] + end_txt)
    return end if end == start + 1 else None  # "2020-2024" is not one financial year


def _find_fy(question: str) -> str | None:
    text = question
    years: set[int] = set()

    # 1) ranges first, then remove them so "2024-25" is not counted again as a single year
    for m in _RANGE_RE.finditer(text):
        y = _range_end_year(int(m.group(1)), m.group(2))
        if y:
            years.add(y)
    text = _RANGE_RE.sub(" ", text)

    # 2) dates: "March 31, 2025", "31st March 2025"
    for rx in _DATE_RES:
        years.update(int(m.group(1)) for m in rx.finditer(text))
        text = rx.sub(" ", text)

    # 3) single years: FY2025, FY 2025, FY25
    for m in _FY_RE.finditer(text):
        v = m.group(1)
        years.add(int(v) if len(v) == 4 else 2000 + int(v))

    return f"FY{years.pop()}" if len(years) == 1 else None


def _find_basis(question: str) -> str | None:
    s = bool(re.search(r"\bstandalone\b", question, re.IGNORECASE))
    c = bool(re.search(r"\bconsolidated\b", question, re.IGNORECASE))
    if s == c:  # both or neither
        return None
    return "standalone" if s else "consolidated"


def extract_filters(question: str, registry: dict[str, RegistryEntry]) -> Filters:
    """(keep your existing docstring)"""
    return Filters(
        company=_find_company(question, registry),
        fy=_find_fy(question),
        basis=_find_basis(question),
        source="extracted",
    )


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
    return hits  # STUB(RET-10): nothing removed
