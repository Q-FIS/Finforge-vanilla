# GEN-04: Theory, Concepts, and Engineering Principles of LLM Token Counting

**Owner:** G2 · **Issue:** `issues/GEN-04.md` · **Companion Guide:** [`docs/GEN-04-token-counting.md`](GEN-04-token-counting.md)

This document explains *from first principles* why language models count text in subword tokens, why embedding tokenizers (`REP-04`) cannot stand in for LLM tokenizers (`GEN-04`), how RAG context budgets work (`GEN-05`), and the systems-engineering principles behind pre-flight counting, heuristic calibration, content-addressed caching, and dependency injection.

---

## 1. How LLM Tokenization Works

Language models cannot ingest raw characters or strings directly; their neural embedding lookup table $E \in \mathbb{R}^{|V| \times d}$ maps integer token IDs in $\{0, 1, \dots, |V| - 1\}$ to dense vectors. Choosing what each token represents involves a fundamental three-way trade-off:

| Granularity | Vocabulary Size $|V|$ | Sequence Length $N$ | Fatal Weakness |
| --- | --- | --- | --- |
| **Word-level** (`text.split()`) | $500\text{k} - 2\text{M}+$ | Short | Explodes on typos, plurals, compound names, and unseen numbers (`<UNK>` out-of-vocabulary failures). |
| **Character / Byte-level** | $256$ (UTF-8 bytes) | $4\times$–$6\times$ longer | Transformer self-attention scales as $O(N^2)$ in compute, making 4x longer sequences ~16x more expensive. |
| **Subword (Byte-Level BPE)** | $32\text{k} - 200\text{k}$ | Compact (~4 chars/token on English) | Zero `<UNK>` tokens (falls back to raw UTF-8 bytes) while keeping frequent words intact as single tokens. |

### 1.1 Byte-Level Byte-Pair Encoding (BPE)
Modern LLMs (including Claude and GPT model families) use **byte-level BPE**:

1. **Base alphabet:** Start with all 256 possible raw bytes (`0x00`–`0xFF`). Because every valid UTF-8 string is a sequence of bytes, *every string on Earth can be tokenized without ever producing an unknown token*.
2. **Iterative frequency merges:** Over a massive training corpus, find the most frequent adjacent pair of tokens $(a, b)$ and merge them into a new token $ab$, repeating until reaching target vocabulary size $|V|$.
3. **Inference encoding:** Given input text, encode it to UTF-8 bytes, apply regex pre-tokenization (keeping words, digits, and punctuation from merging across boundaries), and replay learned merges in priority order.

### 1.2 Why Indian Corporate Financial Reports Expand Into More Tokens
Because BPE merges are learned strictly from training-corpus frequency, **common English words compress efficiently**, whereas **Indian financial notation fragments into many small tokens**:

1. **Multi-byte UTF-8 symbols (`₹`, `—`, `·`):**
   - Python's `len("₹")` reports `1` Unicode code point (`U+20B9`), but in UTF-8 `"₹"` is **3 bytes**: `0xE2 0x82 0xB9`.
   - Similarly, the nil em-dash `"—"` (`U+2014`) is **3 bytes** (`0xE2 0x80 0x94`), and the source-line separator `"·"` (`U+00B7`) is **2 bytes** (`0xC2 0xB7`).
   - Unlike ASCII `$` (`0x24`, 1 byte, ubiquitous in English web text), `₹` appears far less often in global pretraining corpora, so BPE frequently splits its 3 UTF-8 bytes into 2–3 tokens even though `len("₹") == 1`.

2. **Indian lakh/crore comma grouping (`1,45,000`):**
   - LLM pre-tokenizers deliberately restrict digit merges (typically 1 to 3 digits per token) and never merge digits across commas so models can perform arithmetic digit-by-digit.
   - Western grouping `"145,000"` splits into `["145", ",", "000"]` (3 tokens for 7 chars).
   - Indian grouping `"1,45,000"` splits into `["1", ",", "45", ",", "000"]` (**5 tokens** for 8 chars — `1.6 chars/token` instead of `4.0 chars/token`!).

