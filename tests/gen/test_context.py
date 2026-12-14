"""Unit tests for GEN-05 (context builder) and relevance-aware context compression."""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from rag.config import Config, ConfigError, ContextConfig, config_from_dict
from rag.gen.context import build_context, estimate_llm_tokens
from rag.gen.llm import LLM, FakeLLM, Message
from rag.schema import Basis, Chunk, Hit, Passage, Usage


def word_tokens(text: str) -> int:
    """Deterministic word-counting token function for unit tests."""
    return len(text.split())


def make_hit(
    chunk_id: str,
    text: str,
    rank: int = 1,
    *,
    company: str = "acme",
    fy: str = "FY2025",
    basis: Basis = "standalone",
    section_path: list[str] | None = None,
    page_start: int = 4,
    score: float = 0.9,
) -> Hit:
    chunk = Chunk(
        chunk_id=chunk_id,
        doc_id=f"{company}_ar_{fy.lower()}",
        text=text,
        page_start=page_start,
        page_end=page_start,
        n_tokens=word_tokens(text),
        chunker="section",
        section_path=(
            ["Financial Statements", "Standalone Statement of Profit and Loss"]
            if section_path is None
            else section_path
        ),
        company=company,
        fy=fy,
        basis=basis,
    )
    return Hit(chunk=chunk, score=score, rank=rank, method="dense")


class RecordingLLM(LLM):
    """Mock LLM that inspects incoming prompts and returns scripted replies."""

    def __init__(self, replies: list[str] | None = None, exc: Exception | None = None) -> None:
        self.replies = replies or []
        self.exc = exc
        self.calls: list[list[Message]] = []

    def complete(self, messages: list[Message]) -> tuple[str, Usage]:
        self.calls.append(messages)
        if self.exc is not None:
            raise self.exc
        idx = len(self.calls) - 1
        reply = self.replies[idx] if idx < len(self.replies) else "{}"
        return reply, Usage("mock-llm", "", 50, 20, 1.0, False)


# ---------------------------------------------------------------------------
# Phase 2: Original GEN-05 Context Builder Tests
# ---------------------------------------------------------------------------


def test_empty_hits_returns_empty_context() -> None:
    ctx = build_context([], ContextConfig(max_tokens=3000), token_counter=word_tokens)
    assert ctx.passages == []
    assert ctx.dropped == []
    assert ctx.text == "<context>\n</context>"
    assert ctx.n_tokens == word_tokens(ctx.text)
    assert ctx.n_tokens <= 3000


def test_source_formatting_includes_metadata_and_skips_empty_parts() -> None:
    hit_full = make_hit(
        "c1",
        "Profit for the year 16,900",
        rank=1,
        company="acme",
        fy="FY2025",
        basis="standalone",
        section_path=["Financial Statements", "Standalone Statement of Profit and Loss"],
        page_start=4,
    )
    hit_sparse = make_hit(
        "c2",
        "Board report overview",
        rank=2,
        company="acme",
        fy="",
        basis="none",
        section_path=[],
        page_start=1,
    )
    ctx = build_context([hit_full, hit_sparse], ContextConfig(max_tokens=3000))
    assert (
        "[C1] acme · FY2025 · standalone · Standalone Statement of Profit and Loss · p. 4\n"
        in ctx.text
    )
    assert "[C2] acme · p. 1\nBoard report overview" in ctx.text
    assert "none" not in ctx.text.splitlines()[4]


def test_rep10_company_name_support_and_fallback() -> None:
    hit = make_hit("c1", "Revenue 1,45,000 crore", rank=1, company="acme")
    ctx_default = build_context([hit], ContextConfig(max_tokens=3000), token_counter=word_tokens)
    assert "[C1] acme · FY2025" in ctx_default.text

    ctx_mapped = build_context(
        [hit],
        ContextConfig(max_tokens=3000),
        token_counter=word_tokens,
        company_names={"acme": "Acme Industries Limited"},
    )
    assert "[C1] Acme Industries Limited · FY2025" in ctx_mapped.text


