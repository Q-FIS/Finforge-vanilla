"""Talk to the language model (the LLM).

Owner: G1        Issue: GEN-01 (issues/GEN-01.md)

complete(messages) sends a conversation to the model and returns two
things: the model's reply text, and a Usage record (tokens, time, cost).

FakeLLM is finished and stays forever: tests use it so they never need an
API key. AnthropicLLM talks to Anthropic's Messages API (claude-haiku-5-5)
and caches replies on disk under data/cache/llm/.
"""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import anthropic

from rag.config import LLMConfig
from rag.schema import Usage

# A message looks like {"role": "user", "content": "What was revenue?"}.
# role is "system", "user" or "assistant".
Message = dict[str, str]

_VALID_ROLES = frozenset({"system", "user", "assistant"})
_CACHE_DIR = Path("data/cache/llm")


def _validate_and_split_messages(messages: list[Message]) -> tuple[str, list[Message]]:
    """Validate message dicts and split system turns from user/assistant turns."""
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages must be a non-empty list of {'role', 'content'} dicts")

    system_parts: list[str] = []
    other_messages: list[Message] = []

    for idx, msg in enumerate(messages):
        if not isinstance(msg, dict):
            raise ValueError(f"messages[{idx}] must be a dict, got {type(msg).__name__}")
        if set(msg.keys()) != {"role", "content"}:
            raise ValueError(
                f"messages[{idx}] must contain exact keys {{'role', 'content'}}, "
                f"got {sorted(msg.keys())}"
            )
        role = msg["role"]
        content = msg["content"]
        if not isinstance(role, str) or role not in _VALID_ROLES:
            raise ValueError(
                f"messages[{idx}]['role'] must be 'system', 'user', or 'assistant', got {role!r}"
            )
        if not isinstance(content, str):
            raise ValueError(
                f"messages[{idx}]['content'] must be a str, got {type(content).__name__}"
            )

        if role == "system":
            if content:
                system_parts.append(content)
        else:
            other_messages.append({"role": role, "content": content})

    if not other_messages:
        raise ValueError(
            "messages must include at least one non-system ('user' or 'assistant') message"
        )

    return "\n\n".join(system_parts), other_messages


def _cache_key(cfg: LLMConfig, messages: list[Message]) -> str:
    """Compute the deterministic SHA-256 cache key over all answer-affecting inputs."""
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


def _read_cache(cache_path: Path) -> tuple[str, Usage] | None:
    """Load a cached (reply, Usage) pair, or warn and return None if missing/corrupted."""
    if not cache_path.is_file():
        return None

    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("cache root must be a JSON object")

        reply = payload.get("reply")
        raw_usage = payload.get("usage")
        if not isinstance(reply, str):
            raise ValueError("cache 'reply' must be a string")
        if not isinstance(raw_usage, dict):
            raise ValueError("cache 'usage' must be a JSON object")

        model = raw_usage["model"]
        prompt_version = raw_usage.get("prompt_version", "")
        tokens_in = raw_usage["tokens_in"]
        tokens_out = raw_usage["tokens_out"]
        latency_ms = raw_usage["latency_ms"]

        if not isinstance(model, str) or not isinstance(prompt_version, str):
            raise ValueError("cache usage string fields have invalid types")
        if (
            not isinstance(tokens_in, int)
            or isinstance(tokens_in, bool)
            or not isinstance(tokens_out, int)
            or isinstance(tokens_out, bool)
        ):
            raise ValueError("cache usage token counts must be integers")
        if not isinstance(latency_ms, (int, float)) or isinstance(latency_ms, bool):
            raise ValueError("cache usage latency_ms must be numeric")

        usage = Usage(
            model=model,
            prompt_version=prompt_version,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=float(latency_ms),
            cached=True,
        )
        return reply, usage
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logging.warning(
            "Corrupted or unreadable LLM cache file %s (%s); treating as cache miss.",
            cache_path,
            exc,
        )
        return None


