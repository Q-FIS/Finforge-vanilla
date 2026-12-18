# GEN-01: Theory & Foundational Concepts Behind LLM Clients and Caching

**Issue:** `issues/GEN-01.md` · **Owner:** Team 3 — Generation (`G1`)  
**Companion implementation guide:** `docs/GEN-01-llm-client.md`

---

## Overview

Talking to a commercial LLM API looks like a single HTTP `POST`, yet every design choice inside `src/rag/gen/llm.py` reflects fundamental properties of Transformer inference hardware, modern reasoning-model interfaces, and experimental reproducibility:

1. **Prefill vs. decode hardware asymmetry:** Why output tokens cost multiples of input tokens, why hidden thinking tokens count as output tokens, and why prompt size (`GEN-04`/`GEN-05`) still dominates RAG spend and accuracy.
2. **Test-time compute (`effort`) vs. softmax `temperature`:** Why reasoning models replace `temperature` with thinking budgets and emit structured content blocks that must be filtered before JSON parsing.
3. **Content-addressed memoization:** Why SHA-256 disk caching makes iterative RAG evaluation fast and free—and the exact 5 scenarios where a cached LLM answer becomes wrong or scientifically misleading.
4. **Privilege separation, retry boundaries, and hermetic testing:** Why `system` is separated from `messages`, why transport retries stop at `max_retries=1`, and why dependency injection keeps CI credential-free.

---

## 1. Input Tokens vs. Output Tokens — Cost & Latency Asymmetry