def test_rank_order_budget_drop_and_continuous_tags() -> None:
    h1 = make_hit("c1", "one two three", rank=1, section_path=["P&L"], page_start=4)
    h2 = make_hit(
        "c2",
        " ".join(f"w{i}" for i in range(40)),
        rank=2,
        section_path=["Notes"],
        page_start=5,
    )
    h3 = make_hit("c3", "four five", rank=3, section_path=["Balance"], page_start=6)

    # Wrapper (2) + h1 (10 header + 3 body = 13) + h3 (10 header + 2 body = 12) = 27 words.
    ctx = build_context([h1, h2, h3], ContextConfig(max_tokens=30), token_counter=word_tokens)

    assert [p.chunk.chunk_id for p in ctx.passages] == ["c1", "c3"]
    assert [p.tag for p in ctx.passages] == ["C1", "C2"]
    assert ctx.dropped == [("c2", "budget")]
    assert ctx.n_tokens <= 30
    assert word_tokens(ctx.text) == ctx.n_tokens
    assert ctx.text.startswith("<context>\n[C1] ")
    assert "\n\n[C2] " in ctx.text
    assert ctx.text.endswith("\n</context>")


def test_context_never_exceeds_budget_with_estimate_llm_tokens() -> None:
    # Remainder-3 lengths under len // 4 ensure rounding never overflows max_tokens.
    hits = [
        make_hit(f"c{i}", "Revenue " + "x" * 35, rank=i, section_path=["Sec"], page_start=i)
        for i in range(1, 6)
    ]
    for budget in (30, 45, 60, 80):
        ctx = build_context(hits, ContextConfig(max_tokens=budget))
        assert ctx.n_tokens <= budget
        assert estimate_llm_tokens(ctx.text) <= budget


def test_first_passage_oversized_is_truncated_and_marked() -> None:
    long_text = " ".join(f"word{i}" for i in range(80))
    h1 = make_hit("c1", long_text, rank=1, section_path=["P&L"], page_start=4)
    h2 = make_hit("c2", "small text", rank=2, section_path=["Notes"], page_start=5)

    ctx = build_context([h1, h2], ContextConfig(max_tokens=25), token_counter=word_tokens)

    assert len(ctx.passages) == 1
    p = ctx.passages[0]
    assert p.tag == "C1"
    assert p.truncated is True
    assert p.compressed is False
    assert p.chunk.chunk_id == "c1"
    # Original Chunk.text must NEVER be mutated
    assert h1.chunk.text == long_text
    assert ctx.n_tokens <= 25
    assert word_tokens(ctx.text) <= 25
    assert ctx.dropped == [("c2", "budget")]


def test_counts_each_passage_once_no_repeated_full_prompt_counting() -> None:
    seen_texts: list[str] = []

    def spy_counter(text: str) -> int:
        seen_texts.append(text)
        return word_tokens(text)

    hits = [
        make_hit(f"c{i}", f"Fact {i} revenue 100 crore", rank=i, section_path=["Sec"], page_start=i)
        for i in range(1, 6)
    ]
    ctx = build_context(hits, ContextConfig(max_tokens=3000), token_counter=spy_counter)
    assert len(ctx.passages) == 5
    # Never pass the assembled <context>...</context> prompt with multiple passages to counter
    assert not any("[C1]" in s and "[C2]" in s for s in seen_texts)
    # Exactly 1 count per passage (+ 2 small constant strings "<context>\n</context>" and "\n\n")
    passage_calls = [s for s in seen_texts if s.startswith("[C")]
    assert len(passage_calls) == 5


def test_token_counts_match_estimate_llm_tokens() -> None:
    h1 = make_hit("c1", "Revenue from operations ₹1,45,000 crore", rank=1, section_path=["P&L"])
    ctx = build_context([h1], ContextConfig(max_tokens=3000))
    expected_p = (
        "[C1] acme · FY2025 · standalone · P&L · p. 4\nRevenue from operations ₹1,45,000 crore"
    )
    assert ctx.passages[0].n_tokens == estimate_llm_tokens(expected_p)
    assert ctx.n_tokens == estimate_llm_tokens(ctx.text)