3. **Accounting brackets and tabular delimiters (`(1,234)`, `|`):**
   - Negative amounts in annual reports are written `(1,234)`: parentheses, commas, and short digit runs each become separate tokens (`["(", "1", ",", "234", ")"]` -> 5 tokens for 7 chars).
   - Pipe- or whitespace-aligned financial statement rows pack dozens of short numbers and symbols per line, pushing character-to-token ratios down from `~4.2 chars/token` (prose) to `~2.2–2.8 chars/token` (tables).

---

## 2. Why Embedding Tokenizers (`REP-04`) Cannot Count LLM Tokens (`GEN-04`)

A common beginner question in a RAG codebase is: *"We already load `AutoTokenizer` in `src/rag/rep/tokens.py` (`REP-04`)—why not reuse `rep.tokens.count_tokens()` to budget our LLM prompt in `GEN-05`?"*

Because **token counts are not a property of text alone; they are a function $\text{tokens}(T, M)$ of both the text $T$ and a specific model's tokenizer $M$**:

| Dimension | `REP-04` Embedding Models (`bge-small-en-v1.5`, `e5-small-v2`) | `GEN-04` Generation Model (`claude-haiku-5-5`) |
| --- | --- | --- |
| **Algorithm** | BERT **WordPiece** (`##` continuation prefixes) | **Byte-level BPE** with regex pre-tokenization |
| **Vocabulary Size $|V|$** | `30,522` tokens | Proprietary large vocabulary (`~100k+` subwords) |
| **Case & Unicode Handling** | `bge-small` / `e5-small` strip accents or lowercase (`bert-base-uncased` lineage), mapping rare Unicode like `₹` to `[UNK]` (1 token!) | Lossless UTF-8 byte encoding: `₹` never becomes `[UNK]`; it expands into 2–3 byte/subword tokens |
| **Number Splitting** | Splits digits arbitrarily by WordPiece subwords (`##45`, `##000`) | Dedicated 1–3 digit tokenization rules |
| **Framing / Control Tokens** | Single sequence `[CLS] ... [SEP]` (+2 tokens) | Multi-turn chat framing (`system`, `user`, `assistant` role headers, ~7–15+ tokens) |
| **Hard Window Limit** | `512` tokens (silently truncates token 513+) | Large context window, bounded in our RAG design to `3,000` passage tokens (`ContextConfig.max_tokens`) |

Notice the trap on `"₹"`: an uncased BERT WordPiece tokenizer maps an unknown symbol `"₹"` to a single `[UNK]` token (`1` token), whereas a byte-level BPE LLM tokenizer preserves all 3 UTF-8 bytes across `2–3` tokens! Using `REP-04` to budget `GEN-05` would systematically miscount financial tables and still omit Anthropic's chat-role framing tokens. Furthermore, Anthropic does not publish an offline open-weights tokenizer file for Claude 4.5 / Haiku 5.5—making `messages.count_tokens` the **only** authoritative source of exact token counts.

---

## 3. Context Windows and Token Budgeting in RAG (`GEN-05`)

### 3.1 Partitioning the Total Token Window
Every LLM request shares a finite capacity across **input** and **output** tokens:

$$T_{\text{total}} = \underbrace{T_{\text{system}} + T_{\text{context}} + T_{\text{question}} + T_{\text{framing}}}_{T_{\text{input}}\text{ (counted by GEN-04)}} + \underbrace{T_{\text{thinking}} + T_{\text{json\_reply}}}_{T_{\text{output}} \le \text{llm.max\_tokens (4,000)}}$$

In `Finforge-vanilla` (`config.yaml`):
- **`T_system` (`grounded_v1.txt`):** ~180–220 tokens of strict grounding and JSON-schema rules.
- **`T_context` (`context.max_tokens = 3000`):** Up to 5 retrieved chunks (`retrieve.k = 5`), each up to ~512 embedding tokens plus its `[C<n>] Company · FY · basis · Section · p. X` metadata header.
- **`T_question` + `T_framing`:** ~25–60 tokens for the user's question and role delimiters.
- **`T_output` (`llm.max_tokens = 4000`):** Reserved for `claude-haiku-5-5`'s internal thinking blocks (`effort: low`) plus the final cited JSON answer.

### 3.2 Real-World Failure Modes When Token Budgeting Goes Wrong
Why do we enforce an explicit `3,000`-token passage budget in `GEN-05` even though modern models accept 100k+ tokens?

