# GEN-01: Anthropic LLM Client & Deterministic Disk Cache — Implementation Guide

**Issue:** `issues/GEN-01.md` · **Owner:** Team 3 — Generation (`G1`)  
**Production module:** `src/rag/gen/llm.py`  
**Unit & integration tests:** `tests/gen/test_llm.py`

---

## 1. Purpose & Pipeline Role

In the Finforge RAG pipeline, **Step 8 (`generate_answer`)** turns a rendered `Context` (`GEN-05`) and prompt template (`GEN-03`) into a conversation (`list[Message]`) and hands it to an `LLM` client via `llm.complete(messages)`. `src/rag/gen/llm.py` is the sole boundary between Finforge and Anthropic's Messages API (`claude-haiku-5-5`):

```text
run_pipeline() [EVAL-05] ──► get_llm(cfg.llm) ──► FakeLLM      (cfg.fake == True: CI & unit tests)
                                              └─► AnthropicLLM (cfg.fake == False: live & cached runs)
                                                       │
generate_answer() [GEN-07] ──► llm.complete(messages) ─┴─► (reply: str, Usage)
                                                               │
                                                               ├──► parse_answer() [GEN-06]
                                                               └──► Result.answer.usage [EVAL-05]
```

Specifically, `src/rag/gen/llm.py` enforces four contracts across the codebase:

1. **Generation & retry contract (`GEN-06` / `GEN-07`):** Accepts `messages: list[dict[str, str]]` containing `"system"`, `"user"`, and `"assistant"` turns (supporting multi-turn JSON repair in `GEN-07`), strips reasoning blocks from `response.content`, and returns `(reply, Usage)` with `prompt_version=""` ready for `generate_answer()` to stamp `usage.prompt_version = cfg.template`.
2. **Token-counting alignment (`GEN-04`):** Establishes the exact system-message extraction rule (`_validate_and_split_messages`) and SHA-256 disk-cache pattern reused by `src/rag/gen/tokens.py` (`count_llm_tokens`), ensuring prompt token pre-counts match `Usage.tokens_in` reported by live calls.
3. **Zero-cost rerun & Experiment E0 contract (`DECISIONS.md` D3, `EVAL-10`):** Hashes `(model, effort, max_tokens, messages)` into `data/cache/llm/<sha256>.json` when `cfg.cache=True` so re-scoring or re-tracing an experiment costs zero API spend, while bypassing cache reads and writes completely when `cfg.cache=False` so Experiment E0 can measure the true run-to-run noise floor.
4. **Offline CI safety (`tests/ci.yaml`):** Routes `get_llm(LLMConfig(fake=True))` to `FakeLLM` and supports constructor injection `AnthropicLLM(cfg, client=FakeClient())` so automated tests never require `ANTHROPIC_API_KEY` or network access.

---

## 2. Architecture & Data-Flow Diagram

```mermaid
flowchart TD
    Start["Inputs: messages: list of Message, self.cfg: LLMConfig"] --> Validate["_validate_and_split_messages: check non-empty list, roles, str contents"]
    Validate -- "Invalid / empty / no user-assistant turn" --> RaiseVal["Raise ValueError before touching disk or API"]
    Validate -- "Valid" --> Split["Extract system_text joined with blank line; keep other_messages"]

    Split --> CacheEnabled{"Is self.cfg.cache True?"}
    CacheEnabled -- "Yes" --> HashKey["Compute key = SHA-256 of canonical JSON (model, effort, max_tokens, messages)"]
    HashKey --> CheckDisk{"Valid file at data/cache/llm/{key}.json?"}
    CheckDisk -- "Yes (cache hit)" --> ReturnHit["Build fresh Usage(..., cached=True) and return (reply, usage)"]
    CheckDisk -- "Corrupted JSON / schema" --> WarnCorrupt["logging.warning(...) and treat as cache miss"]
    CheckDisk -- "No (cache miss)" --> BuildKwargs
    WarnCorrupt --> BuildKwargs
    CacheEnabled -- "No (Experiment E0)" --> BuildKwargs

    BuildKwargs["Build kwargs: model, max_tokens, messages=other_messages, output_config={'effort': cfg.effort}; add system iff non-empty; NEVER pass temperature"] --> CallAPI["Measure t0..t1 with time.perf_counter(); call client.messages.create(**kwargs)"]
    CallAPI -- "APIStatusError / APIConnectionError after SDK retry" --> PropagateErr["Propagate exception untouched; write nothing to cache"]
    CallAPI -- "200 OK" --> FilterBlocks["Extract text only: join b.text for b in response.content if b.type == 'text'"]

    FilterBlocks --> StopCheck{"response.stop_reason == 'max_tokens'?"}
    StopCheck -- "Yes" --> WarnTrunc["logging.warning(...) with model, max_tokens, tokens_out"]
    StopCheck -- "No" --> MakeUsage
    WarnTrunc --> MakeUsage["Construct Usage(model, prompt_version='', tokens_in, tokens_out, latency_ms, cached=False)"]

    MakeUsage --> ShouldWrite{"Is self.cfg.cache True?"}
    ShouldWrite -- "Yes" --> AtomicWrite["mkdir(parents=True, exist_ok=True); write .tmp in data/cache/llm/ + Path.replace"]
    ShouldWrite -- "No" --> ReturnMiss["Return (reply, usage)"]
    AtomicWrite --> ReturnMiss
```