def test_gold_at_order_raises_not_implemented_for_gen12() -> None:
    h1 = make_hit("c1", "Revenue 100", rank=1)
    with pytest.raises(NotImplementedError, match="GEN-12"):
        build_context([h1], ContextConfig(order="gold_at:1"))


def test_passage_backward_compatibility_equality_and_content() -> None:
    h = make_hit("c1", "Profit 16,900", rank=1)
    ctx = build_context([h], ContextConfig(max_tokens=3000), token_counter=word_tokens)
    p = ctx.passages[0]
    assert p == Passage("C1", h.chunk, p.n_tokens)
    assert p.content == "Profit 16,900"


# ---------------------------------------------------------------------------
# Phase 3: Relevance-Aware Context Compression Tests
# ---------------------------------------------------------------------------


def test_compression_disabled_by_default_preserves_gen05_behavior() -> None:
    h1 = make_hit("c1", "alpha beta gamma", rank=1, section_path=["S1"], page_start=1)
    h2 = make_hit(
        "c2", " ".join(f"w{i}" for i in range(40)), rank=2, section_path=["S2"], page_start=2
    )
    llm = RecordingLLM()  # Must not be called when disabled

    ctx = build_context(
        [h1, h2],
        ContextConfig(max_tokens=30),  # compression_enabled defaults to False
        question="What was profit?",
        llm=llm,
        token_counter=word_tokens,
    )
    assert len(llm.calls) == 0
    assert [p.chunk.chunk_id for p in ctx.passages] == ["c1"]
    assert ctx.dropped == [("c2", "budget")]


def test_relevant_oversized_passage_is_summarized_and_included() -> None:
    h1 = make_hit("c1", "Board met on May 15.", rank=1, section_path=["Notice"], page_start=2)
    oversized_text = (
        "Acme Industries Limited standalone financial results for FY2025: "
        "Revenue from operations stood at ₹1,45,000 crore compared to ₹1,20,000 crore in FY2024. "
        "Profit for the year was ₹16,900 crore, subject to exceptional loss of (384) crore from "
        "plant restructuring. " + " ".join(f"filler{i}" for i in range(60))
    )
    h2 = make_hit("c2", oversized_text, rank=2, section_path=["P&L"], page_start=4)
    h3 = make_hit("c3", "Dividend ₹12 per share.", rank=3, section_path=["Dividend"], page_start=5)

    # Reply 1: relevance check -> 0.92
    # Reply 2: summary preserving numbers, currency, company, period, condition
    summary_text = (
        "Acme (FY2025, standalone, P&L p. 4): Profit for the year was ₹16,900 crore "
        "(revenue ₹1,45,000 crore), subject to exceptional loss of (384) crore."
    )
    llm = RecordingLLM(
        replies=[
            json.dumps({"relevance": 0.92, "reason": "Direct standalone profit figure"}),
            json.dumps({"summary": summary_text}),
        ]
    )

    cfg = ContextConfig(
        max_tokens=70,
        compression_enabled=True,
        relevance_threshold=0.7,
        compression_target_tokens=30,
        min_compression_budget=10,
    )
    ctx = build_context(
        [h1, h2, h3],
        cfg,
        question="What was Acme's standalone profit in FY2025?",
        llm=llm,
        token_counter=word_tokens,
    )

    # h1 fits (no LLM call), h2 compressed (2 LLM calls), h3 fits (no LLM call)
    assert len(llm.calls) == 2
    assert [p.chunk.chunk_id for p in ctx.passages] == ["c1", "c2", "c3"]
    assert [p.tag for p in ctx.passages] == ["C1", "C2", "C3"]
    assert ctx.dropped == []

    p1, p2, p3 = ctx.passages
    assert p1.compressed is False
    assert p2.compressed is True
    assert p2.relevance_score == pytest.approx(0.92)
    assert p2.summary == summary_text
    assert p2.content == summary_text
    assert p2.chunk.text == oversized_text  # untouched original chunk
    assert p3.compressed is False

    # Critical financial facts preserved in context
    assert "₹16,900 crore" in ctx.text
    assert "(384)" in ctx.text
    assert "FY2025" in ctx.text
    assert "standalone" in ctx.text
    assert "[compressed]" in ctx.text
    assert ctx.n_tokens <= 70
    assert word_tokens(ctx.text) <= 70

    # Verify summarization prompt explicitly requests preservation of key financial attributes
    summ_system = llm.calls[1][0]["content"]
    assert "financial figures" in summ_system.lower()
    assert "currency and units" in summ_system.lower()
    assert "company" in summ_system.lower()
    assert "never invent" in summ_system.lower()


