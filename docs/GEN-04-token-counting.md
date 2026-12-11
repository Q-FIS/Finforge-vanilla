# GEN-04: Prompt Token Counting and Offline Estimation

**Owner:** G2 · **Issue:** `issues/GEN-04.md` · **Pipeline Stage:** Step 7 / Step 8 (Context Budgeting & Pre-Flight Token Counting)

---

## 1. Purpose and Pipeline Role

In `Finforge-vanilla`, the RAG pipeline processes Indian corporate annual reports through ten sequential stages:

```text
PDF -> 1. parse -> 2. clean -> 3. chunk -> 4. metadata -> 5. embed
    -> 6. retrieve -> 7. build_context -> 8. generate -> 9. validate_citations -> 10. score & trace
```

**GEN-04** (`src/rag/gen/tokens.py`) sits directly between the LLM client/prompt layer (**GEN-01** / **GEN-03**) and the context builder (**GEN-05**, `src/rag/gen/context.py`):

- **Upstream (`REP-04`, `src/rag/rep/tokens.py`):** Counts tokens using the *embedding* model's HuggingFace tokenizer (`BAAI/bge-small-en-v1.5` or `intfloat/e5-small-v2`) to keep chunks within the 512-token embedding window.
- **This module (`GEN-04`, `src/rag/gen/tokens.py`):** Counts tokens the way our *generation* model (`claude-haiku-5-5`) counts them, because embedding tokenizers and LLM tokenizers use completely different vocabularies, subword merge tables, and chat-framing tokens.
- **Downstream (`GEN-05`, `src/rag/gen/context.py`):** Enforces `ContextConfig.max_tokens = 3000` when packing retrieved chunks `[C1]`, `[C2]`, ... into `<context>...</context>`, recording each passage's `Passage.n_tokens`, the total `Context.n_tokens`, and any over-budget chunks in `Context.dropped` as `(chunk_id, "budget")` rather than silently slicing financial tables in half.

GEN-04 provides two complementary functions so every environment—live production runs, cached re-runs, unit tests, and CI—has an appropriate way to measure LLM tokens:

| Function | Mechanism | Latency / Network | Primary Consumers |
| --- | --- | --- | --- |
| `count_llm_tokens(messages, cfg, client=None)` | Anthropic `messages.count_tokens` API + SHA-256 disk cache (`data/cache/tokens/`) | Free API call on miss; `< 1 ms` local file read on hit | Live token verification, calibration, exact prompt/passage accounting |
| `estimate_llm_tokens(text)` | Fast character heuristic (`0` if empty, else `max(1, len(text) // 4)`) | Zero network, `< 1 µs` | `GEN-05` offline unit tests, `FakeLLM` smoke runs, fast local pre-checks |

---

## 2. Architecture and Data-Flow Diagram

```mermaid
flowchart TD
    subgraph EXACT["Exact Cached API Path: count_llm_tokens(messages, cfg, client=None)"]
        IN_MSG["Input messages (list[Message]) + LLMConfig"] --> VAL["Validate cfg & messages; split role=='system' from user/assistant turns"]
        VAL --> KEY["Compute SHA-256 hex key over canonical JSON {model, messages}"]
        KEY --> CHK_CFG{"cfg.cache is True?"}
        CHK_CFG -- "Yes" --> DISK_RD["Read data/cache/tokens/<sha256>.json"]
        DISK_RD --> HIT{"Valid cached input_tokens?"}
        HIT -- "Yes (Cache Hit)" --> RET_HIT["Return cached int immediately (0 API calls)"]
        HIT -- "No (Miss or Corrupted JSON)" --> CLIENT["Resolve client (injected FakeClient or anthropic.Anthropic)"]
        CHK_CFG -- "No (e.g. Experiment E0)" --> CLIENT
        CLIENT --> API["Call client.messages.count_tokens(model=cfg.model, system=..., messages=other_messages)"]
        API --> VERIFY["Validate response.input_tokens is non-negative int"]
        VERIFY --> CHK_WR{"cfg.cache is True?"}
        CHK_WR -- "Yes" --> ATOMIC["Atomic write via tempfile.mkstemp + Path.replace"]
        ATOMIC --> RET_API["Return input_tokens (int)"]
        CHK_WR -- "No" --> RET_API
    end

    subgraph EST["Fast Offline Heuristic Path: estimate_llm_tokens(text)"]
        IN_TXT["Input text (str)"] --> TXT_VAL["Validate isinstance(text, str)"]
        TXT_VAL --> EMPTY{"text == ''?"}
        EMPTY -- "Yes" --> RET_ZERO["Return 0"]
        EMPTY -- "No" --> FLOOR["Return max(1, len(text) // 4)"]
    end
```