1. **API Rejection (Hard Overflow):** If input tokens + `max_tokens` exceed the model's context window, the API fails immediately with HTTP `400 invalid_request_error`.
2. **Corrupted Financial Tables (Silent Mid-Passage Slicing):** If a context builder slices text naively at character 12,000, it can cut off the bottom half of a Profit & Loss statement—leaving `"Revenue from operations"` visible while amputating `"Profit for the year"`, or leaving header `"Consolidated"` while amputating a footnote explaining restatements. That is why `GEN-05` drops whole over-budget chunks (`(chunk_id, "budget")`) instead of slicing them silently.
3. **Context Dilution ("Lost in the Middle", Liu et al., 2024):** Stuffing 15–20 noisy chunks into a prompt degrades accuracy—especially on Indian annual reports where standalone and consolidated tables look 90% identical (`DECISIONS.md` D8). Keeping `<context>` tight (`k=5`, `<= 3,000` tokens) maximizes signal-to-noise ratio.
4. **Latency and Cost Inflation:** Input tokens drive prefill time-to-first-token (TTFT) and per-question API spend across ~1,200 calls per evaluation cycle (`DECISIONS.md` D3).

---

## 4. Exact Pre-Flight Counting vs. Heuristic Estimation

GEN-04 intentionally pairs **two** functions with opposite cost/precision profiles:

### 4.1 Exact Pre-Flight Counting (`count_llm_tokens`)
Anthropic's `POST /v1/messages/count_tokens` endpoint runs the **exact server-side tokenizer and chat-template formatter** for `cfg.model` (including the top-level `system` prompt and every `user`/`assistant` turn) and returns `{"input_tokens": N}`:
- **Zero dollar cost:** Token counting only executes CPU tokenization—no GPU forward pass or autoregressive decoding occurs, so Anthropic bills `$0.00` for `count_tokens`.
- **Exact parity with `complete()`:** Because `count_tokens` runs the identical server-side preprocessing pipeline as `messages.create`, `count_llm_tokens(messages, cfg)` matches `response.usage.input_tokens` from `llm.complete(messages)`.

### 4.2 Fast Offline Heuristic (`estimate_llm_tokens`)
Why keep `estimate_llm_tokens(text)` (`0 if not text else max(1, len(text) // 4)`) if `count_tokens` is free?

1. **Offline CI and Unit Tests:** GitHub Actions (`ci.yml`) has no `ANTHROPIC_API_KEY` and must never depend on external network availability.
2. **Zero-Latency Inner Loops:** Calling an HTTPS endpoint (150–400 ms RTT) inside tight unit-test loops or `FakeLLM` smoke runs would turn a `0.4s` test suite into minutes and risk HTTP `429` rate limits.
3. **Mathematical Basis & Boundary Fix:**
   - In standard English prose, average word length is ~4.7 characters plus 1 space (~5.7 chars/word), and subword tokenizers average ~1.3–1.4 tokens/word:
     $$\frac{5.7\text{ chars/word}}{1.38\text{ tokens/word}} \approx 4.1\text{ chars/token} \implies \hat{T}(s) \approx \left\lfloor \frac{|s|}{4} \right\rfloor$$
   - **The short-string floor (`max(1, ...)`):** Pure integer floor division `len(s) // 4` maps every 1-, 2-, and 3-character string (`"Hi"`, `"₹"`, `"850"`) to `0` tokens—violating the invariant that $\text{tokens}(s) = 0 \iff s = \varepsilon$ (empty string). Returning `0` for `""` and `max(1, len(text) // 4)` for non-empty strings restores positivity while staying 100% identical to `len(text) // 4` for all $|s| \ge 4$.

### 4.3 Why Domain Calibration Is Mandatory
A heuristic without measured error bounds is a guess, not engineering. Running `scripts/calibrate_token_estimate.py` across 10 representative prompts reveals **two distinct error regimes**:
1. **Short-prompt regime (`P01`, 64 chars -> ~43% error):** Fixed chat-role framing overhead (~11 tokens) is invisible to `estimate_llm_tokens(text)` and dominates small denominators.
2. **Financial-table regime (`P05`–`P10`, 1,200–1,930 chars -> ~22–27% underestimation):** `₹`, `—`, `(1,234)`, and `1,45,000` compress at ~2.5–3.1 chars/token rather than 4.0 chars/token, so `len(text) // 4` consistently **underestimates** dense financial tables. Knowing the sign and magnitude of this bias tells `GEN-05` engineers that if `estimate_llm_tokens` is used as a fallback budgeter on tables, a 3,000-estimated-token context may actually be ~3,700–3,900 real LLM tokens!

