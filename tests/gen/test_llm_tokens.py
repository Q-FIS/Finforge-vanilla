"""Offline unit tests for GEN-04 (`src/rag/gen/tokens.py`).

Uses an injectable `FakeTokenClient` modeled after GEN-01's `FakeClient` and
isolates disk cache writes with `monkeypatch.chdir(tmp_path)`. Never touches the
network or requires `ANTHROPIC_API_KEY`.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

import pytest

from rag.config import LLMConfig
from rag.gen.tokens import CACHE_DIR, count_llm_tokens, estimate_llm_tokens


class FakeTokenClient:
    """Fake Anthropic client recording `messages.count_tokens(...)` calls."""

    def __init__(self, return_tokens: int | Any = 42) -> None:
        self.return_tokens = return_tokens
        self.calls = 0
        self.recorded_kwargs: list[dict[str, Any]] = []
        self.messages = self

    def count_tokens(self, **kwargs: Any) -> Any:
        self.calls += 1
        self.recorded_kwargs.append(kwargs)
        return NS(input_tokens=self.return_tokens)


@pytest.fixture(autouse=True)
def isolated_env_and_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect `data/cache/tokens/` into `tmp_path` and strip any API key."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return tmp_path


# ---------------------------------------------------------------------------
# 1. System-message splitting & Anthropic SDK payload forwarding
# ---------------------------------------------------------------------------


def test_single_system_message_split_to_top_level_param() -> None:
    cfg = LLMConfig(model="claude-haiku-5-5")
    fake = FakeTokenClient(return_tokens=37)
    messages = [
        {"role": "system", "content": "Answer only from <context>. Reply in JSON."},
        {"role": "user", "content": "What was Acme's standalone profit in FY2025?"},
    ]

    total = count_llm_tokens(messages, cfg, client=fake)

    assert total == 37
    assert fake.calls == 1
    sent = fake.recorded_kwargs[0]
    assert sent == {
        "model": "claude-haiku-5-5",
        "system": "Answer only from <context>. Reply in JSON.",
        "messages": [{"role": "user", "content": "What was Acme's standalone profit in FY2025?"}],
    }
    assert all(m["role"] != "system" for m in sent["messages"])


def test_multiple_system_messages_joined_in_order() -> None:
    cfg = LLMConfig()
    fake = FakeTokenClient(return_tokens=58)
    messages = [
        {"role": "system", "content": "Rule 1: Use only <context>."},
        {"role": "user", "content": "Turn 1 question"},
        {"role": "system", "content": "Rule 2: Include units (₹ crore)."},
    ]

    total = count_llm_tokens(messages, cfg, client=fake)

    assert total == 58
    sent = fake.recorded_kwargs[0]
    assert sent["system"] == "Rule 1: Use only <context>.\n\nRule 2: Include units (₹ crore)."
    assert sent["messages"] == [{"role": "user", "content": "Turn 1 question"}]


def test_absent_and_empty_system_messages_omit_system_kwarg() -> None:
    cfg = LLMConfig(cache=False)
    fake = FakeTokenClient(return_tokens=19)

    # Absent system message
    count_llm_tokens([{"role": "user", "content": "Hello world"}], cfg, client=fake)
    assert "system" not in fake.recorded_kwargs[0]
    assert fake.recorded_kwargs[0]["messages"] == [{"role": "user", "content": "Hello world"}]

    # Empty system message
    count_llm_tokens(
        [
            {"role": "system", "content": ""},
            {"role": "user", "content": "Hello world"},
        ],
        cfg,
        client=fake,
    )
    assert "system" not in fake.recorded_kwargs[1]
    assert fake.recorded_kwargs[1]["messages"] == [{"role": "user", "content": "Hello world"}]


def test_multi_turn_user_assistant_conversation_preserved() -> None:
    cfg = LLMConfig()
    fake = FakeTokenClient(return_tokens=104)
    messages = [
        {"role": "system", "content": "Reply with valid JSON."},
        {"role": "user", "content": "<context>\n[C1] Revenue 1,45,000\n</context>\n\nQuestion: Q1"},
        {"role": "assistant", "content": "not valid json"},
        {"role": "user", "content": "Invalid JSON: Expecting value. Reply with valid JSON only."},
    ]

    assert count_llm_tokens(messages, cfg, client=fake) == 104
    sent = fake.recorded_kwargs[0]
    assert sent["system"] == "Reply with valid JSON."
    assert sent["messages"] == messages[1:]


# ---------------------------------------------------------------------------
# 2. Deterministic SHA-256 disk caching
# ---------------------------------------------------------------------------


def test_disk_cache_hit_skips_second_client_call_even_without_client(tmp_path: Path) -> None:
    cfg = LLMConfig(model="claude-haiku-5-5", cache=True)
    fake = FakeTokenClient(return_tokens=128)
    messages = [
        {"role": "system", "content": "Grounded system prompt."},
        {"role": "user", "content": "What was consolidated revenue in FY2025?"},
    ]

    first = count_llm_tokens(messages, cfg, client=fake)
    # Second call passes client=None; cache hit returns before any SDK client is needed.
    second = count_llm_tokens(messages, cfg, client=None)

    assert first == 128
    assert second == 128
    assert fake.calls == 1

    cache_files = list((tmp_path / CACHE_DIR).glob("*.json"))
    assert len(cache_files) == 1
    assert len(cache_files[0].stem) == 64  # SHA-256 hex digest
    saved = json.loads(cache_files[0].read_text(encoding="utf-8"))
    assert saved == {"input_tokens": 128, "model": "claude-haiku-5-5"}


def test_cache_key_changes_on_model_content_or_role_change() -> None:
    fake = FakeTokenClient(return_tokens=64)
    base_msgs = [{"role": "user", "content": "Standalone profit for FY2025"}]

    count_llm_tokens(base_msgs, LLMConfig(model="claude-haiku-5-5"), client=fake)
    assert fake.calls == 1

    # Different model -> cache miss
    count_llm_tokens(base_msgs, LLMConfig(model="claude-sonnet-4-5"), client=fake)
    assert fake.calls == 2

    # Different content -> cache miss
    count_llm_tokens(
        [{"role": "user", "content": "Consolidated profit for FY2025"}],
        LLMConfig(model="claude-haiku-5-5"),
        client=fake,
    )
    assert fake.calls == 3

    # Different role -> cache miss
    count_llm_tokens(
        [{"role": "assistant", "content": "Standalone profit for FY2025"}],
        LLMConfig(model="claude-haiku-5-5"),
        client=fake,
    )
    assert fake.calls == 4


def test_cache_false_bypasses_disk_read_and_write(tmp_path: Path) -> None:
    cfg = LLMConfig(cache=False)
    fake = FakeTokenClient(return_tokens=51)
    messages = [{"role": "user", "content": "Noise floor experiment E0 prompt"}]

    assert count_llm_tokens(messages, cfg, client=fake) == 51
    assert count_llm_tokens(messages, cfg, client=fake) == 51
    assert fake.calls == 2
    assert not (tmp_path / CACHE_DIR).exists()


# ---------------------------------------------------------------------------
# 3. Offline heuristic estimator (`estimate_llm_tokens`)
# ---------------------------------------------------------------------------


def test_estimate_llm_tokens_empty_tiny_prose_financial_and_large() -> None:
    # Empty string -> 0
    assert estimate_llm_tokens("") == 0

    # Tiny non-empty strings (< 4 chars) -> 1 token floor, never 0
    for tiny in ("a", "Hi", "₹", "123"):
        assert estimate_llm_tokens(tiny) == 1

    # Exact boundary at 4 and 8 characters
    assert estimate_llm_tokens("abcd") == 1
    assert estimate_llm_tokens("abcdefgh") == 2

    # Ordinary English prose from Acme fixture
    prose = (
        "Domestic demand stayed strong through the year, led by public "
        "infrastructure spending and steady housing construction."
    )
    est_prose = estimate_llm_tokens(prose)
    assert est_prose == len(prose) // 4
    assert 20 <= est_prose <= 40

    # Dense Indian financial statement text (₹ crore, ₹ lakh, %, brackets, em-dash)
    financial_table = (
        "[C1] Acme Industries Limited · FY2025 · standalone · "
        "Standalone Statement of Profit and Loss · p. 4\n"
        "(₹ in crore)\n"
        "Particulars | FY2025 | FY2024\n"
        "Revenue from operations | ₹1,32,500 crore (+20.5%) | ₹1,10,000 crore\n"
        "Other income | ₹2,10,000 lakh | ₹1,80,000 lakh\n"
        "Impairment of subsidiary | (1,234) | —\n"
        "Profit for the year | 16,900 | 14,300"
    )
    est_fin = estimate_llm_tokens(financial_table)
    assert est_fin == len(financial_table) // 4
    assert 60 <= est_fin <= 120

    # Large multi-page string
    large_text = financial_table * 200
    assert estimate_llm_tokens(large_text) == len(large_text) // 4


@pytest.mark.parametrize("bad_text", [None, 123, ["hello"], {"text": "hi"}])
def test_estimate_llm_tokens_rejects_non_string(bad_text: Any) -> None:
    with pytest.raises(ValueError, match="text must be a str"):
        estimate_llm_tokens(bad_text)


# ---------------------------------------------------------------------------
# 4. Malformed inputs, corrupted cache files & offline guarantees
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad_messages", "match"),
    [
        (None, "non-empty list"),
        ("What was revenue?", "non-empty list"),
        ([], "must not be empty"),
        (["not a dict"], "must be a dict"),
        ([{"role": "user"}], "missing required key"),
        ([{"content": "hello"}], "missing required key"),
        ([{"role": "user", "content": "hi", "extra": 1}], "unexpected key"),
        ([{"role": "tool", "content": "hi"}], "invalid role"),
        ([{"role": "user", "content": 123}], "'content' must be a str"),
        ([{"role": "user", "content": ""}], "non-empty content"),
        ([{"role": "system", "content": "System only"}], "at least one 'user' or 'assistant'"),
    ],
)
def test_count_llm_tokens_rejects_malformed_messages(bad_messages: Any, match: str) -> None:
    fake = FakeTokenClient()
    with pytest.raises(ValueError, match=match):
        count_llm_tokens(bad_messages, LLMConfig(), client=fake)
    assert fake.calls == 0


def test_count_llm_tokens_rejects_invalid_config_and_bad_client_response(tmp_path: Path) -> None:
    valid_msgs = [{"role": "user", "content": "Valid question"}]

    with pytest.raises(ValueError, match="LLMConfig"):
        count_llm_tokens(valid_msgs, "not-a-config", client=FakeTokenClient())  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="cfg.model"):
        count_llm_tokens(valid_msgs, LLMConfig(model="   "), client=FakeTokenClient())

    for bad_token_val in (-5, True, "42", None):
        bad_client = FakeTokenClient(return_tokens=bad_token_val)
        with pytest.raises(ValueError, match="invalid input_tokens"):
            count_llm_tokens(valid_msgs, LLMConfig(), client=bad_client)

    assert not (tmp_path / CACHE_DIR).exists()


@pytest.mark.parametrize(
    "corrupted_payload",
    [
        "{truncated json",
        "[1, 2, 3]",
        '{"model": "claude-haiku-5-5"}',
        '{"model": "claude-haiku-5-5", "input_tokens": -1}',
        '{"model": "claude-haiku-5-5", "input_tokens": true}',
        '{"model": "claude-haiku-5-5", "input_tokens": "99"}',
    ],
)
def test_corrupted_cache_file_recovers_and_overwrites_cleanly(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    corrupted_payload: str,
) -> None:
    cfg = LLMConfig(model="claude-haiku-5-5", cache=True)
    messages = [{"role": "user", "content": "Recover from corrupted cache"}]

    # Seed a valid cache entry first to discover its deterministic path.
    seed_client = FakeTokenClient(return_tokens=77)
    assert count_llm_tokens(messages, cfg, client=seed_client) == 77
    cache_file = next((tmp_path / CACHE_DIR).glob("*.json"))

    # Corrupt the file on disk.
    cache_file.write_text(corrupted_payload, encoding="utf-8")

    repair_client = FakeTokenClient(return_tokens=88)
    with caplog.at_level("WARNING"):
        repaired = count_llm_tokens(messages, cfg, client=repair_client)

    assert repaired == 88
    assert repair_client.calls == 1
    assert "token cache" in caplog.text.lower()

    # Subsequent call hits the repaired cache file without calling the client.
    assert count_llm_tokens(messages, cfg, client=repair_client) == 88
    assert repair_client.calls == 1


def test_caller_message_mutation_does_not_leak_and_offline_missing_sdk_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    cfg = LLMConfig(cache=False)
    fake = FakeTokenClient(return_tokens=29)
    user_msg = {"role": "user", "content": "Original question"}
    messages = [user_msg]

    assert count_llm_tokens(messages, cfg, client=fake) == 29
    user_msg["content"] = "Mutated later"
    assert fake.recorded_kwargs[0]["messages"] == [{"role": "user", "content": "Original question"}]

    # Simulate an offline CI environment without `anthropic` installed on a cache miss.
    real_import = builtins.__import__

    def block_anthropic(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "anthropic":
            raise ImportError("No module named 'anthropic'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_anthropic)
    with pytest.raises(RuntimeError, match="anthropic"):
        count_llm_tokens([{"role": "user", "content": "Uncached offline"}], cfg, client=None)


def test_calibration_script_dry_run_and_missing_key_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import importlib.util
    import sys

    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root / "scripts" / "calibrate_token_estimate.py"
    spec = importlib.util.spec_from_file_location("calibrate_token_estimate", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)

    # --dry-run succeeds offline and leaves no cache artifacts in cwd
    assert module.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "OFFLINE DRY-RUN" in out
    assert "| P01 |" in out and "| P10 |" in out
    assert not (tmp_path / CACHE_DIR).exists()

    # Live mode without ANTHROPIC_API_KEY fails fast with exit code 2
    assert module.main([]) == 2
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY" in err