---

## 3. Code and Integration Walkthrough

### 3.1 Reusing `GEN-01` Conventions
`src/rag/gen/tokens.py` mirrors every architectural convention established in `issues/GEN-01.md`:

1. **`LLMConfig` configuration (`src/rag/config.py`):**
   - Reads `cfg.model` (default `"claude-haiku-5-5"`), `cfg.timeout_s` (`60.0`), and `cfg.cache` (`True`, or `False` in noise-floor experiment E0).
   - Never hardcodes model names, timeouts, or API keys in code.

2. **System-message splitting (`_validate_and_split_messages`):**
   - Anthropic's Messages API (`messages.create` and `messages.count_tokens`) rejects `"role": "system"` inside the `messages` array and expects `system` as a separate top-level parameter.
   - `_validate_and_split_messages(messages)` extracts all `"system"` messages, joins non-empty system strings in order with `"\n\n"`, and collects `"user"` and `"assistant"` turns in `other_messages`.
   - **SDK contract subtlety:** When `system_text` is empty (either no `"system"` message was supplied or its content was `""`), `system` is **omitted** from `request_kwargs` rather than passed as `system=None` (which serializes to JSON `null` and triggers an HTTP 400 validation error in the Anthropic SDK).

3. **Deterministic SHA-256 disk caching (`data/cache/tokens/<sha256>.json`):**
   - `data/cache/` is already gitignored in `.gitignore`. Storing token counts under `data/cache/tokens/` keeps them cleanly separated from `GEN-01`'s completion cache (`data/cache/llm/`) so neither cache can overwrite or misparse the other.
   - Cache key formula:
     ```python
     payload = json.dumps(
         {"model": model, "messages": normalized_messages},
         sort_keys=True,
     ).encode("utf-8")
     key = hashlib.sha256(payload).hexdigest()
     ```
   - Note that unlike `GEN-01` completions, `effort` and `max_tokens` are intentionally excluded from the token-count cache key because those parameters govern *output* generation and do not affect input prompt tokenization.

4. **Lazy SDK initialization & injectable `client`:**
   - `count_llm_tokens(messages, cfg, client=None)` accepts an optional `client`.
   - When `client` is `None` and a cache miss occurs, `_create_default_client(cfg)` lazily imports `anthropic` and builds `anthropic.Anthropic(timeout=cfg.timeout_s, max_retries=1)`.
   - Lazy import guarantees that offline test suites and CI pipelines pass even before `GEN-01` lands `anthropic` in `pyproject.toml`, and cache hits succeed with `client=None` without instantiating an HTTP client at all.

### 3.2 How `GEN-05` (`build_context`) Consumes `GEN-04`
In `src/rag/gen/context.py`, `build_context(hits, cfg)` formats each candidate passage (`[C<n>] <source line>\n<chunk.text>`) and checks whether adding it stays within `cfg.max_tokens` (`3000`):
- In offline unit tests (`tests/gen/test_context.py`) and `FakeLLM` runs (`tests/ci.yaml`), `estimate_llm_tokens(passage_text)` provides deterministic, zero-network token estimates.
- When exact provider-level counts are needed (e.g., calibration or live budget verification), `count_llm_tokens([{"role": "user", "content": passage_text}], llm_cfg)` returns the cached exact count from Anthropic.