def test_low_relevance_oversized_passage_is_not_summarized() -> None:
    h1 = make_hit(
        "c1", "Standalone profit ₹16,900 crore.", rank=1, section_path=["P&L"], page_start=4
    )
    h2 = make_hit(
        "c2",
        "Corporate social responsibility tree planting " + " ".join(f"csr{i}" for i in range(60)),
        rank=2,
        section_path=["CSR"],
        page_start=12,
    )
    llm = RecordingLLM(
        replies=[json.dumps({"relevance": 0.25, "reason": "Unrelated CSR narrative"})]
    )
    cfg = ContextConfig(
        max_tokens=50,
        compression_enabled=True,
        relevance_threshold=0.7,
        min_compression_budget=5,
    )
    ctx = build_context(
        [h1, h2],
        cfg,
        question="What was Acme's standalone profit?",
        llm=llm,
        token_counter=word_tokens,
    )

    assert len(llm.calls) == 1  # Relevance evaluated once; summarization NEVER called
    assert [p.chunk.chunk_id for p in ctx.passages] == ["c1"]
    assert ctx.dropped == [("c2", "low_relevance")]


def test_compressed_passage_dropped_when_it_still_exceeds_remaining_budget() -> None:
    h1 = make_hit("c1", "Intro context text.", rank=1, section_path=["Intro"], page_start=1)
    h2 = make_hit(
        "c2",
        "Huge table " + " ".join(f"row{i}" for i in range(60)),
        rank=2,
        section_path=["P&L"],
        page_start=4,
    )
    too_long_summary = " ".join(f"sum{i}" for i in range(45))
    llm = RecordingLLM(
        replies=[
            json.dumps({"relevance": 0.95}),
            json.dumps({"summary": too_long_summary}),
        ]
    )
    cfg = ContextConfig(
        max_tokens=45,
        compression_enabled=True,
        relevance_threshold=0.7,
        min_compression_budget=5,
    )
    ctx = build_context(
        [h1, h2],
        cfg,
        question="What was profit?",
        llm=llm,
        token_counter=word_tokens,
    )

    assert [p.chunk.chunk_id for p in ctx.passages] == ["c1"]
    assert ctx.dropped == [("c2", "budget_after_compression")]
    assert ctx.n_tokens <= 45


def test_summarization_failure_falls_back_safely() -> None:
    h1 = make_hit("c1", "Alpha beta.", rank=1, section_path=["S1"], page_start=1)
    h2 = make_hit(
        "c2", " ".join(f"w{i}" for i in range(60)), rank=2, section_path=["S2"], page_start=2
    )
    h3 = make_hit("c3", "Gamma delta.", rank=3, section_path=["S3"], page_start=3)

    # Case A: summarizer returns invalid JSON
    llm_bad_json = RecordingLLM(
        replies=[
            json.dumps({"relevance": 0.88}),
            "not valid json at all",
        ]
    )
    cfg = ContextConfig(max_tokens=50, compression_enabled=True, min_compression_budget=5)
    ctx = build_context(
        [h1, h2, h3], cfg, question="Profit?", llm=llm_bad_json, token_counter=word_tokens
    )
    assert [p.chunk.chunk_id for p in ctx.passages] == ["c1", "c3"]
    assert [p.tag for p in ctx.passages] == ["C1", "C2"]
    assert ctx.dropped == [("c2", "compression_failed")]

    # Case B: FakeLLM returns default {"status": "insufficient_evidence"} (no "summary" key)
    def always_high(_q: str, _hit: Hit) -> float:
        return 0.95

    ctx_fake = build_context(
        [h1, h2],
        cfg,
        question="Profit?",
        llm=FakeLLM(),
        relevance_fn=always_high,
        token_counter=word_tokens,
    )
    assert ctx_fake.dropped == [("c2", "compression_failed")]

    # Case C: summarizer raises RuntimeError (no infinite retry loop)
    calls = 0

    def failing_summarizer(_q: str, _hit: Hit, _target: int) -> str:
        nonlocal calls
        calls += 1
        raise RuntimeError("API timeout")

    ctx_exc = build_context(
        [h1, h2],
        cfg,
        question="Profit?",
        relevance_fn=always_high,
        summarizer_fn=failing_summarizer,
        token_counter=word_tokens,
    )
    assert calls == 1
    assert ctx_exc.dropped == [("c2", "compression_failed")]