---

## 3. Code & Design Walkthrough

### 3.1 Why `temperature` Is Omitted and `output_config={"effort": ...}` Is Used
Per `DECISIONS.md` D3 and `issues/GEN-01.md`, `claude-haiku-5-5` rejects any `temperature` parameter with an HTTP `400` error. Instead, generation behavior and reasoning depth are controlled via `output_config={"effort": self.cfg.effort}` (`"low"`, `"medium"`, or `"high"`, defaulting to `"low"` in `config.yaml`). `AnthropicLLM.complete()` never puts `"temperature"` in `kwargs`.

### 3.2 Filtering Thinking Blocks & Detecting `max_tokens` Truncation
Because `claude-haiku-5-5` performs internal reasoning before emitting its final answer, `response.content` can contain blocks with `type == "thinking"` (or `type == "redacted_thinking"`) alongside one or more `type == "text"` blocks:
- Concatenating raw block attributes blindly or assuming `response.content[0].text` would either crash with `AttributeError` on a thinking block or leak chain-of-thought prose ahead of the JSON payload, breaking `parse_answer()` (`GEN-06`).
- `reply = "".join(block.text for block in response.content if block.type == "text")` extracts strictly the visible assistant reply—and safely returns `""` if the entire `max_tokens` budget (4,000 in `config.yaml`) was exhausted inside a thinking block before any text block started.
- Whenever `response.stop_reason == "max_tokens"`, `AnthropicLLM` emits `logging.warning(...)` naming `model`, `max_tokens`, and `tokens_out` so truncated JSON replies are immediately diagnosable in console logs.

### 3.3 System-Message Splitting & Input Validation
OpenAI-style chat lists keep `{"role": "system", "content": ...}` inside `messages`, whereas Anthropic's Messages API requires `system` as a separate top-level parameter and rejects `"system"` roles inside `messages`. `_validate_and_split_messages(messages)`:
1. Rejects empty lists, non-lists, non-dict items, unexpected/missing keys, invalid roles outside `{"system", "user", "assistant"}`, non-string contents, and conversations with zero `"user"`/`"assistant"` turns by raising `ValueError` **before** touching disk or the network.
2. Joins multiple non-empty system messages with `"\n\n"` without mutating the caller's `messages` list in place.
3. Adds `kwargs["system"] = system_text` **only when `system_text` is non-empty**—never passing `system=None`, which the Anthropic v2 SDK (`Union[str, Iterable[TextBlockParam]] | Omit`) would otherwise serialize as JSON `null`.

### 3.4 Deterministic SHA-256 Disk Cache (`data/cache/llm/<key>.json`)
- **Complete cache-key schema:** `_cache_key(self.cfg, messages)` hashes canonical JSON (`sort_keys=True`, UTF-8 bytes) over `model`, `effort`, `max_tokens`, and the **unsplit** `messages` list (including `system` messages and full multi-turn history). Changing a single prompt word, switching `effort` from `"low"` to `"medium"`, or lowering `max_tokens` produces a completely new SHA-256 filename.
- **Relative path resolution:** `_CACHE_DIR = Path("data/cache/llm")` is a relative `Path` resolved against the process's current working directory at call time, allowing tests to isolate all cache I/O via `monkeypatch.chdir(tmp_path)`.
- **Atomic writes:** `_write_cache_atomic()` writes to a `tempfile.NamedTemporaryFile(dir=cache_dir, delete=False)` in the **same directory** (same filesystem) and commits via `tmp_path.replace(cache_path)` (`rename(2)`), cleaning up `.tmp` on error so an interrupted run never leaves a half-written JSON file.
- **Corrupted-cache self-repair & immutable `Usage`:** If an existing cache file contains truncated JSON or invalid field types (including `bool` masquerading as `int`), `_read_cache()` logs a warning, returns `None` (cache miss), and overwrites the bad file cleanly after a fresh API call. On a valid hit, `_read_cache()` instantiates a fresh `Usage(..., cached=True)` so in-place mutations like `usage.prompt_version = cfg.template` in `generate_answer()` never leak across calls.
- **`cache=False` bypass (Experiment E0):** When `self.cfg.cache` is `False`, `complete()` skips both `_read_cache()` and `_write_cache_atomic()`, guaranteeing live sampling for `EVAL-10` even when `data/cache/llm/` already holds cached responses.