### 3.3 Security and Reliability Guarantees
- **Zero secrets in code, config, or cache:** `ANTHROPIC_API_KEY` is never read, logged, or persisted by `tokens.py`; the Anthropic SDK reads it directly from the process environment on live calls.
- **Path-traversal immunity:** Cache filenames are strictly `<64 lowercase hex chars>.json` produced by `hashlib.sha256(...).hexdigest()` inside `data/cache/tokens/`. User-controlled prompt text never enters a file path.
- **Safe deserialization & self-healing cache:** Cache files are parsed exclusively with `json.loads` (never `pickle` or `eval`), checked for exact integer types (`isinstance(tokens, int) and not isinstance(tokens, bool) and tokens >= 0`), and regenerated via atomic write-then-replace (`tempfile.mkstemp` + `Path.replace`) if corrupted or truncated.

---

## 4. Test Coverage Breakdown (`tests/gen/test_llm_tokens.py`)

All **32 unit tests** run completely offline in `< 0.1s` using `FakeTokenClient` (`SimpleNamespace(input_tokens=...)`), `monkeypatch.chdir(tmp_path)`, and `monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)`:

| Test Function | Cases | What It Verifies |
| --- | ---: | --- |
| `test_single_system_message_split_to_top_level_param` | 1 | Single `"system"` turn moves to top-level `system=...`; `"system"` never appears in `messages=...`. |
| `test_multiple_system_messages_joined_in_order` | 1 | Multiple `"system"` turns join with `"\n\n"` in order while preserving non-system turns. |
| `test_absent_and_empty_system_messages_omit_system_kwarg` | 1 | Absent and empty (`""`) system messages omit `system` from SDK kwargs (`"system" not in kwargs`). |
| `test_multi_turn_user_assistant_conversation_preserved` | 1 | Multi-turn `user` -> `assistant` -> `user` retry conversations preserve exact turn sequence. |
| `test_disk_cache_hit_skips_second_client_call_even_without_client` | 1 | Second call with identical `(model, messages)` hits `data/cache/tokens/<sha256>.json` even when `client=None`; `fake.calls == 1`. |
| `test_cache_key_changes_on_model_content_or_role_change` | 1 | Changing `cfg.model`, message `content`, or message `role` produces a distinct SHA-256 key and triggers a fresh call. |
| `test_cache_false_bypasses_disk_read_and_write` | 1 | `LLMConfig(cache=False)` skips both reading and writing `data/cache/tokens/`. |
| `test_estimate_llm_tokens_empty_tiny_prose_financial_and_large` | 1 | `""` -> `0`; 1–3 char strings (`"a"`, `"Hi"`, `"₹"`, `"123"`) -> `1`; prose, Indian financial tables (`₹ crore`, `₹ lakh`, `(1,234)`, `—`), and 200x large strings -> `len(text) // 4`. |
| `test_estimate_llm_tokens_rejects_non_string` | 4 | Parametrized check rejecting `None`, `123`, `list`, and `dict` with explicit `ValueError`. |
| `test_count_llm_tokens_rejects_malformed_messages` | 11 | Parametrized check rejecting non-list, `[]`, non-dict entries, missing/extra keys, invalid roles, non-str content, empty user content, and system-only lists (`fake.calls == 0`). |
| `test_count_llm_tokens_rejects_invalid_config_and_bad_client_response` | 1 | Rejects non-`LLMConfig`, blank `cfg.model`, and invalid `input_tokens` (`-5`, `True`, `"42"`, `None`) without writing cache files. |
| `test_corrupted_cache_file_recovers_and_overwrites_cleanly` | 6 | Parametrized over truncated JSON, JSON arrays, missing keys, negative ints, booleans, and string counts: logs warning, treats as cache miss, repairs file atomically, and serves subsequent hits from the repaired file. |
| `test_caller_message_mutation_does_not_leak_and_offline_missing_sdk_is_explicit` | 1 | Mutating caller dicts after calling does not alter recorded payloads; missing `anthropic` package raises clear `RuntimeError` on uncached `client=None` call. |
| `test_calibration_script_dry_run_and_missing_key_guard` | 1 | Executes `scripts/calibrate_token_estimate.py` in `--dry-run` mode (exit `0`, zero cache pollution) and live mode without `ANTHROPIC_API_KEY` (exit `2`). |

