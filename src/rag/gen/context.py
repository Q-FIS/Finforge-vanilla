"""Step 7: put the retrieved chunks into the prompt, as tagged passages.

Owner: G2        Issue: GEN-05 (issues/GEN-05.md)

Each chunk becomes a passage tagged [C1], [C2], ... with a source metadata
line so the model can cite it and tell apart companies, years, and standalone
vs. consolidated statements. Passages are processed in rank order within a
strict token budget (`cfg.max_tokens`).

Extension (Relevance-Aware Context Compression):
When `cfg.compression_enabled` is True, an oversized passage is scored for
relevance to the user query before being dropped. Highly relevant passages are
summarized (preserving figures, units, entities, periods, and qualifiers) and
included if the compressed passage fits within the remaining token budget.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable
from typing import Any

from rag.config import ContextConfig, LLMConfig
from rag.gen.llm import LLM, Message
from rag.match import figures, normalize
from rag.schema import Chunk, Context, Hit, Passage

try:
    from rag.gen.tokens import count_llm_tokens, estimate_llm_tokens
except ImportError:  # GEN-04 not yet merged on this branch
    count_llm_tokens = None  # type: ignore[assignment]

    def estimate_llm_tokens(text: str) -> int:
        """Offline fallback matching GEN-04's heuristic (`len(text) // 4`, floor 1)."""
        if not isinstance(text, str):
            raise ValueError(f"text must be a str, got {type(text).__name__}")
        if not text:
            return 0
        return max(1, len(text) // 4)


logger = logging.getLogger(__name__)

TokenCounter = Callable[[str], int]
RelevanceFn = Callable[[str, Hit], float]
SummarizerFn = Callable[[str, Hit, int], str]

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "in",
        "is",
        "it",
        "its",
        "much",
        "of",
        "on",
        "or",
        "the",
        "their",
        "there",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
    }
)
_WORD_RE = re.compile(r"[a-z0-9]+")
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def _resolve_token_counter(
    token_counter: TokenCounter | None,
    llm_cfg: LLMConfig | None,
    token_client: Any | None,
) -> tuple[TokenCounter, bool]:
    """Return `(count_fn, track_chars)`.

    `track_chars` is True when `count_fn` is `estimate_llm_tokens` (`len // 4`),
    allowing exact O(1) character-sum overflow checks without re-counting.
    """
    if token_counter is not None:
        return token_counter, token_counter is estimate_llm_tokens

    if llm_cfg is not None and not llm_cfg.fake and count_llm_tokens is not None:

        def _api_count(text: str) -> int:
            return count_llm_tokens(
                [{"role": "user", "content": text}],
                llm_cfg,
                client=token_client,
            )

        return _api_count, False

    return estimate_llm_tokens, True


def _resolve_company_name(chunk: Chunk, company_names: dict[str, str] | None = None) -> str:
    """Return full company name if REP-10 provides it, otherwise `chunk.company`."""
    full_name = getattr(chunk, "company_name", "")
    if isinstance(full_name, str) and full_name.strip():
        return full_name.strip()
    if company_names:
        mapped = company_names.get(chunk.company, "")
        if mapped.strip():
            return mapped.strip()
    return chunk.company.strip()


def _format_header(
    tag: str,
    chunk: Chunk,
    company_names: dict[str, str] | None = None,
    *,
    compressed: bool = False,
) -> str:
    """Format `[C<n>] <company> · <fy> · <basis> · <last section> · p. <page_start>`."""
    parts: list[str] = []
    company = _resolve_company_name(chunk, company_names)
    if company:
        parts.append(company)
    if chunk.fy and chunk.fy.strip():
        parts.append(chunk.fy.strip())
    if chunk.basis and chunk.basis.strip() and chunk.basis.strip() != "none":
        parts.append(chunk.basis.strip())
    if chunk.section_path:
        last_heading = chunk.section_path[-1].strip()
        if last_heading:
            parts.append(last_heading)
    if chunk.page_start > 0:
        parts.append(f"p. {chunk.page_start}")
    if compressed:
        parts.append("[compressed]")

    if parts:
        return f"[{tag}] " + " · ".join(parts)
    return f"[{tag}]"


