"""Count tokens the way the LLM counts them, with a disk cache and offline estimate.

Owner: G2        Issue: GEN-04 (issues/GEN-04.md)

The context builder (GEN-05) enforces a strict 3,000-token passage budget and
must measure prompt text the way Anthropic's LLM tokenizes it—not the way the
embedding model (REP-04) does. This module provides two entry points:

1. `count_llm_tokens(messages, cfg, client=None)` — exact pre-flight token
   count via Anthropic's free `messages.count_tokens` endpoint, using GEN-01's
   system-message splitting and deterministic SHA-256 disk caching under
   `data/cache/tokens/`.
2. `estimate_llm_tokens(text)` — zero-latency offline heuristic (`len(text) // 4`
   with a 1-token floor on non-empty strings) used by tests and `FakeLLM` flows.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from rag.config import LLMConfig
from rag.gen.llm import Message

logger = logging.getLogger(__name__)

VALID_ROLES: frozenset[str] = frozenset({"system", "user", "assistant"})
CACHE_DIR = Path("data") / "cache" / "tokens"


def _validate_and_split_messages(
    messages: list[Message],
) -> tuple[list[Message], str, list[Message]]:
    """Validate `messages` and split `"system"` turns from `"user"`/`"assistant"` turns.

    Returns `(normalized_messages, system_text, other_messages)`:
    - `normalized_messages` is a fresh list of `{"role", "content"}` dicts in
      input order, used to compute the deterministic SHA-256 cache key.
    - `system_text` joins all non-empty `"system"` contents with `"\n\n"`.
    - `other_messages` preserves all `"user"` and `"assistant"` turns in order.
    """
    if not isinstance(messages, list):
        raise ValueError(
            f"messages must be a non-empty list of message dicts, got {type(messages).__name__}"
        )
    if not messages:
        raise ValueError("messages must not be empty")

    normalized: list[Message] = []
    system_parts: list[str] = []
    other_messages: list[Message] = []

    for idx, msg in enumerate(messages):
        if not isinstance(msg, dict):
            raise ValueError(
                f"messages[{idx}] must be a dict with 'role' and 'content', "
                f"got {type(msg).__name__}"
            )
        missing = {"role", "content"} - set(msg.keys())
        if missing:
            missing_keys = ", ".join(sorted(missing))
            raise ValueError(f"messages[{idx}] is missing required key(s): {missing_keys}")

        extra = set(msg.keys()) - {"role", "content"}
        if extra:
            extra_keys = ", ".join(sorted(str(key) for key in extra))
            raise ValueError(f"messages[{idx}] has unexpected key(s): {extra_keys}")

        role = msg["role"]
        content = msg["content"]

        if not isinstance(role, str) or role not in VALID_ROLES:
            raise ValueError(
                f"messages[{idx}] has invalid role {role!r}; "
                "expected 'system', 'user', or 'assistant'"
            )
        if not isinstance(content, str):
            raise ValueError(
                f"messages[{idx}] 'content' must be a str, got {type(content).__name__}"
            )
        if role != "system" and not content:
            raise ValueError(f"messages[{idx}] with role {role!r} must have non-empty content")

        clean_msg: Message = {"role": role, "content": content}
        normalized.append(clean_msg)
        if role == "system":
            if content:
                system_parts.append(content)
        else:
            other_messages.append(clean_msg)

    if not other_messages:
        raise ValueError("messages must include at least one 'user' or 'assistant' message")

    system_text = "\n\n".join(system_parts)
    return normalized, system_text, other_messages


def _make_cache_key(model: str, normalized_messages: list[Message]) -> str:
    """Compute a deterministic 64-char SHA-256 hex digest over `(model, messages)`."""
    payload = json.dumps(
        {"model": model, "messages": normalized_messages},
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _read_cached_tokens(cache_path: Path) -> int | None:
    """Return cached `input_tokens` if `cache_path` is valid, else `None`."""
    if not cache_path.exists():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring unreadable or corrupted token cache %s: %s", cache_path, exc)
        return None

    if not isinstance(data, dict):
        logger.warning("Ignoring malformed token cache %s: expected JSON object", cache_path)
        return None

    tokens = data.get("input_tokens")
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < 0:
        logger.warning("Ignoring malformed token cache %s: invalid input_tokens", cache_path)
        return None

    return tokens


def _write_cached_tokens(cache_path: Path, model: str, input_tokens: int) -> None:
    """Atomically persist `(model, input_tokens)` to `cache_path`."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps({"model": model, "input_tokens": input_tokens}, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=cache_path.parent, prefix=".tmp_tokens_", suffix=".json")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
        tmp_path.replace(cache_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _create_default_client(cfg: LLMConfig) -> Any:
    """Instantiate Anthropic's SDK client using GEN-01's timeout and retry settings."""
    try:
        import anthropic  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "The 'anthropic' package is required for uncached live token counting. "
            "Install it via GEN-01 (`uv add anthropic`) or inject a fake client in tests."
        ) from exc
    return anthropic.Anthropic(timeout=cfg.timeout_s, max_retries=1)


