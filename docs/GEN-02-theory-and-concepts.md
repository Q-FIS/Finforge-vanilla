# GEN-02: Theory & Concepts — Closed-Book Hallucinations, Effort & RAG

Conceptual companion for [`issues/GEN-02.md`](../issues/GEN-02.md) and [`notebooks/gen/closed_book.ipynb`](../notebooks/gen/closed_book.ipynb) explaining **why** language models fail closed-book financial QA and how each part of our notebook tests a distinct failure mechanism.

---

## 1. Parametric Memory vs. Retrieval-Augmented Generation (RAG)

When we ask an LLM a question with **no context passages**, it relies solely on **parametric memory** — statistical token associations compressed into billions of weights during pretraining. For Indian corporate annual reports, parametric memory fails for four structural reasons:

1. **Knowledge cutoffs (`FY2025`):** Indian `FY2025` runs from April 1, 2024 to March 31, 2025, with full annual reports published around May–July 2025. Any figure published after or near the model's pretraining cutoff cannot exist verbatim in model weights.
2. **Lossy compression of exact digits:** Pretraining optimizes next-token cross-entropy across trillions of tokens, not lossless database storage. Models learn the *order of magnitude* of Infosys's or Titan's revenue far better than the exact units/tens of `₹ crore`, producing fluent, realistic-looking but wrong numbers.
3. **Statement-basis confusion (`standalone` vs. `consolidated`):** Every Indian listed parent publishes both **Standalone** (parent legal entity alone) and **Consolidated** (parent + subsidiaries/associates) financial statements in the same report (`DECISIONS.md` D4, D8). Parametric recall routinely blends the two.
4. **Currency & unit conversion traps:** Global financial articles quote Infosys in `USD million`/`billion`, press summaries use `₹ lakh crore`, and statutory tables report `₹ crore` (or `₹ lakh`) with Indian comma grouping (`1,45,000`). Without the source table in `<context>`, the model frequently converts from an approximate USD headline and lands outside acceptable rounding tolerance.

**Why this motivates RAG:** RAG replaces lossy weight recall with **non-parametric grounding** — retrieving exact report chunks (`RET`), placing them inside `<context>` (`GEN-05`), instructing the model to answer *only* from `<context>` or return `insufficient_evidence` (`GEN-03`), and verifying every number and quote deterministically (`GEN-08`, `GEN-09`).

---

## 2. Reasoning `effort` (`"low"` vs. `"medium"`) vs. `temperature`

- **Why `temperature` is absent:** In standard autoregressive decoding, `temperature` scales logits before softmax (`T -> 0` approaches greedy argmax). Anthropic's reasoning-capable `claude-haiku-5-5` rejects `temperature` altogether (`DECISIONS.md` D3) and instead exposes `output_config={"effort": "low" | "medium" | "high"}`, which controls how much internal chain-of-thought ("thinking") budget the model spends before emitting visible `"text"` blocks.
- **More thinking cannot invent missing facts:** Increasing `effort` from `"low"` to `"medium"` helps multi-step arithmetic or disambiguating passages *already present in the prompt*, because those tasks depend on computation over given inputs. In a **closed-book** setting, no amount of internal reasoning can recover a number absent from the weights.
- **Authoritative hallucination & token cost:** Worse, higher reasoning effort can rationalize an invented figure (e.g., recalling an approximate prior-year revenue, applying a plausible ~6–8% growth rate in its thinking block, and presenting the resulting number confidently), while billing every hidden thinking token toward `response.usage.output_tokens` (`Step 4` token check).

---

## 3. Stochastic Drift Across 5 Trials & Caching Implications

Sampling a closed-book question **only once** hides critical diagnostic signals:
- If the model outputs `₹1,53,670 crore` once, a reader cannot tell whether that figure is deterministically memorized or a high-variance guess drawn from a flat probability distribution over digits.
- Running **5 independent trials** reveals **stochastic drift**:
  - *Digit drift:* Five confident sentences stating five slightly different `₹ crore` numbers prove the model is guessing.
  - *Boundary flipping:* Alternating between `"I do not know"` on Try 1 and a specific number on Try 2 shows the query sits right on the model's abstention decision boundary.

This also explains a crucial engineering distinction in Finforge:
- **Production/dev runs (`GEN-01`):** Content-addressed caching (`sha256(model, effort, max_tokens, messages)`) saves money and makes prompt/retrieval experiments deterministic.
- **Variance experiments (`GEN-02` & `EVAL-10` E0):** Deduplicating identical prompts would make 5 tries copy Try 1 five times, artificially hiding 100% of run-to-run variance. Checkpointing must therefore include `try_idx` (`Q01|low|1` .. `Q01|low|5`) or disable deduplication (`llm.cache: false`).