@pytest.mark.parametrize(
    "bad_reply",
    [
        "not json",
        json.dumps({"wrong_key": 0.9}),
        json.dumps({"relevance": "high"}),
        json.dumps({"relevance": True}),
        json.dumps({"relevance": 1.5}),
        json.dumps({"relevance": -0.1}),
    ],
)
def test_relevance_evaluation_failures_handled_safely(bad_reply: str) -> None:
    h1 = make_hit("c1", "Short text.", rank=1, section_path=["S1"], page_start=1)
    h2 = make_hit(
        "c2", " ".join(f"w{i}" for i in range(60)), rank=2, section_path=["S2"], page_start=2
    )
    llm = RecordingLLM(replies=[bad_reply])

    cfg = ContextConfig(max_tokens=50, compression_enabled=True, min_compression_budget=5)
    ctx = build_context(
        [h1, h2], cfg, question="What was profit?", llm=llm, token_counter=word_tokens
    )
    assert len(llm.calls) == 1  # Did not proceed to summarization
    assert [p.chunk.chunk_id for p in ctx.passages] == ["c1"]
    assert ctx.dropped == [("c2", "relevance_error")]


def test_relevance_exception_and_nan_handled_safely() -> None:
    h1 = make_hit("c1", "Short.", rank=1, section_path=["S1"], page_start=1)
    h2 = make_hit(
        "c2", " ".join(f"w{i}" for i in range(60)), rank=2, section_path=["S2"], page_start=2
    )
    cfg = ContextConfig(max_tokens=50, compression_enabled=True, min_compression_budget=5)

    ctx_nan = build_context(
        [h1, h2],
        cfg,
        question="Profit?",
        relevance_fn=lambda _q, _h: math.nan,
        token_counter=word_tokens,
    )
    assert ctx_nan.dropped == [("c2", "relevance_error")]

    ctx_missing_q = build_context(
        [h1, h2],
        cfg,
        question="",
        llm=RecordingLLM(),
        token_counter=word_tokens,
    )
    assert ctx_missing_q.dropped == [("c2", "relevance_error")]


def test_fitting_passages_are_never_evaluated_or_summarized() -> None:
    hits = [
        make_hit("c1", "Revenue ₹1,45,000 crore.", rank=1, section_path=["P&L"], page_start=4),
        make_hit("c2", "Profit ₹16,900 crore.", rank=2, section_path=["P&L"], page_start=4),
    ]
    llm = RecordingLLM()
    cfg = ContextConfig(max_tokens=3000, compression_enabled=True)
    ctx = build_context(hits, cfg, question="What was profit?", llm=llm, token_counter=word_tokens)
    assert len(llm.calls) == 0
    assert len(ctx.passages) == 2
    assert all(not p.compressed for p in ctx.passages)