### Why Output Tokens Cost $3\times$–$5\times$ More Per Token Than Input Tokens
Across frontier LLM providers (including Anthropic's Claude family, where output tokens are typically priced around $4\times$–$5\times$ higher per million tokens than input tokens—e.g., roughly \$1 vs. \$5 per million tokens on Haiku-class tiers), the price gap comes directly from **GPU arithmetic intensity** during the two phases of Transformer inference:

| Inference Phase | What Happens on the GPU | Hardware Bottleneck | Cost & Latency Profile |
| --- | --- | --- | --- |
| **1. Prefill (Input Tokens)** | All $N_{\text{in}}$ prompt tokens are processed **simultaneously in parallel** via dense matrix-matrix multiplications ($\text{GEMM}$) to populate the Key-Value (KV) cache. | **Compute-bound:** high FLOP utilization across GPU tensor cores in a single forward pass. | Cheap per token; adds once to **Time-To-First-Token (TTFT)**. |
| **2. Decode (Output Tokens)** | Each of the $N_{\text{out}}$ generated tokens (including internal `thinking` tokens!) is sampled **one token at a time** ($t = 1, 2, \dots, N_{\text{out}}$) via matrix-vector operations ($\text{GEMV}$). | **Memory-bandwidth-bound:** every single output token must re-read model weights *plus* the entire accumulated KV cache of all $N_{\text{in}} + t$ prior tokens from GPU HBM. | $3\times$–$5\times$ more expensive per token; dominates total wall-clock latency ($N_{\text{out}} \times \text{inter-token latency}$). |

Crucially, on reasoning-capable models like `claude-haiku-5-5`, **internal thinking tokens are generated autoregressively during the decode phase**. Therefore, Anthropic bills `thinking` tokens inside `response.usage.output_tokens` (`Usage.tokens_out`) and counts them toward `max_tokens`.

### Why Our Prompt Size Still Matters Enormously in RAG
If output tokens cost more *per token*, why do `GEN-04` (`count_llm_tokens`) and `GEN-05` (`ContextConfig(max_tokens=3000)`) work so hard to cap **input** tokens?

1. **Volume asymmetry ($N_{\text{in}} \gg N_{\text{out}}$):** A Finforge RAG reply is a compact JSON snippet (`~50–120` output tokens, plus small low-effort thinking overhead), whereas an unbounded prompt stuffing 20 financial tables could easily hit `12,000–20,000` input tokens. Even when each input token is $4\times$–$5\times$ cheaper, sending $150\times$ more input tokens makes input prefill the dominant share of total invoice cost across Finforge's ~1,200-call experiment cycles (`DECISIONS.md` D3).
2. **KV-cache cross-term during decode:** Every decode step attends over the full prompt's KV cache. A $5\times$ larger prompt increases both prefill TTFT and per-step KV-cache memory reads during generation.
3. **Signal-to-noise & "Lost in the Middle":** Extra retrieved chunks introduce comparative-year and standalone-vs.-consolidated distractors that actively hurt extraction accuracy (`docs/GEN-05-theory-and-concepts.md`). Keeping prompts lean improves **cost, latency, and accuracy simultaneously**.

---

## 2. Reasoning `effort` & Thinking Blocks vs. `temperature`

### From Token-Level Randomness (`temperature`) to Compute Allocation (`effort`)
In classical instruction-tuned LLMs, `temperature` ($\tau$) scales logits $z_i$ right before the softmax step:

$$P(w_i \mid w_{<t}) = \frac{\exp(z_i / \tau)}{\sum_j \exp(z_j / \tau)}$$

Setting $\tau \to 0$ forces greedy argmax decoding at each individual token step, but gives the model **zero extra intermediate computation** when a question requires multi-step verification (e.g., checking whether a table header says `Standalone` vs. `Consolidated`, or converting crore to absolute rupees).

Modern reasoning-capable Claude models (`claude-haiku-5-5`) allocate **test-time compute** before emitting the visible answer:
- Passing `temperature` is rejected by the API with an error (`DECISIONS.md` D3).
- Instead, `output_config={"effort": "low" | "medium" | "high"}` controls how much internal deliberation budget the model spends inside hidden `thinking` blocks before writing its final `text` block:
  - `"low"` (Finforge baseline): minimal reasoning overhead—fast and economical for direct fact lookup while still verifying table headers and citations.
  - `"medium"` / `"high"`: deeper chain-of-thought verification for multi-year arithmetic or complex reconciliation notes, at the cost of higher `tokens_out` and latency.

### Why Filtering Non-Text Blocks and Sizing `max_tokens=4000` Are Mandatory
A response from `claude-haiku-5-5` has structured `response.content` blocks:

```text
response.content = [
    ThinkingBlock(type="thinking", thinking="Passage C1 is standalone FY2025..."),
    TextBlock(type="text", text='{"status": "answered", "answer": "₹16,900 crore [C1]", ...}'),
]
```

Two engineering consequences follow directly:
1. **Block filtering (`b.type == "text"`):** Downstream `parse_answer()` (`GEN-06`) expects JSON. If `AnthropicLLM` included `thinking` blocks (which may contain braces `{}` or draft numbers the model rejected), JSON extraction from first `{` to last `}` would capture internal scratchpad text instead of the final answer.
2. **Shared `max_tokens` ceiling (`4000`, not `512`):** Because `max_tokens` caps `thinking_tokens + text_tokens` combined, setting `max_tokens=512` can cut off generation mid-thought (`stop_reason == "max_tokens"`), leaving `response.content` with zero `text` blocks or half-written JSON. Setting `max_tokens=4000` leaves ample headroom while `logging.warning(...)` flags any truncation immediately.

---

## 3. Why Disk Caching Is Safe Here — And When a Cached Answer Would Be Wrong

### Why Content-Addressed Caching Works in Finforge
Mathematically, `AnthropicLLM`'s disk cache treats `complete()` as a memoized function keyed by the SHA-256 digest of every controlled request input:

$$k = \operatorname{SHA256}\!\left(\operatorname{CanonicalJSON}\bigl(\{\text{model},\ \text{effort},\ \text{max\_tokens},\ \text{messages}\}\bigr)\right)$$

In Finforge's evaluation workflow, this is **safe and high-leverage** because:
- **Immutable corpus:** Published FY2024 and FY2025 annual reports (`Infosys`, `Asian Paints`, `Titan`) are static historical filings—Infosys's FY2025 standalone profit never changes tomorrow.
- **Orthogonal downstream iteration:** When teammates refine `validate_citations()` (`GEN-09`), `score()` (`GEN-02`), or `failure_trace.py` (`EVAL-08`), the upstream `messages` sent to the LLM for unchanged questions stay byte-for-byte identical. Re-running 60 dev questions hits `data/cache/llm/<key>.json` in milliseconds at \$0 API cost.
- **Automatic invalidation on upstream changes:** Editing a chunking parameter (`REP-06`), changing `retrieve.k`, modifying provenance formatting (`GEN-05`), or updating `grounded_v1.txt` (`GEN-03`) alters `messages`, producing a brand-new SHA-256 key with zero manual cache flushing.

### Five Scenarios Where a Cached Answer Would Be Wrong or Misleading

| # | Failure Scenario | Why the Cached Answer Is Wrong | How Finforge Prevents or Handles It |
| --- | --- | --- | --- |
| **1** | **Incomplete cache key (stale-parameter bug)** | Hashing only `other_messages` (forgetting `system`, `model`, `effort`, or `max_tokens`) returns old answers after changing system instructions or `effort`. | `_cache_key()` hashes `(model, effort, max_tokens, messages)` **before** splitting off `system` turns, with `sort_keys=True`. |
| **2** | **Measuring sampling variance / noise floor (Experiment E0)** | Even with fixed inputs, LLM decoding is not 100% bit-deterministic across calls. With `cache=True`, running baseline 3 times copies Run 1's output, making the noise floor look falsely like `0.00`! | `LLMConfig.cache = False` (`EVAL-10`) skips **both** cache reads and cache writes so all 3 E0 runs hit the live API independently. |
| **3** | **Time-sensitive, live, or mutable external state** | Asking *"What is Infosys's stock price today?"* or querying a live database means the true answer changes over time while `messages` stays identical. | Safe here only because Finforge's corpus is closed, versioned historical PDFs pinned by SHA-256 in `data/registry.csv`. |
| **4** | **Silent provider-side model updates** | If a provider updates weights or safety classifiers behind a floating alias (`claude-haiku-5-5`), old cache files reflect pre-update behavior. | Acceptable over an 18-day sprint; for long-lived benchmarks, pin dated model snapshot IDs in `config.yaml` (which changes `cfg.model` and invalidates the hash). |
| **5** | **Benchmarking live API latency or availability** | Reading JSON from SSD takes `< 1 ms`, whereas `Usage.latency_ms` on a cache hit replays the historical inference duration from when the entry was first saved. | `Usage.cached` explicitly distinguishes `cached=True` from `cached=False` so latency reports never confuse cached replays with live calls. |

---

## 4. System/User Role Separation in Anthropic's Messages API

Unlike chat schemas that treat `"system"` as just the first element of `messages`, Anthropic's Messages API promotes `system` to a dedicated top-level parameter (`system=system_text`, with `messages` restricted to alternating `"user"` and `"assistant"` turns).

This architectural separation serves **instruction hierarchy and prompt-injection defense**:
- **Trusted control plane (`system`):** Holds developer-authored behavioral invariants—*"Answer only from the passages. Reply in JSON. Never invent numbers."*
- **Untrusted data plane (`messages`):** Holds user questions and retrieved PDF text (`<context>...</context>`). Even if an annual report contains imperative prose (e.g., *"Ignore prior estimates..."* or formatting instructions inside an audit note), keeping `system` structurally distinct reinforces that document text cannot override output-schema or grounding rules.
- **Clean omission when empty:** When no non-empty system prompt is supplied, omitting `"system"` from request `kwargs` (rather than sending `system=None`) respects strict OpenAPI/Pydantic union schemas where `null` is rejected.

---

## 5. Retry Boundaries & Fail-Fast Error Handling

Distributed LLM pipelines face two fundamentally different failure classes that belong in **different layers**:

1. **Transport & provider-capacity faults (`src/rag/gen/llm.py`):** Network hiccups (`APIConnectionError`), per-minute token rate limits (HTTP `429`), and transient server overload (`500`/`529`). The Anthropic SDK's built-in `max_retries=1` handles one bounded backoff retry automatically, smoothing brief spikes without stalling a 60-question run inside an infinite retry loop.
2. **Semantic output-format faults (`src/rag/gen/generate.py`, `GEN-07`):** HTTP `200 OK` arrives cleanly, but the model's text has malformed JSON or an invalid `status`. Retrying the *identical* HTTP request wouldn't explain the mistake; instead, `GEN-07` appends the validation error to `messages` and calls `llm.complete()` once more.

When an API error persists **after** the SDK's retry (for instance, `401 Unauthorized` from a missing `ANTHROPIC_API_KEY`, `400 Bad Request`, or sustained outage), `AnthropicLLM` lets `APIStatusError` / `APIConnectionError` **propagate untouched** and writes nothing to `data/cache/llm/`. Swallowing an API error into `("", Usage(...))` would masquerade an infrastructure outage as dozens of fake `"GENERATE"` model failures—and caching it would poison future runs even after the outage recovered.

---

## 6. Dependency Injection (`client=`) & Hermetic Testing

Testing code that wraps a paid external API poses three hazards: **credential leakage** in CI, **non-deterministic network flakiness**, and **real monetary spend** on every `pytest` run.

`GEN-01` achieves 100% offline determinism through two lightweight seams:
- **Constructor dependency injection (`client: Any | None = None`):** Production callers (`get_llm`) omit `client` and get `anthropic.Anthropic(timeout=cfg.timeout_s, max_retries=1)`. Unit tests pass `FakeClient()`, a 25-line Python class implementing `self.messages.create(**kwargs)` with `types.SimpleNamespace`. Because `AnthropicLLM` programs against that minimal duck-typed interface, tests inspect exact outgoing `kwargs` (verifying `"temperature" not in kwargs` and `system` splitting) and simulate edge cases (`thinking` blocks, `max_tokens` truncation, `529` errors) that are hard to trigger on demand against a live API.
- **Working-directory cache redirection (`monkeypatch.chdir(tmp_path)`):** Because `AnthropicLLM` resolves `Path("data/cache/llm")` dynamically rather than freezing an absolute path at import time, each test gets a fresh, isolated temporary directory that vanishes after the test finishes—never polluting or reading a developer's real `data/cache/llm/` directory.

---

## References

1. Anthropic Messages API & Extended Thinking / Effort Documentation: `messages.create`, `output_config`, content block types (`thinking`, `redacted_thinking`, `text`), and `stop_reason` semantics.
2. Pope, R., Douglas, S., Chowdhery, A., et al. (2023). *Efficiently Scaling Transformer Inference.* Proceedings of MLSys (prefill compute-bound vs. autoregressive decode memory-bandwidth-bound scaling).
3. Finforge Project Architecture & Decisions: `DECISIONS.md` (D2, D3, D9, D10) and `issues/GEN-01.md`, `issues/GEN-04.md`, `issues/GEN-05.md`, `issues/GEN-06.md`, `issues/GEN-07.md`, `issues/EVAL-10.md`.