### 3.5 Bounded SDK Retries & Fail-Fast Error Propagation
`AnthropicLLM.__init__` initializes `anthropic.Anthropic(timeout=cfg.timeout_s, max_retries=1)` without ever reading or storing `ANTHROPIC_API_KEY` in application code. The SDK automatically retries once on transient timeouts, HTTP `429` rate limits, and `5xx` server errors. If the retry still fails, `anthropic.APIStatusError` and `anthropic.APIConnectionError` propagate directly to the caller—failed calls are never swallowed into fake empty answers and never written to the disk cache.

---

## 4. Test Coverage Breakdown (`tests/gen/test_llm.py`)

All 33 test items (across 12 test functions) execute completely offline in `< 1s` using `FakeClient` (a `SimpleNamespace`-based double exposing `client.messages.create`) and `monkeypatch.chdir(tmp_path)`:

| Test Function | Cases | What It Verifies |
| --- | --- | --- |
| `test_happy_path_reply_and_usage_fields` | 1 | `reply`, `Usage.model`, `prompt_version == ""`, `tokens_in`, `tokens_out`, `latency_ms >= 0.0`, and `cached is False` on a cache miss. |
| `test_thinking_blocks_filtered_and_multiple_text_blocks_joined` | 1 | Strips `thinking` and `redacted_thinking` blocks while concatenating multiple `text` blocks in order. |
| `test_max_tokens_stop_reason_logs_warning` | 1 | No warning on `end_turn`; logs `WARNING` naming model, `max_tokens`, and `tokens_out` on `max_tokens` (including thinking-only exhaustion returning `""`). |
| `test_disk_cache_hit_skips_second_api_call` | 1 | Identical second call keeps `fake.calls == 1`, returns `cached is True`, leaves zero `.tmp` files, and isolates `usage.prompt_version` mutations. |
| `test_cache_key_sensitive_to_all_config_and_message_inputs` | 7 | Changing `model`, `effort` (`medium`/`high`), `max_tokens`, system text, user text, or message role triggers a cache miss (`fake.calls == 2`). |
| `test_cache_false_bypasses_read_and_write` | 1 | `cache=False` calls `fake` twice, writes no cache folder, and ignores pre-existing cached files on disk (Experiment E0). |
| `test_corrupted_cache_logs_warning_and_overwrites_cleanly` | 6 | Malformed JSON and bad schema payloads (`[]`, non-str reply, missing fields, `bool` token count) log a warning, recompute via `fake`, and repair the file on disk. |
| `test_request_kwargs_system_split_effort_and_no_temperature` | 1 | Single & multi-system extraction (`"\n\n"`), omitting `system` when absent/empty, preserving caller `messages`, `output_config={"effort": ...}`, and `"temperature" not in kwargs`. |
| `test_api_errors_propagate_untouched_and_are_not_cached` | 1 | `APIConnectionError` and `APIStatusError` propagate untouched as the exact raised instance and write nothing to `data/cache/llm/`. |
| `test_get_llm_factory_routing_and_sdk_init_kwargs` | 1 | `get_llm(fake=True)` -> `FakeLLM`; `get_llm(fake=False)` -> `AnthropicLLM` passing `timeout=cfg.timeout_s, max_retries=1` with no hardcoded `api_key`. |
| `test_input_validation_rejects_empty_or_malformed_messages` | 11 | Rejects `[]`, `None`, non-lists, non-dicts, missing/extra keys, unknown roles, non-string fields, and system-only prompts with `ValueError` before touching cache or `fake`. |
| `test_integration_with_generate_answer_fills_prompt_version` | 1 | End-to-end `generate_answer()` integration with `AnthropicLLM`: parses JSON after stripping thinking blocks, stamps `prompt_version="grounded_v1"`, and hits disk cache on repeat call. |

---

## 5. Worked Example