def _write_cache_atomic(cache_path: Path, reply: str, usage: Usage) -> None:
    """Atomically write {'reply': reply, 'usage': asdict(usage)} via temp file + replace."""
    cache_dir = cache_path.parent
    cache_dir.mkdir(parents=True, exist_ok=True)
    serialized = (
        json.dumps({"reply": reply, "usage": asdict(usage)}, ensure_ascii=False, indent=2) + "\n"
    )
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=cache_dir,
            prefix=f".{cache_path.stem}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(serialized)
        tmp_path.replace(cache_path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


class LLM:
    """What every LLM client has: a complete() method."""

    def complete(self, messages: list[Message]) -> tuple[str, Usage]:
        raise NotImplementedError


class FakeLLM(LLM):
    """A pretend model that needs no API key.

    By default: if the prompt contains a passage tagged [C1], it "answers"
    and cites [C1]; otherwise it says there is not enough evidence.

    For tests you can give it exact replies to return, one per call:
        FakeLLM(replies=["not json", '{"status": "answered", ...}'])
    """

    def __init__(self, replies: list[str] | None = None) -> None:
        self.replies = replies or []
        self.calls = 0

    def complete(self, messages: list[Message]) -> tuple[str, Usage]:
        start = time.perf_counter()
        prompt = "\n".join(message["content"] for message in messages)

        if self.replies:
            reply = self.replies[self.calls % len(self.replies)]
        elif "[C1]" in prompt:
            reply = json.dumps(
                {
                    "status": "answered",
                    "answer": "Fake answer [C1]",
                    "citations": [{"tag": "C1", "quote": ""}],
                }
            )
        else:
            reply = json.dumps({"status": "insufficient_evidence", "answer": "", "citations": []})
        self.calls += 1

        usage = Usage(
            model="fake-llm",
            prompt_version="",  # generate_answer() fills this in
            tokens_in=len(prompt.split()),
            tokens_out=len(reply.split()),
            latency_ms=(time.perf_counter() - start) * 1000,
            cached=False,
        )
        return reply, usage


class AnthropicLLM(LLM):
    """Real Anthropic Messages API client with deterministic disk caching."""

    def __init__(self, cfg: LLMConfig, client: Any | None = None) -> None:
        self.cfg = cfg
        self.client = (
            client
            if client is not None
            else anthropic.Anthropic(timeout=cfg.timeout_s, max_retries=1)
        )

    def complete(self, messages: list[Message]) -> tuple[str, Usage]:
        system_text, other_messages = _validate_and_split_messages(messages)

        cache_path: Path | None = None
        if self.cfg.cache:
            key = _cache_key(self.cfg, messages)
            cache_path = _CACHE_DIR / f"{key}.json"
            hit = _read_cache(cache_path)
            if hit is not None:
                return hit

        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "max_tokens": self.cfg.max_tokens,
            "messages": other_messages,
            "output_config": {"effort": self.cfg.effort},
        }
        if system_text:
            kwargs["system"] = system_text

        t0 = time.perf_counter()
        response = self.client.messages.create(**kwargs)
        t1 = time.perf_counter()
        latency_ms = (t1 - t0) * 1000.0

        reply = "".join(block.text for block in response.content if block.type == "text")
        tokens_in = response.usage.input_tokens
        tokens_out = response.usage.output_tokens

        if response.stop_reason == "max_tokens":
            logging.warning(
                "AnthropicLLM reply was truncated at max_tokens "
                "(model=%s, max_tokens=%d, tokens_out=%d).",
                self.cfg.model,
                self.cfg.max_tokens,
                tokens_out,
            )

        usage = Usage(
            model=self.cfg.model,
            prompt_version="",  # generate_answer() fills this in
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
            cached=False,
        )

        if self.cfg.cache and cache_path is not None:
            _write_cache_atomic(cache_path, reply, usage)

        return reply, usage


def get_llm(cfg: LLMConfig) -> LLM:
    """The LLM client the config asks for."""
    if cfg.fake:
        return FakeLLM()
    return AnthropicLLM(cfg)