def test_lexical_relevance_mode_filters_without_llm_relevance_call() -> None:
    h1 = make_hit("c1", "Intro.", rank=1, section_path=["Intro"], page_start=1)
    h_irrelevant = make_hit(
        "c2",
        "Employee sports day picnic and annual marathon " + " ".join(f"fun{i}" for i in range(60)),
        rank=2,
        section_path=["Events"],
        page_start=10,
    )
    h_relevant = make_hit(
        "c3",
        "Acme standalone profit for FY2025 was ₹16,900 crore "
        + " ".join(f"n{i}" for i in range(60)),
        rank=3,
        section_path=["P&L"],
        page_start=4,
    )
    llm = RecordingLLM(
        replies=[json.dumps({"summary": "Acme FY2025 standalone profit: ₹16,900 crore (p. 4)."})]
    )
    cfg = ContextConfig(
        max_tokens=55,
        compression_enabled=True,
        relevance_mode="lexical",
        relevance_threshold=0.6,
        min_compression_budget=5,
    )
    ctx = build_context(
        [h1, h_irrelevant, h_relevant],
        cfg,
        question="What was Acme standalone profit in FY2025?",
        llm=llm,
        token_counter=word_tokens,
    )
    # Only h_relevant triggered summarization; h_irrelevant was rejected locally with 0 LLM calls
    assert len(llm.calls) == 1
    assert [p.chunk.chunk_id for p in ctx.passages] == ["c1", "c3"]
    assert ctx.passages[1].compressed is True
    assert ctx.dropped == [("c2", "low_relevance")]


def test_skips_compression_when_remaining_budget_below_minimum() -> None:
    h1 = make_hit(
        "c1", " ".join(f"w{i}" for i in range(15)), rank=1, section_path=["S1"], page_start=1
    )
    h2 = make_hit(
        "c2", " ".join(f"x{i}" for i in range(40)), rank=2, section_path=["S2"], page_start=2
    )
    llm = RecordingLLM()

    # Wrapper (2) + h1 (25) = 27 -> remaining 3. Header for compressed h2 >= 10, so skip LLM.
    cfg = ContextConfig(
        max_tokens=30,
        compression_enabled=True,
        min_compression_budget=10,
    )
    ctx = build_context([h1, h2], cfg, question="Profit?", llm=llm, token_counter=word_tokens)
    assert len(llm.calls) == 0
    assert ctx.dropped == [("c2", "budget")]


def test_context_config_validation() -> None:
    cfg = config_from_dict(
        {
            "context": {
                "max_tokens": 2500,
                "compression_enabled": True,
                "relevance_mode": "lexical",
                "relevance_threshold": 0.65,
                "compression_target_tokens": 180,
                "min_compression_budget": 20,
                "mark_compressed_in_header": False,
            }
        }
    )
    assert cfg.context.compression_enabled is True
    assert cfg.context.relevance_mode == "lexical"
    assert cfg.context.relevance_threshold == 0.65
    assert cfg == Config(
        context=ContextConfig(
            max_tokens=2500,
            compression_enabled=True,
            relevance_mode="lexical",
            relevance_threshold=0.65,
            compression_target_tokens=180,
            min_compression_budget=20,
            mark_compressed_in_header=False,
        )
    )

    with pytest.raises(ConfigError, match="relevance_threshold"):
        config_from_dict({"context": {"relevance_threshold": 1.2}})
    with pytest.raises(ConfigError, match="compression_target_tokens"):
        config_from_dict({"context": {"compression_target_tokens": 0}})
    with pytest.raises(ConfigError, match="context.max_tokens"):
        config_from_dict({"context": {"max_tokens": 0}})


def test_optional_gen04_count_llm_tokens_integration(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify build_context integrates cleanly when GEN-04's count_llm_tokens is present."""
    from types import SimpleNamespace as NS

    import rag.gen.context as ctx_mod

    fake_calls: list[dict[str, Any]] = []

    def fake_count_llm_tokens(messages: list[Message], cfg: Any, client: Any | None = None) -> int:
        fake_calls.append({"messages": messages, "model": cfg.model, "client": client})
        return len(messages[0]["content"].split())

    monkeypatch.setattr(ctx_mod, "count_llm_tokens", fake_count_llm_tokens)

    from rag.config import LLMConfig

    h1 = make_hit("c1", "Revenue 1,45,000 crore", rank=1, section_path=["P&L"], page_start=4)
    ctx = build_context(
        [h1],
        ContextConfig(max_tokens=3000),
        llm_cfg=LLMConfig(fake=False),
        token_client=NS(),
    )
    assert len(ctx.passages) == 1
    assert len(fake_calls) == 2  # wrapper + 1 passage