Suppose `generate_answer()` calls `AnthropicLLM(LLMConfig()).complete(messages)` with:

```python
messages = [
    {"role": "system", "content": "Answer only from the passages. Reply in JSON."},
    {
        "role": "user",
        "content": (
            "<context>\n"
            "[C1] acme · FY2025 · standalone · p. 4\n"
            "Profit for the year 16,900\n"
            "</context>\n\n"
            "Question: What was Acme standalone profit in FY2025?"
        ),
    },
]
```

### 1. Exact Request Sent to `client.messages.create(...)`
```python
{
    "model": "claude-haiku-5-5",
    "max_tokens": 4000,
    "system": "Answer only from the passages. Reply in JSON.",
    "messages": [
        {
            "role": "user",
            "content": (
                "<context>\n"
                "[C1] acme · FY2025 · standalone · p. 4\n"
                "Profit for the year 16,900\n"
                "</context>\n\n"
                "Question: What was Acme standalone profit in FY2025?"
            ),
        }
    ],
    "output_config": {"effort": "low"},
}
```

### 2. Persisted Cache File on Disk
`data/cache/llm/ef11f3adc240464f7a9a85360b6b012bfe95d38ef5b7045af299b857393153cd.json`:

```json
{
  "reply": "{\"status\": \"answered\", \"answer\": \"₹16,900 crore [C1]\", \"citations\": [{\"tag\": \"C1\", \"quote\": \"Profit for the year 16,900\"}]}",
  "usage": {
    "model": "claude-haiku-5-5",
    "prompt_version": "",
    "tokens_in": 64,
    "tokens_out": 48,
    "latency_ms": 842.6,
    "cached": false
  }
}
```

### 3. Returned `(reply, Usage)` on First Call (Miss) vs. Second Call (Hit)
- **Call 1 (cache miss, network call executed):**
  `Usage(model="claude-haiku-5-5", prompt_version="", tokens_in=64, tokens_out=48, latency_ms=842.6, cached=False)`
- **Call 2 (cache hit, zero network I/O):**
  `Usage(model="claude-haiku-5-5", prompt_version="", tokens_in=64, tokens_out=48, latency_ms=842.6, cached=True)`

---

## 6. How to Run Tests, Linters, Smoke Check & Manual Live Call

```bash
# 1. Confirm STUB(GEN-01) is completely removed from src/
grep -rn "STUB(GEN-01)" src/

# 2. Run the GEN-01 offline unit & integration test suite
uv run pytest tests/gen/test_llm.py -v

# 3. Run the entire repository test suite
uv run pytest

# 4. Run formatting and lint checks
uv run ruff format --check && uv run ruff check

# 5. Run the offline end-to-end pipeline smoke test
uv run python -m rag.run --config tests/ci.yaml --name smoke --overwrite
```

### Manual Live Smoke Call (`Done when` Gate)
Once you export the club `ANTHROPIC_API_KEY` in your shell (`export ANTHROPIC_API_KEY=...`, never committed to files or chat), run this one-liner and paste its output into the PR description:

```bash
uv run python -c 'from rag.config import LLMConfig; from rag.gen.llm import get_llm; msgs = [{"role": "system", "content": "Answer in one word."}, {"role": "user", "content": "What is the capital of France?"}]; llm = get_llm(LLMConfig()); print("Prompt:", msgs); r1, u1 = llm.complete(msgs); print("Call 1 (live):", repr(r1), u1); r2, u2 = llm.complete(msgs); print("Call 2 (cached):", repr(r2), u2)'
```

---

## 7. Known Limitations & Follow-Ups

1. **Floating model alias vs. silent provider snapshots:** Hashing `"model": "claude-haiku-5-5"` does not detect if Anthropic updates weights behind a floating model alias; pinning an explicit dated snapshot ID in `config.yaml` (if needed) naturally invalidates the cache via the `model` field.
2. **Cached `latency_ms` reflects original inference latency:** On a cache hit, `Usage.latency_ms` preserves the wall-clock duration recorded during the original API call (while setting `Usage.cached = True`), rather than measuring the `< 1 ms` local JSON read. Latency benchmarks must filter on `usage.cached is False` or run with `llm.cache: false`.
3. **Determinism vs. variance measurement:** With `llm.cache: true` (the default in `config.yaml`), repeated runs return identical cached answers and mask stochastic sampling noise. Experiment E0 (`EVAL-10`) explicitly sets `llm.cache: false` across 3 baseline runs to quantify run-to-run score spread (`eval/noise.json`).
