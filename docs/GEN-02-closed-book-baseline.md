# GEN-02: Closed-Book Baseline — Implementation & Execution Guide

Companion guide for [`issues/GEN-02.md`](../issues/GEN-02.md) and [`notebooks/gen/closed_book.ipynb`](../notebooks/gen/closed_book.ipynb).

---

## 1. Purpose in Finforge's Pipeline

Before giving the LLM any retrieved chunks (`GEN-05` / `GEN-07`), we measure what `claude-haiku-5-5` does **closed-book** (zero documents). This establishes Finforge's pre-RAG baseline across three failure modes:
- **Confident fabrication:** Inventing plausible `₹ crore`, `%`, or headcount numbers from parametric memory.
- **Abstention behavior:** Whether the model voluntarily says *"I do not know"* on post-cutoff (`FY2025`) or granular `FY2024` figures.
- **Run-to-run instability:** Whether repeating the identical prompt changes the stated number (foreshadowing `EVAL-10` E0 noise-floor measurement and `GEN-11` E7 `retrieve.method: none`).

---

## 2. Experimental Protocol

| Setting | Value | Rationale |
| --- | --- | --- |
| Model | `claude-haiku-5-5` | Single project LLM (`DECISIONS.md` D3) |
| Corpus scope | **Infosys**, **Asian Paints**, **Titan Company** (`FY2024` & `FY2025`) | Covers all 6 corpus annual reports (`EVAL-01`) |
| Questions | `10` quantitative questions (`Q01`–`Q10`) | Explicit legal entity, fiscal year ended March 31, `standalone` vs. `consolidated` basis, and unit (`₹ crore`, `%`, `employees`) |
| Trials | `5` tries × `2` efforts (`"low"`, `"medium"`) = **`100` calls** | Measures both stochastic variance and reasoning-effort effect |
| `max_tokens` | `1000` | Covers both internal `"thinking"` blocks and the short text reply |
| `temperature` | **Omitted** | `claude-haiku-5-5` rejects `temperature` with an API error (`DECISIONS.md` D3) |
| Reply extraction | `"".join(b.text for b in response.content if b.type == "text").strip()` | Strips internal `"thinking"` blocks cleanly |
| Checkpoint | `.cache/gen02_closed_book_results.json` (`FORCE_RERUN = False`) | Atomic write via `.json.tmp` + `os.replace`, keyed by `Q_id\|effort\|try_idx` |

### Why Per-Trial Checkpointing Differs from `GEN-01`
`GEN-01`'s pipeline cache hashes `(model, effort, max_tokens, messages)` so identical prompts only call the API once. Here we **want** 5 independent samples of the exact same prompt, so the checkpoint keys on `f"{question_id}|{effort}|{try_idx}"` (`try_idx` in `1..5`). Each of the 5 tries is always a distinct live API call, while an interrupted run resumes from the exact unfinished trial without re-billing completed calls.

---

## 3. Ground-Truth Lookup Checklist (Before Final Grading)

Because `data/pdfs/*.pdf` are excluded from Git and no report files exist in this checkout yet, `QUESTIONS` in Step 1 marks `correct_answer` and `source_ref` with `"TODO: verify ..."` and `expected_number = None` rather than guessing figures from memory. Per [`issues/GEN-02.md`](../issues/GEN-02.md) Step 1 (*"Look up the right answers in the reports yourself"*), **you do not need to wait on `EVAL-01` to merge** — the FY2024 and FY2025 annual reports of Infosys, Asian Paints, and Titan Company are public investor-relations filings:

1. Download/open the public FY2024 and FY2025 annual report PDFs directly from each company's investor-relations website (or club drive into `data/pdfs/`): `infosys_ar_fy2024.pdf`, `infosys_ar_fy2025.pdf`, `asianpaints_ar_fy2024.pdf`, `asianpaints_ar_fy2025.pdf`, `titan_ar_fy2024.pdf`, `titan_ar_fy2025.pdf`.
2. Fill in `correct_answer`, `expected_number` (float in the question's stated unit), and physical 1-based PDF viewer page in `source_ref` for `Q01`–`Q10`.
3. Run the notebook top-to-bottom (or re-run Step 3–Step 5 at **0 extra API calls** if `.cache/gen02_closed_book_results.json` is already populated) and replace the `[FILL AFTER LIVE RUN]` placeholders in the final `Summary (3–5 Sentences)` cell.

---

## 4. Running Top-to-Bottom & Pre-Commit Checks

Export the club API key in your shell (never write it to code, `config.yaml`, or notebook cells):

```bash
export ANTHROPIC_API_KEY="<your-club-api-key>"

# Execute top-to-bottom in place without modifying pyproject.toml or uv.lock
uv run --with anthropic --with jupyter jupyter nbconvert \
  --to notebook --execute notebooks/gen/closed_book.ipynb --inplace
```

Before committing the executed notebook:

```bash
# 1. Confirm zero leaked API keys in code, notebooks, tests, or config (must print nothing)
grep -rn "sk-ant" notebooks/ src/ tests/ config.yaml

# 2. Verify notebook + repo formatting, lint rules, unit tests, and pipeline smoke run
uv run ruff format --check && uv run ruff check
uv run pytest
uv run python -m rag.run --config tests/ci.yaml --name smoke --overwrite
```
