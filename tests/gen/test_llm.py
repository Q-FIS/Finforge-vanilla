"""Offline unit and integration tests for GEN-01: AnthropicLLM, disk cache, and get_llm."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

import anthropic
import pytest

from rag.config import LLMConfig, PromptConfig
from rag.gen.generate import generate_answer
from rag.gen.llm import AnthropicLLM, FakeLLM, get_llm
from rag.schema import Context


class FakeClient:
    """Offline test double shaped like anthropic.Anthropic().

    Records every messages.create(**kwargs) invocation and returns a synthetic
    response object (or raises a configured exception) with zero network I/O.
    """

    def __init__(
        self,
        *,
        content: list[Any] | None = None,
        stop_reason: str = "end_turn",
        input_tokens: int = 21,
        output_tokens: int = 4,
        error: Exception | None = None,
    ) -> None:
        self.calls = 0
        self.recorded_kwargs: list[dict[str, Any]] = []
        self.messages = self
        self._content = [NS(type="text", text="Paris")] if content is None else content
        self._stop_reason = stop_reason
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._error = error

    def create(self, **kwargs: Any) -> Any:
        self.calls += 1
        self.recorded_kwargs.append(kwargs)
        if self._error is not None:
            raise self._error
        return NS(
            content=self._content,
            stop_reason=self._stop_reason,
            usage=NS(input_tokens=self._input_tokens, output_tokens=self._output_tokens),
        )


def sample_messages() -> list[dict[str, str]]:
    return [
        {"role": "system", "content": "Answer in one word."},
        {"role": "user", "content": "What is the capital of France?"},
    ]


def expected_key(cfg: LLMConfig, messages: list[dict[str, str]]) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "model": cfg.model,
                "effort": cfg.effort,
                "max_tokens": cfg.max_tokens,
                "messages": messages,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def test_happy_path_reply_and_usage_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    fake = FakeClient(input_tokens=21, output_tokens=4)
    cfg = LLMConfig()
    llm = AnthropicLLM(cfg, client=fake)

    reply, usage = llm.complete(sample_messages())

    assert fake.calls == 1
    assert reply == "Paris"
    assert usage.model == "claude-haiku-5-5"
    assert usage.prompt_version == ""
    assert usage.tokens_in == 21
    assert usage.tokens_out == 4
    assert isinstance(usage.latency_ms, float)
    assert usage.latency_ms >= 0.0
    assert usage.cached is False


def test_thinking_blocks_filtered_and_multiple_text_blocks_joined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    blocks = [
        NS(type="thinking", thinking="Standalone P&L is on p. 4; consolidated is on p. 3."),
        NS(type="text", text='{"status": "answered", '),
        NS(type="redacted_thinking", data="opaque"),
        NS(type="text", text='"answer": "₹16,900 crore [C1]", "citations": []}'),
    ]
    fake = FakeClient(content=blocks, input_tokens=120, output_tokens=65)
    llm = AnthropicLLM(LLMConfig(), client=fake)

    reply, usage = llm.complete([{"role": "user", "content": "Standalone profit?"}])

    assert reply == '{"status": "answered", "answer": "₹16,900 crore [C1]", "citations": []}'
    assert "Standalone P&L" not in reply
    assert usage.tokens_in == 120
    assert usage.tokens_out == 65


def test_max_tokens_stop_reason_logs_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.chdir(tmp_path)

    # Normal end_turn emits no warning.
    normal_llm = AnthropicLLM(LLMConfig(cache=False), client=FakeClient(stop_reason="end_turn"))
    with caplog.at_level(logging.WARNING):
        normal_llm.complete(sample_messages())
    assert caplog.records == []

    # Truncated reply (including thinking-only exhaustion) logs a clear warning.
    truncated_blocks = [
        NS(type="thinking", thinking="Long intermediate calculation consuming budget..."),
        NS(type="text", text='{"status": "answered", "ans'),
    ]
    trunc_fake = FakeClient(
        content=truncated_blocks,
        stop_reason="max_tokens",
        input_tokens=500,
        output_tokens=4000,
    )
    trunc_llm = AnthropicLLM(LLMConfig(max_tokens=4000, cache=False), client=trunc_fake)

    with caplog.at_level(logging.WARNING):
        reply, usage = trunc_llm.complete(sample_messages())

    assert reply == '{"status": "answered", "ans'
    assert usage.tokens_out == 4000
    assert len(caplog.records) == 1
    warning_msg = caplog.records[0].getMessage()
    assert "max_tokens" in warning_msg
    assert "claude-haiku-5-5" in warning_msg
    assert "4000" in warning_msg

    # Thinking-only exhaustion (zero text blocks emitted before max_tokens) returns "" safely.
    thinking_only_fake = FakeClient(
        content=[NS(type="thinking", thinking="Still calculating...")],
        stop_reason="max_tokens",
        input_tokens=300,
        output_tokens=4000,
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        empty_reply, _ = AnthropicLLM(
            LLMConfig(max_tokens=4000, cache=False), client=thinking_only_fake
        ).complete(sample_messages())
    assert empty_reply == ""
    assert len(caplog.records) == 1


def test_disk_cache_hit_skips_second_api_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    fake = FakeClient(input_tokens=34, output_tokens=9)
    cfg = LLMConfig(cache=True)
    llm = AnthropicLLM(cfg, client=fake)
    messages = sample_messages()

    reply1, usage1 = llm.complete(messages)
    # Downstream generate_answer() mutates usage.prompt_version in memory; ensure
    # that mutation does not leak into the persisted disk cache.
    usage1.prompt_version = "grounded_v1"

    reply2, usage2 = llm.complete(messages)

    assert fake.calls == 1
    assert reply1 == "Paris"
    assert reply2 == "Paris"
    assert usage1.cached is False
    assert usage2.cached is True
    assert usage2.model == usage1.model
    assert usage2.prompt_version == ""
    assert usage2.tokens_in == 34
    assert usage2.tokens_out == 9
    assert usage2.latency_ms == pytest.approx(usage1.latency_ms)

    cache_dir = tmp_path / "data/cache/llm"
    cache_file = cache_dir / f"{expected_key(cfg, messages)}.json"
    assert cache_file.is_file()
    # Atomic write leaves no leftover temporary files behind.
    assert list(cache_dir.glob("*.tmp")) == []

    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved["reply"] == "Paris"
    assert saved["usage"]["tokens_in"] == 34
    assert saved["usage"]["tokens_out"] == 9
    assert saved["usage"]["cached"] is False


@pytest.mark.parametrize(
    ("cfg_override", "alt_messages"),
    [
        ({"model": "claude-sonnet-4-5"}, None),
        ({"effort": "medium"}, None),
        ({"effort": "high"}, None),
        ({"max_tokens": 2000}, None),
        (
            {},
            [
                {"role": "system", "content": "Answer in two words."},
                {"role": "user", "content": "What is the capital of France?"},
            ],
        ),
        (
            {},
            [
                {"role": "system", "content": "Answer in one word."},
                {"role": "user", "content": "What is the capital of Japan?"},
            ],
        ),
        (
            {},
            [
                {"role": "system", "content": "Answer in one word."},
                {"role": "assistant", "content": "What is the capital of France?"},
            ],
        ),
    ],
)
def test_cache_key_sensitive_to_all_config_and_message_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cfg_override: dict[str, Any],
    alt_messages: list[dict[str, str]] | None,
) -> None:
    monkeypatch.chdir(tmp_path)
    fake = FakeClient()
    base_cfg = LLMConfig()
    base_msgs = sample_messages()

    llm1 = AnthropicLLM(base_cfg, client=fake)
    _, usage1 = llm1.complete(base_msgs)

    cfg2 = LLMConfig(**cfg_override)
    msgs2 = base_msgs if alt_messages is None else alt_messages
    llm2 = AnthropicLLM(cfg2, client=fake)
    _, usage2 = llm2.complete(msgs2)

    assert fake.calls == 2
    assert usage1.cached is False
    assert usage2.cached is False
    cache_files = list((tmp_path / "data/cache/llm").glob("*.json"))
    assert len(cache_files) == 2


def test_cache_false_bypasses_read_and_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    fake = FakeClient()
    msgs = sample_messages()

    # 1. With cache=False on a clean directory: calls API every time, writes nothing.
    uncached_llm = AnthropicLLM(LLMConfig(cache=False), client=fake)
    _, u1 = uncached_llm.complete(msgs)
    _, u2 = uncached_llm.complete(msgs)

    assert fake.calls == 2
    assert u1.cached is False
    assert u2.cached is False
    assert not (tmp_path / "data/cache/llm").exists()

    # 2. Even if a cached entry exists on disk, cache=False ignores it (Experiment E0).
    cached_fake = FakeClient(content=[NS(type="text", text="CachedParis")])
    AnthropicLLM(LLMConfig(cache=True), client=cached_fake).complete(msgs)
    assert cached_fake.calls == 1

    fresh_fake = FakeClient(content=[NS(type="text", text="FreshParis")])
    reply_e0, usage_e0 = AnthropicLLM(LLMConfig(cache=False), client=fresh_fake).complete(msgs)
    assert fresh_fake.calls == 1
    assert reply_e0 == "FreshParis"
    assert usage_e0.cached is False


@pytest.mark.parametrize(
    "bad_content",
    [
        "{not valid json",
        "[]",
        '{"reply": 123, "usage": {}}',
        '{"reply": "Paris", "usage": "not-a-dict"}',
        '{"reply": "Paris", "usage": {"model": "claude-haiku-5-5"}}',
        (
            '{"reply": "Paris", "usage": {"model": "claude-haiku-5-5", '
            '"prompt_version": "", "tokens_in": true, "tokens_out": 4, "latency_ms": 1.0}}'
        ),
    ],
)
def test_corrupted_cache_logs_warning_and_overwrites_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bad_content: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    cfg = LLMConfig(cache=True)
    msgs = sample_messages()
    cache_file = tmp_path / "data/cache/llm" / f"{expected_key(cfg, msgs)}.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(bad_content, encoding="utf-8")

    fake = FakeClient(content=[NS(type="text", text="Recovered")], input_tokens=15, output_tokens=3)
    llm = AnthropicLLM(cfg, client=fake)

    with caplog.at_level(logging.WARNING):
        reply1, usage1 = llm.complete(msgs)

    assert len(caplog.records) == 1
    assert "cache" in caplog.records[0].getMessage().lower()
    assert fake.calls == 1
    assert reply1 == "Recovered"
    assert usage1.cached is False

    # Subsequent call hits the repaired JSON file without calling fake again.
    reply2, usage2 = llm.complete(msgs)
    assert fake.calls == 1
    assert reply2 == "Recovered"
    assert usage2.cached is True


def test_request_kwargs_system_split_effort_and_no_temperature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    fake = FakeClient()
    cfg = LLMConfig(model="claude-haiku-5-5", effort="medium", max_tokens=2048, cache=False)
    llm = AnthropicLLM(cfg, client=fake)

    # Case 1: single system message + multi-turn conversation; caller list stays unmutated.
    original = [
        {"role": "system", "content": "Reply in JSON only."},
        {"role": "user", "content": "Revenue?"},
        {"role": "assistant", "content": "bad json"},
        {"role": "user", "content": "Fix JSON."},
    ]
    snapshot = [dict(m) for m in original]
    llm.complete(original)
    assert original == snapshot

    kw1 = fake.recorded_kwargs[0]
    assert kw1["model"] == "claude-haiku-5-5"
    assert kw1["max_tokens"] == 2048
    assert kw1["system"] == "Reply in JSON only."
    assert kw1["messages"] == [
        {"role": "user", "content": "Revenue?"},
        {"role": "assistant", "content": "bad json"},
        {"role": "user", "content": "Fix JSON."},
    ]
    assert all(m["role"] != "system" for m in kw1["messages"])
    assert kw1["output_config"] == {"effort": "medium"}
    assert "temperature" not in kw1

    # Case 2: multiple system messages joined with "\n\n".
    llm.complete(
        [
            {"role": "system", "content": "Rule 1: Use only passages."},
            {"role": "system", "content": "Rule 2: Cite [C1]."},
            {"role": "user", "content": "Profit?"},
        ]
    )
    kw2 = fake.recorded_kwargs[1]
    assert kw2["system"] == "Rule 1: Use only passages.\n\nRule 2: Cite [C1]."
    assert kw2["messages"] == [{"role": "user", "content": "Profit?"}]
    assert "temperature" not in kw2

    # Case 3: absent system message omits "system" entirely (never None).
    llm.complete([{"role": "user", "content": "Hello"}])
    kw3 = fake.recorded_kwargs[2]
    assert "system" not in kw3
    assert "temperature" not in kw3

    # Case 4: empty system message also omits "system" so None/empty is not sent.
    llm.complete(
        [
            {"role": "system", "content": ""},
            {"role": "user", "content": "Hello"},
        ]
    )
    kw4 = fake.recorded_kwargs[3]
    assert "system" not in kw4
    assert "temperature" not in kw4


def test_api_errors_propagate_untouched_and_are_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    req = NS(method="POST", url="https://api.anthropic.com/v1/messages", headers={})
    resp = NS(status_code=529, headers={}, request=req)

    conn_err = anthropic.APIConnectionError(message="DNS lookup failed", request=req)  # type: ignore[arg-type]
    status_err = anthropic.APIStatusError(
        "Overloaded",
        response=resp,  # type: ignore[arg-type]
        body={"type": "error", "error": {"type": "overloaded_error"}},
    )

    for expected_err in (conn_err, status_err):
        fake = FakeClient(error=expected_err)
        llm = AnthropicLLM(LLMConfig(cache=True), client=fake)
        with pytest.raises(type(expected_err)) as exc_info:
            llm.complete(sample_messages())
        assert exc_info.value is expected_err
        assert fake.calls == 1

    assert not (tmp_path / "data/cache/llm").exists()


def test_get_llm_factory_routing_and_sdk_init_kwargs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_llm = get_llm(LLMConfig(fake=True))
    assert isinstance(fake_llm, FakeLLM)

    init_calls: list[dict[str, Any]] = []
    sentinel_client = FakeClient()

    def fake_anthropic_ctor(**kwargs: Any) -> Any:
        init_calls.append(kwargs)
        return sentinel_client

    monkeypatch.setattr(anthropic, "Anthropic", fake_anthropic_ctor)

    cfg = LLMConfig(fake=False, timeout_s=45.0)
    real_llm = get_llm(cfg)

    assert isinstance(real_llm, AnthropicLLM)
    assert real_llm.cfg is cfg
    assert real_llm.client is sentinel_client
    assert init_calls == [{"timeout": 45.0, "max_retries": 1}]
    assert "api_key" not in init_calls[0]


@pytest.mark.parametrize(
    "bad_messages",
    [
        [],
        None,
        "What was revenue?",
        ["not a dict"],
        [{"role": "user"}],
        [{"content": "missing role"}],
        [{"role": "user", "content": "hi", "extra": "unexpected"}],
        [{"role": "human", "content": "wrong role"}],
        [{"role": 123, "content": "non-string role"}],
        [{"role": "user", "content": None}],
        [{"role": "system", "content": "System instructions with no user message"}],
    ],
)
def test_input_validation_rejects_empty_or_malformed_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_messages: Any
) -> None:
    monkeypatch.chdir(tmp_path)
    fake = FakeClient()
    llm = AnthropicLLM(LLMConfig(cache=True), client=fake)

    with pytest.raises(ValueError):
        llm.complete(bad_messages)

    assert fake.calls == 0
    assert not (tmp_path / "data/cache/llm").exists()


def test_integration_with_generate_answer_fills_prompt_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    json_reply = json.dumps(
        {
            "status": "answered",
            "answer": "₹16,900 crore [C1]",
            "citations": [{"tag": "C1", "quote": "Profit for the year 16,900"}],
        },
        ensure_ascii=False,
    )
    fake = FakeClient(
        content=[
            NS(type="thinking", thinking="Reading C1 standalone table..."),
            NS(type="text", text=json_reply),
        ],
        input_tokens=180,
        output_tokens=42,
    )
    llm = AnthropicLLM(LLMConfig(cache=True), client=fake)
    ctx = Context(
        passages=[],
        text=(
            "<context>\n"
            "[C1] acme · FY2025 · standalone · p. 4\n"
            "Profit for the year 16,900\n"
            "</context>"
        ),
        n_tokens=20,
    )

    ans1 = generate_answer("Standalone profit?", ctx, llm, PromptConfig(template="grounded_v1"))
    ans2 = generate_answer("Standalone profit?", ctx, llm, PromptConfig(template="grounded_v1"))

    assert fake.calls == 1
    assert ans1.status == "answered"
    assert ans1.text == "₹16,900 crore [C1]"
    assert ans1.usage is not None and ans1.usage.prompt_version == "grounded_v1"
    assert ans1.usage.cached is False
    assert ans2.usage is not None and ans2.usage.prompt_version == "grounded_v1"
    assert ans2.usage.cached is True