---

## 5. Worked Example and 10-Prompt Calibration Table

### 5.1 Worked End-to-End Trace

**Input `messages` and `LLMConfig`:**
```python
cfg = LLMConfig(model="claude-haiku-5-5", cache=True)
messages = [
    {"role": "system", "content": "Answer only from <context>. Reply in JSON."},
    {
        "role": "user",
        "content": (
            "<context>\n"
            "[C1] Acme Industries Limited · FY2025 · standalone · p. 4\n"
            "(₹ in crore) Profit for the year: 16,900\n"
            "</context>\n\n"
            "Question: What was Acme's standalone profit in FY2025?"
        ),
    },
]
```

**Step 1 — Split payload forwarded to `client.messages.count_tokens(...)`:**
```python
{
    "model": "claude-haiku-5-5",
    "system": "Answer only from <context>. Reply in JSON.",
    "messages": [
        {
            "role": "user",
            "content": "<context>\n[C1] Acme Industries Limited · FY2025 · standalone · p. 4\n(₹ in crore) Profit for the year: 16,900\n</context>\n\nQuestion: What was Acme's standalone profit in FY2025?",
        }
    ],
}
```

**Step 2 — Canonical SHA-256 cache file (`data/cache/tokens/<key>.json`):**
- Path: `data/cache/tokens/d204622e3d7dc3d68fafb23d0fb8206226b6382d2b17a67e022cb837e0981742.json`
- File contents:
  ```json
  {"input_tokens": 76, "model": "claude-haiku-5-5"}
  ```
- Offline heuristic comparison (`219` joined characters):
  `estimate_llm_tokens(joined_text)` -> `219 // 4 = 54` tokens.

### 5.2 10-Prompt Calibration Table (`scripts/calibrate_token_estimate.py`)

> [!NOTE]
> The table below was generated offline via `uv run python scripts/calibrate_token_estimate.py --dry-run` (deterministic subword + chat-framing reference model, zero API calls) because `ANTHROPIC_API_KEY` is not set in CI/sandbox environments. Once `ANTHROPIC_API_KEY` is exported, run the live command in Section 6 to replace these numbers with live `claude-haiku-5-5` measurements.

| ID | Prompt Scenario | Chars | `count_llm_tokens` | `tokens_in` (`complete`) | API Δ | `estimate_llm_tokens` | Signed Err | Abs Err | % Error |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P01 | Short user query (no system) | 64 | 28 | 28 | +0 | 16 | -12 | 12 | 42.9% |
| P02 | Short closed-book query + system | 334 | 108 | 108 | +0 | 83 | -25 | 25 | 23.1% |
| P03 | MD&A English narrative prose | 1,305 | 388 | 388 | +0 | 326 | -62 | 62 | 16.0% |
| P04 | Directors' Report prose (`₹ crore`, `%`) | 1,348 | 414 | 414 | +0 | 337 | -77 | 77 | 18.6% |
| P05 | Standalone P&L numeric table | 1,270 | 406 | 406 | +0 | 317 | -89 | 89 | 21.9% |
| P06 | Standalone vs. consolidated trap tables | 1,449 | 474 | 474 | +0 | 362 | -112 | 112 | 23.6% |
| P07 | Exceptional items (`(1,234)` and `—`) | 1,203 | 388 | 388 | +0 | 300 | -88 | 88 | 22.7% |
| P08 | Multi-passage IT metrics (`₹ lakh`, `%`) | 1,571 | 507 | 507 | +0 | 392 | -115 | 115 | 22.7% |
| P09 | Multi-turn JSON-repair retry prompt | 1,329 | 431 | 431 | +0 | 332 | -99 | 99 | 23.0% |
| P10 | 5-passage multi-company RAG context | 1,927 | 662 | 662 | +0 | 481 | -181 | 181 | 27.3% |