def _format_passage(
    tag: str,
    chunk: Chunk,
    body: str,
    company_names: dict[str, str] | None = None,
    *,
    compressed: bool = False,
) -> str:
    """Format a complete tagged passage (`header\\nbody`)."""
    header = _format_header(tag, chunk, company_names, compressed=compressed)
    return f"{header}\n{body}"


def _fits_budget(
    used_tokens: int,
    candidate_tokens: int,
    has_existing: bool,
    sep_tokens: int,
    max_tokens: int,
    used_chars: int | None = None,
    candidate_chars: int = 0,
) -> bool:
    """Check whether adding a candidate passage keeps the context within `max_tokens`."""
    projected = used_tokens + (sep_tokens if has_existing else 0) + candidate_tokens
    if projected > max_tokens:
        return False
    if used_chars is not None:
        sep_chars = 2 if has_existing else 0
        projected_chars = used_chars + sep_chars + candidate_chars
        estimated_total = max(1, projected_chars // 4) if projected_chars > 0 else 0
        if estimated_total > max_tokens:
            return False
    return True


def _remaining_tokens(
    used_tokens: int,
    has_existing: bool,
    sep_tokens: int,
    max_tokens: int,
    used_chars: int | None = None,
) -> int:
    """Conservative remaining token budget for one more formatted passage."""
    token_rem = max_tokens - used_tokens - (sep_tokens if has_existing else 0)
    if used_chars is None:
        return max(0, token_rem)
    sep_chars = 2 if has_existing else 0
    max_total_chars = max_tokens * 4 + 3
    char_budget_tokens = (max_total_chars - (used_chars + sep_chars)) // 4
    return max(0, min(token_rem, char_budget_tokens))


def _snap_word_boundary(text: str, end: int) -> str:
    """Trim `text[:end]` back to a whitespace boundary when one exists."""
    if end >= len(text):
        return text
    if end <= 0:
        return ""
    if text[end].isspace():
        return text[:end].rstrip()
    ws = max(text.rfind(" ", 0, end), text.rfind("\n", 0, end), text.rfind("\t", 0, end))
    if ws > 0:
        return text[:ws].rstrip()
    return text[:end].rstrip()


def _truncate_first_passage(
    tag: str,
    chunk: Chunk,
    available_budget: int,
    count_fn: TokenCounter,
    company_names: dict[str, str] | None,
    *,
    track_chars: bool,
    wrapper_chars: int,
    max_tokens: int,
) -> tuple[str, int] | None:
    """Shorten the first passage so it fits inside `available_budget`."""
    if available_budget <= 0:
        return None

    header = _format_header(tag, chunk, company_names)

    def _within(text_candidate: str) -> tuple[bool, int]:
        toks = count_fn(text_candidate)
        if toks > available_budget:
            return False, toks
        if track_chars:
            total_chars = wrapper_chars + len(text_candidate)
            if (max(1, total_chars // 4) if total_chars > 0 else 0) > max_tokens:
                return False, toks
        return True, toks

    raw_text = chunk.text
    # Binary search on character index for the longest body prefix that fits.
    lo, hi = 0, len(raw_text)
    best_formatted: str | None = None
    best_tokens = 0

    while lo <= hi:
        mid = (lo + hi) // 2
        if mid == 0:
            candidate_body = ""
        else:
            snippet = _snap_word_boundary(raw_text, mid)
            if not snippet:
                snippet = raw_text[:mid]
            candidate_body = f"{snippet}..." if len(snippet) < len(raw_text) else snippet

        candidate = f"{header}\n{candidate_body}" if candidate_body else header
        ok, toks = _within(candidate)
        if ok:
            best_formatted = candidate
            best_tokens = toks
            lo = mid + 1
        else:
            hi = mid - 1

    if best_formatted is not None:
        return best_formatted, best_tokens

    # Extreme fallback when even the full header alone exceeds a tiny budget:
    # shorten the header itself so the caller still obeys `max_tokens`.
    lo, hi = 1, len(header)
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = _snap_word_boundary(header, mid) or header[:mid]
        ok, toks = _within(candidate)
        if ok:
            best_formatted = candidate
            best_tokens = toks
            lo = mid + 1
        else:
            hi = mid - 1

    if best_formatted is None:
        return None
    return best_formatted, best_tokens


def _strip_code_fence(text: str) -> str:
    match = _FENCE_RE.match(text)
    return match.group(1) if match else text.strip()


def _lexical_relevance(question: str, hit: Hit) -> float:
    """Compute deterministic lexical + figure overlap score in `[0.0, 1.0]`."""
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be non-empty for relevance evaluation")

    q_norm = normalize(question)
    q_tokens = [t for t in _WORD_RE.findall(q_norm) if len(t) >= 2 and t not in _STOPWORDS]
    if not q_tokens:
        q_tokens = _WORD_RE.findall(q_norm)
    if not q_tokens:
        return 0.0

    chunk = hit.chunk
    # Score against actual chunk content and section heading (not document-wide
    # company/fy tags that every unrelated page in the same report shares).
    content_text = f"{' '.join(chunk.section_path)} {chunk.text}"
    c_tokens = set(_WORD_RE.findall(normalize(content_text)))

    unique_q = set(q_tokens)
    token_recall = sum(1 for t in unique_q if t in c_tokens) / len(unique_q)

    q_figs = figures(question)
    if q_figs:
        c_figs = figures(content_text)
        fig_recall = len(q_figs & c_figs) / len(q_figs)
        return min(1.0, max(0.0, 0.7 * token_recall + 0.3 * fig_recall))
    return min(1.0, max(0.0, token_recall))


def _llm_relevance(question: str, hit: Hit, llm: LLM) -> float:
    """Ask `llm` to score passage relevance to `question` in `[0.0, 1.0]`."""
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be non-empty for LLM relevance evaluation")

    header = _format_header("PASSAGE", hit.chunk)
    messages: list[Message] = [
        {
            "role": "system",
            "content": (
                "You evaluate whether a retrieved financial-report passage contains facts, "
                "figures, reporting periods, or conditions relevant to answering a user question. "
                'Reply with JSON only: {"relevance": <float 0.0 to 1.0>, "reason": "<brief>"}.'
            ),
        },
        {
            "role": "user",
            "content": f"Question: {question}\n\n{header}\n{hit.chunk.text}",
        },
    ]
    reply, _usage = llm.complete(messages)
    cleaned = _strip_code_fence(reply)
    data = json.loads(cleaned)
    if not isinstance(data, dict) or "relevance" not in data:
        raise ValueError("LLM relevance response missing 'relevance' field")

    raw_score = data["relevance"]
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
        raise ValueError(f"Invalid relevance score type: {raw_score!r}")
    score = float(raw_score)
    if math.isnan(score) or math.isinf(score) or not (0.0 <= score <= 1.0):
        raise ValueError(f"Relevance score out of [0.0, 1.0]: {score!r}")
    return score


def _evaluate_relevance(
    question: str,
    hit: Hit,
    cfg: ContextConfig,
    llm: LLM | None,
    relevance_fn: RelevanceFn | None,
) -> float:
    """Evaluate passage relevance using custom callback, lexical scorer, or LLM."""
    if relevance_fn is not None:
        raw = relevance_fn(question, hit)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError(f"relevance_fn returned invalid score: {raw!r}")
        score = float(raw)
        if math.isnan(score) or math.isinf(score) or not (0.0 <= score <= 1.0):
            raise ValueError(f"relevance_fn score out of [0.0, 1.0]: {score!r}")
        return score

    if cfg.relevance_mode == "lexical":
        return _lexical_relevance(question, hit)

    if llm is None:
        raise RuntimeError("LLM is required when compression_enabled=True and relevance_mode='llm'")
    return _llm_relevance(question, hit, llm)


def _llm_summarize(question: str, hit: Hit, target_tokens: int, llm: LLM) -> str:
    """Summarize an oversized passage via `llm` while preserving critical financial facts."""
    header = _format_header("SOURCE", hit.chunk)
    messages: list[Message] = [
        {
            "role": "system",
            "content": (
                "You compress an oversized financial-report passage so it fits a tight context "
                f"budget (target <= {target_tokens} tokens). Rules:\n"
                "1. Preserve ALL relevant financial figures and numerical values verbatim, "
                "including Indian comma grouping (1,45,000), brackets for negatives (1,234), "
                "and nil dashes (—).\n"
                "2. Preserve currency and units (₹, crore, lakh, %, etc.).\n"
                "3. Preserve company names, financial years, reporting periods, and "
                "standalone/consolidated statement basis.\n"
                "4. Preserve important conditions, qualifications, footnotes, and relationships "
                "between facts.\n"
                "5. Preserve source references and metadata.\n"
                "6. NEVER invent, extrapolate, or add facts or numbers absent from the passage.\n"
                '7. Reply with JSON only: {"summary": "<compressed passage text>"}.'
            ),
        },
        {
            "role": "user",
            "content": (
                f"Question: {question or 'General financial query'}\n"
                f"Target length: <= {target_tokens} tokens\n\n"
                f"{header}\n{hit.chunk.text}"
            ),
        },
    ]
    reply, _usage = llm.complete(messages)
    cleaned = _strip_code_fence(reply)
    data = json.loads(cleaned)
    if not isinstance(data, dict) or "summary" not in data:
        raise ValueError("LLM summarization response missing 'summary' field")
    summary = data["summary"]
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("LLM returned empty summary")
    return summary.strip()


def _summarize_passage(
    question: str,
    hit: Hit,
    target_tokens: int,
    llm: LLM | None,
    summarizer_fn: SummarizerFn | None,
) -> str:
    """Generate a compressed summary using custom callback or `llm`."""
    if summarizer_fn is not None:
        summary = summarizer_fn(question, hit, target_tokens)
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("summarizer_fn returned empty summary")
        return summary.strip()

    if llm is None:
        raise RuntimeError("LLM is required to summarize oversized passages")
    return _llm_summarize(question, hit, target_tokens, llm)


def _try_compress_hit(
    hit: Hit,
    tag: str,
    cfg: ContextConfig,
    *,
    question: str,
    llm: LLM | None,
    relevance_fn: RelevanceFn | None,
    summarizer_fn: SummarizerFn | None,
    count_fn: TokenCounter,
    company_names: dict[str, str] | None,
    used_tokens: int,
    has_existing: bool,
    sep_tokens: int,
    used_chars: int | None,
) -> tuple[Passage | None, str | None, int, str | None]:
    """Attempt relevance-aware compression for an oversized hit.

    Returns `(passage, formatted_text, tokens, drop_reason)`.
    Exactly one of `passage` or `drop_reason` is non-None.
    """
    compressed_header = _format_header(
        tag, hit.chunk, company_names, compressed=cfg.mark_compressed_in_header
    )
    header_tokens = count_fn(f"{compressed_header}\n")
    remaining = _remaining_tokens(
        used_tokens, has_existing, sep_tokens, cfg.max_tokens, used_chars=used_chars
    )
    body_budget = remaining - header_tokens
    if body_budget <= 0 or body_budget < cfg.min_compression_budget:
        return None, None, 0, "budget"

    try:
        score = _evaluate_relevance(question, hit, cfg, llm, relevance_fn)
    except Exception as exc:
        logger.warning(
            "Relevance evaluation failed for chunk %s: %s",
            hit.chunk.chunk_id,
            exc,
        )
        return None, None, 0, "relevance_error"

    if score < cfg.relevance_threshold:
        return None, None, 0, "low_relevance"

    target_tokens = min(cfg.compression_target_tokens, body_budget)
    try:
        summary = _summarize_passage(question, hit, target_tokens, llm, summarizer_fn)
    except Exception as exc:
        logger.warning(
            "Summarization failed for chunk %s: %s",
            hit.chunk.chunk_id,
            exc,
        )
        return None, None, 0, "compression_failed"

    formatted = _format_passage(
        tag,
        hit.chunk,
        summary,
        company_names,
        compressed=cfg.mark_compressed_in_header,
    )
    compressed_tokens = count_fn(formatted)
    if not _fits_budget(
        used_tokens,
        compressed_tokens,
        has_existing,
        sep_tokens,
        cfg.max_tokens,
        used_chars=used_chars,
        candidate_chars=len(formatted),
    ):
        return None, None, 0, "budget_after_compression"

    passage = Passage(
        tag=tag,
        chunk=hit.chunk,
        n_tokens=compressed_tokens,
        truncated=False,
        compressed=True,
        summary=summary,
        relevance_score=score,
    )
    return passage, formatted, compressed_tokens, None


def build_context(
    hits: list[Hit],
    cfg: ContextConfig,
    *,
    question: str = "",
    llm: LLM | None = None,
    llm_cfg: LLMConfig | None = None,
    token_client: Any | None = None,
    token_counter: TokenCounter | None = None,
    company_names: dict[str, str] | None = None,
    relevance_fn: RelevanceFn | None = None,
    summarizer_fn: SummarizerFn | None = None,
) -> Context:
    """Turn hits (best first) into the `<context> ... </context>` text within `cfg.max_tokens`."""
    if cfg.order != "rank":
        if cfg.order.startswith("gold_at:"):
            raise NotImplementedError("context.order 'gold_at:<n>' is reserved for GEN-12")
        raise ValueError(f"Unsupported context.order: {cfg.order!r}")

    count_fn, track_chars = _resolve_token_counter(token_counter, llm_cfg, token_client)

    empty_wrapper = "<context>\n</context>"
    wrapper_chars = len(empty_wrapper)
    wrapper_tokens = count_fn(empty_wrapper)
    api_counting = (
        token_counter is None
        and llm_cfg is not None
        and not llm_cfg.fake
        and count_llm_tokens is not None
    )
    sep_tokens = 0 if (not hits or api_counting) else count_fn("\n\n")

    passages: list[Passage] = []
    parts: list[str] = []
    dropped: list[tuple[str, str]] = []

    used_tokens = wrapper_tokens
    used_chars: int | None = wrapper_chars if track_chars else None

    for idx, hit in enumerate(hits):
        tag = f"C{len(passages) + 1}"
        formatted = _format_passage(tag, hit.chunk, hit.chunk.text, company_names)
        passage_tokens = count_fn(formatted)

        if _fits_budget(
            used_tokens,
            passage_tokens,
            bool(passages),
            sep_tokens,
            cfg.max_tokens,
            used_chars=used_chars,
            candidate_chars=len(formatted),
        ):
            passages.append(Passage(tag=tag, chunk=hit.chunk, n_tokens=passage_tokens))
            parts.append(formatted)
            used_tokens += (sep_tokens if len(passages) > 1 else 0) + passage_tokens
            if used_chars is not None:
                used_chars += (2 if len(passages) > 1 else 0) + len(formatted)
            continue

        # Passage exceeds remaining budget.
        if cfg.compression_enabled:
            passage, comp_formatted, comp_tokens, reason = _try_compress_hit(
                hit,
                tag,
                cfg,
                question=question,
                llm=llm,
                relevance_fn=relevance_fn,
                summarizer_fn=summarizer_fn,
                count_fn=count_fn,
                company_names=company_names,
                used_tokens=used_tokens,
                has_existing=bool(passages),
                sep_tokens=sep_tokens,
                used_chars=used_chars,
            )
            if passage is not None and comp_formatted is not None:
                passages.append(passage)
                parts.append(comp_formatted)
                used_tokens += (sep_tokens if len(passages) > 1 else 0) + comp_tokens
                if used_chars is not None:
                    used_chars += (2 if len(passages) > 1 else 0) + len(comp_formatted)
            else:
                dropped.append((hit.chunk.chunk_id, reason or "budget"))
            continue

        # Original GEN-05 rule: if the very first passage alone exceeds the budget,
        # shorten it to fit and mark `truncated=True`.
        if idx == 0 and not passages:
            available_budget = cfg.max_tokens - wrapper_tokens
            truncated_result = _truncate_first_passage(
                tag,
                hit.chunk,
                available_budget,
                count_fn,
                company_names,
                track_chars=track_chars,
                wrapper_chars=wrapper_chars,
                max_tokens=cfg.max_tokens,
            )
            if truncated_result is not None:
                trunc_formatted, trunc_tokens = truncated_result
                passages.append(
                    Passage(
                        tag=tag,
                        chunk=hit.chunk,
                        n_tokens=trunc_tokens,
                        truncated=True,
                    )
                )
                parts.append(trunc_formatted)
                used_tokens += trunc_tokens
                if used_chars is not None:
                    used_chars += len(trunc_formatted)
            else:
                dropped.append((hit.chunk.chunk_id, "budget"))
            continue

        dropped.append((hit.chunk.chunk_id, "budget"))

    if parts:
        text = "<context>\n" + "\n\n".join(parts) + "\n</context>"
    else:
        text = empty_wrapper

    total_tokens = estimate_llm_tokens(text) if track_chars else used_tokens
    return Context(passages=passages, text=text, n_tokens=total_tokens, dropped=dropped)