---

## 5. Content-Addressed Caching (`SHA-256`)

### 5.1 Determinism and Canonical Serialization
Token counting is a **pure mathematical function** of `(model, messages)`: given the exact same model identifier and message list, the input token count is deterministic. Caching its output on disk (`data/cache/tokens/<sha256>.json`) turns an $O(\text{network RTT})$ operation into an $O(1)$ local filesystem lookup (`< 1 ms`).

To prevent **cache collisions** and **cache poisoning**, every variable that affects the output—and *only* those variables—must enter the hash canonically:

```python
payload = json.dumps(
    {"model": model, "messages": normalized_messages},
    sort_keys=True,
).encode("utf-8")
cache_key = hashlib.sha256(payload).hexdigest()
```

Why each piece matters:
- **Including `model`:** `claude-haiku-5-5` and a future model generation could have different vocabularies or chat-framing tokens. Omitting `model` would serve stale counts across model upgrades.
- **Including every message's `role` and `content` in order:** `"role": "user"` vs `"role": "assistant"` or swapping turn order changes Anthropic's chat-framing tokens. Hashing only concatenated raw text would collide distinct multi-turn structures.
- **`sort_keys=True`:** Python dicts preserve insertion order; sorting JSON keys guarantees `{"content": "x", "role": "user"}` and `{"role": "user", "content": "x"}` serialize to the exact same byte sequence.
- **Excluding `effort` and `max_tokens`:** Unlike `GEN-01`'s completion cache (`data/cache/llm/`), where changing `effort: low -> high` changes the generated reply, input token count depends strictly on the prompt. Excluding output-only knobs maximizes cache reuse across experiments that vary `effort` or `max_tokens`!

### 5.2 Atomic File Replacement (Crash Safety)
Writing directly to `cache_path.write_text(...)` is unsafe if a process is interrupted (`Ctrl+C`, OOM, or parallel pytest workers): a reader could observe a 0-byte or half-written JSON file. `tokens.py` uses the POSIX **write-to-temp-then-rename** pattern:
1. `tempfile.mkstemp(dir=cache_path.parent, ...)` creates a unique sibling file on the **same filesystem**.
2. Full JSON bytes are written and flushed via `os.fdopen`.
3. `tmp_path.replace(cache_path)` invokes POSIX `rename(2)`, which atomically swaps the directory entry so readers see either no file or the complete JSON file—never a torn write.
4. Defensive read validation (`_read_cached_tokens`) still guards against manual disk corruption by logging a warning and self-healing on the next call.

---

## 6. Dependency Injection and Testing Networked AI Systems

Testing code that wraps third-party AI APIs poses three classic traps:
1. **Secret coupling:** CI runners lack `ANTHROPIC_API_KEY` (for good security reasons).
2. **Flakiness and latency:** Network blips, DNS hiccups, or HTTP 429 rate limits break unrelated PRs.
3. **Hidden cost:** Running `pytest` hundreds of times per day across a club would rack up unnecessary API traffic.

Instead of monkeypatching deep internal `httpx` sockets, `count_llm_tokens(messages, cfg, client=None)` uses **constructor/parameter dependency injection** aligned with Python's structural duck typing:

```python
class FakeTokenClient:
    def __init__(self, return_tokens: int = 42) -> None:
        self.calls = 0
        self.recorded_kwargs: list[dict[str, Any]] = []
        self.messages = self

    def count_tokens(self, **kwargs: Any) -> Any:
        self.calls += 1
        self.recorded_kwargs.append(kwargs)
        return SimpleNamespace(input_tokens=self.return_tokens)
```

Because `count_llm_tokens` interacts with `client` exclusively through the narrow contract `client.messages.count_tokens(**kwargs).input_tokens`:
- Unit tests inspect `fake.recorded_kwargs` to prove `system` splitting and omitted empty `system` arguments with **exact structural equality**.
- Unit tests inspect `fake.calls` (`== 1` after two identical calls) to prove disk caching actually short-circuits network calls.
- Combining `monkeypatch.chdir(tmp_path)` with `monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)` proves mathematically that tests neither touch real `data/cache/` nor depend on environment secrets.