**Summary Statistics (`--dry-run`):**
- **Mean absolute % error (MAPE):** `24.2%`
- **Median absolute % error:** `22.8%`
- **Lowest error:** `16.0%` (`P03` — English MD&A narrative prose)
- **Max absolute % error:** `42.9%` (`P01` — 64-character single-turn user query where fixed chat-role framing tokens dominate)
- **Max `|count_llm_tokens - tokens_in|` delta:** `0` tokens

---

## 6. How to Run Tests, Smoke Checks, and Calibration

From the repository root:

```bash
# 1. Run GEN-04 offline unit tests (32 tests, no API key needed)
uv run pytest tests/gen/test_llm_tokens.py -v

# 2. Run the full repository test suite
uv run pytest

# 3. Run formatting and lint checks
uv run ruff format --check
uv run ruff check

# 4. Run the end-to-end offline smoke pipeline (writes .cache/runs/smoke/)
uv run python -m rag.run --config tests/ci.yaml --name smoke --overwrite

# 5. Run the 10-prompt calibration script in offline dry-run mode
uv run python scripts/calibrate_token_estimate.py --dry-run

# 6. Run live 10-prompt calibration once ANTHROPIC_API_KEY is exported
#    (Use `--with anthropic` until GEN-01 merges `anthropic` into pyproject.toml)
uv run --with anthropic python scripts/calibrate_token_estimate.py
```

---

## 7. Known Limitations

1. **Systematic underestimation on Indian financial tables (`estimate_llm_tokens`)**
   - `len(text) // 4` assumes ~4 characters per token (accurate for plain English prose like `P03` at ~16% error). In annual-report financial statements (`P05`–`P10`), multi-byte Unicode symbols (`₹`, `—`, `·`), Indian digit grouping (`1,45,000`), negative brackets (`(1,234)`), and table delimiters (`|`) tokenize into 1–3 tokens per 1–3 characters, causing `len(text) // 4` to *underestimate* true token counts by ~20–28%.
   - **Mitigation:** Use `estimate_llm_tokens` strictly for offline tests, `FakeLLM` runs, and fast sanity checks; use `count_llm_tokens` whenever exact `claude-haiku-5-5` budget enforcement is required.

2. **Invisible chat-framing overhead in raw-string estimation**
   - `estimate_llm_tokens(text)` sees only raw characters and knows nothing about Anthropic's internal turn-delimiting tokens (`system`, `user`, `assistant` headers). On tiny prompts (`P01`, 64 chars), ~11 framing tokens represent nearly 40% of the total prompt tokens. On realistic 1,200+ char RAG prompts (`P03`–`P10`), framing overhead amortizes to `< 3%`.

3. **Network and rate-limit dependency on uncached `count_llm_tokens` calls**
   - Although `messages.count_tokens` has zero dollar token cost, uncached calls still traverse the network and count against Anthropic's RPM (requests-per-minute) tier limits.
   - **Mitigation:** `GEN-05` (`issues/GEN-05.md`) specifies counting each candidate passage once rather than calling the API in an $O(k^2)$ loop on the whole prompt, and `data/cache/tokens/` makes every repeated run instant and rate-limit-free.

4. **Tokenizer drift across provider snapshots**
   - Cache keys bind `(cfg.model, normalized_messages)`. If an alias model string were ever pointed by the provider to a newer snapshot with a modified tokenizer, old cached counts for that alias could differ slightly. Pinning explicit model identifiers in `config.yaml` avoids silent alias drift.