def count_llm_tokens(
    messages: list[Message],
    cfg: LLMConfig,
    client: Any | None = None,
) -> int:
    """Return the exact input token count for `messages` under `cfg.model`.

    Follows GEN-01's conventions:
    1. Extracts `"system"` message(s) into the top-level `system` argument and
       passes only `"user"`/`"assistant"` messages in `messages` (omitting
       `system` completely when absent or empty per the Anthropic SDK contract).
    2. Hashes `(cfg.model, normalized_messages)` with SHA-256 and caches the
       resulting integer in `data/cache/tokens/<sha256>.json` whenever
       `cfg.cache` is `True`.
    3. Accepts an optional `client` so unit tests and offline `--dry-run` scripts
       never touch the network or require `ANTHROPIC_API_KEY`.
    """
    if not isinstance(cfg, LLMConfig):
        raise ValueError(f"cfg must be an LLMConfig instance, got {type(cfg).__name__}")
    if not isinstance(cfg.model, str) or not cfg.model.strip():
        raise ValueError("cfg.model must be a non-empty string")

    normalized, system_text, other_messages = _validate_and_split_messages(messages)
    cache_key = _make_cache_key(cfg.model, normalized)
    cache_path = CACHE_DIR / f"{cache_key}.json"

    if cfg.cache:
        cached = _read_cached_tokens(cache_path)
        if cached is not None:
            return cached

    active_client = client if client is not None else _create_default_client(cfg)

    request_kwargs: dict[str, Any] = {
        "model": cfg.model,
        "messages": other_messages,
    }
    if system_text:
        request_kwargs["system"] = system_text

    response = active_client.messages.count_tokens(**request_kwargs)
    input_tokens = getattr(response, "input_tokens", None)
    if not isinstance(input_tokens, int) or isinstance(input_tokens, bool) or input_tokens < 0:
        raise ValueError(f"count_tokens returned invalid input_tokens: {input_tokens!r}")

    if cfg.cache:
        _write_cached_tokens(cache_path, cfg.model, input_tokens)

    return input_tokens


def estimate_llm_tokens(text: str) -> int:
    """Return a fast offline token estimate (`len(text) // 4`, minimum 1 if non-empty).

    Designed for unit tests, `FakeLLM` runs, and fast local budget checks in
    GEN-05 where network calls and API keys are unavailable.

    Typical accuracy:
    - Usually within ~15-25% on grounded English and corporate annual-report
      prompts (tending to underestimate dense numeric tables, comma-grouped
      figures like `1,45,000`, and symbols like `₹` or `—`, while missing fixed
      chat-role framing overhead on very short single-line prompts).
    - Offline `--dry-run` calibration across the 10-prompt suite in
      `scripts/calibrate_token_estimate.py` yields 24.2% mean error and 22.8%
      median error (16.0% on narrative MD&A prose, up to 42.9% on a 64-char
      single-turn query). To refresh with live `claude-haiku-5-5` API counts
      once `ANTHROPIC_API_KEY` is exported, run:
      `uv run --with anthropic python scripts/calibrate_token_estimate.py`
    """
    if not isinstance(text, str):
        raise ValueError(f"text must be a str, got {type(text).__name__}")
    if not text:
        return 0
    return max(1, len(text) // 4)
