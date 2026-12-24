"""REP-09: rules every chunker must pass, plus 10 financial cases.

Part 1 runs the same six rules against all three chunkers ("fixed",
"sentence", "section"), through the public `chunk_document` entry point:

1. chunk ids are unique;
2. chunk ids are the same on a second run;
3. no chunk has more tokens than the limit;
4. no chunk is empty;
5. chunk.text is cut out of the document text (never rewritten);
6. page_start <= page_end, and both are pages that have text.

Part 2 has 10 small, made-up financial snippets (company, figures and
explanations are all invented). In each one a figure must stay in the same
chunk as its year, and the sentence that explains it must stay with it:
the split that makes a RAG system answer a financial question wrongly.

Limits here are in words, so the token counter is pinned to words (as in
tests/rep/test_chunking_section.py): the results do not change, and nothing
is downloaded, when REP-04 brings in the real tokenizer.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass

import pytest

from rag.config import ChunkConfig, EmbedConfig
from rag.rep import chunking, tokens
from rag.rep.chunking import chunk_document
from rag.schema import Block, Chunk, Document, Page

STRATEGIES = ["fixed", "sentence", "section"]


@pytest.fixture(autouse=True)
def tokens_are_words(monkeypatch):
    """One token = one word, for every chunker and for the checks below.

    Patched in both modules: chunking.py imports the helpers by name, and
    `raising=False` lets this run before a chunker imports all three.
    """
    helpers = {
        "count_tokens": lambda text, model: len(text.split()),
        "token_offsets": lambda text, model: [m.span() for m in re.finditer(r"\S+", text)],
        "chunk_limit": lambda model, prefix="": 510 - len(prefix.split()),
    }
    for module in (tokens, chunking):
        for name, helper in helpers.items():
            monkeypatch.setattr(module, name, helper, raising=False)


# --- helpers ---------------------------------------------------------------


def block(text: str, block_type: str = "paragraph") -> Block:
    return Block(text=text, block_type=block_type, bbox=(0, 0, 0, 0), font_size=10.0)


def heading(text: str) -> Block:
    return block(text, "heading")


def table(*rows: str) -> Block:
    return block("\n".join(rows), "table")


def run(doc: Document, strategy: str, max_tokens: int, overlap_tokens: int) -> list[Chunk]:
    cfg = ChunkConfig(strategy=strategy, max_tokens=max_tokens, overlap_tokens=overlap_tokens)
    return chunk_document(doc, cfg, EmbedConfig())


def text_pages(doc: Document) -> list[Page]:
    """The pages a chunker may take text from."""
    return [p for p in doc.pages if p.status == "ok" and p.text.strip()]


def squash(text: str) -> str:
    """Whitespace runs to one space: the only change allowed where a chunk crosses pages."""
    return " ".join(text.split())


def show(chunks: list[Chunk]) -> str:
    """The chunks, readable in a failure message."""
    return "\n".join(f"  [{c.chunk_id} p{c.page_start}-{c.page_end}] {c.text!r}" for c in chunks)


# --- Part 1: the rules every chunker must pass -------------------------------

# An invented annual report with the shapes real ones have: headings, a
# table, long paragraphs, a paragraph that runs on to the next page, and
# pages with no text (a scanned page and a blank one).
REPORT = Document(
    doc_id="kestrel_ar_fy2025",
    source_path="kestrel_ar_fy2025.pdf",
    pages=[
        Page(
            1,
            "ok",
            [
                heading("Letter from the Chairman"),
                block(
                    "Dear Shareholders, FY2025 was a year of steady progress for Kestrel "
                    "Components Ltd. We commissioned our second plant at Hosur, entered two "
                    "new export markets and kept our safety record clean for the third year "
                    "in a row. I thank our employees, customers and partners."
                ),
                block(
                    "Your Board has recommended a final dividend of ₹6.50 per share, "
                    "subject to approval at the Annual General Meeting."
                ),
            ],
        ),
        Page(2, "no_text_layer", reason="scanned image"),
        Page(
            3,
            "ok",
            [
                heading("Financial Highlights"),
                block("The table below sets out the key consolidated figures for the year."),
                table(
                    "₹ crore | FY2025 | FY2024",
                    "Revenue from operations | 9,630 | 8,412",
                    "EBITDA | 2,356 | 2,018",
                    "Net profit | 1,214 | 987",
                ),
                block(
                    "Revenue grew 14.5% on higher volumes in the industrial pumps segment. "
                    "Net profit rose 23.0%, helped by lower finance costs."
                ),
            ],
        ),
        Page(4, "empty", reason="blank page"),
        Page(
            5,
            "ok",
            [
                heading("Management Discussion and Analysis"),
                block(
                    "Demand for industrial pumps was strong across mining, water utilities "
                    "and chemicals. Domestic sales grew faster than exports, as state water "
                    "projects moved from tender to execution. Copper and steel prices eased "
                    "in the second half, which helped gross margins. Freight costs stayed "
                    "high because of longer shipping routes to Europe. The company kept "
                    "working capital tight: inventory days fell from 64 to 57 and debtor "
                    "days from 71 to 58. Capital expenditure of ₹1,140 crore was funded "
                    "from internal accruals and did not need new borrowings, which"
                ),
            ],
        ),
        Page(
            6,
            "ok",
            [
                block(
                    "kept the net debt to equity ratio at 0.21. Looking ahead, the order "
                    "book of ₹12,780 crore gives good visibility for FY2026."
                ),
                heading("Risk Management"),
                block(
                    "The Risk Committee reviews foreign exchange, commodity and credit "
                    "risks every quarter. No new material risks were identified this year."
                ),
            ],
        ),
    ],
)

# The same report with a table too long to fit in one small chunk.
LONG_TABLE = Document(
    doc_id="kestrel_segments",
    source_path="kestrel_segments.pdf",
    pages=[
        Page(
            1,
            "ok",
            [
                heading("Segment Information"),
                table(
                    "Segment (₹ crore) | FY2025 | FY2024",
                    *(
                        f"Business unit {n} | {300 + 7 * n:,} | {280 + 5 * n:,}"
                        for n in range(1, 13)
                    ),
                ),
                block("Segment results are reported to the Board every quarter."),
            ],
        ),
    ],
)

# (max_tokens, overlap_tokens): the project default, and a small limit that
# forces every chunker to cut pages and paragraphs into several chunks.
BUDGETS = {"default_512": (512, 50), "small_32": (32, 6)}


def rule_cases(expected_failures: dict[tuple[str, str, str], str] | None = None):
    """One param per (document, budget, chunker); xfail the ones listed, with their reason."""
    expected_failures = expected_failures or {}
    for doc in (REPORT, LONG_TABLE):
        for budget in BUDGETS:
            for strategy in STRATEGIES:
                reason = expected_failures.get((doc.doc_id, budget, strategy))
                yield pytest.param(
                    (doc, budget, strategy),
                    id=f"{doc.doc_id}-{budget}-{strategy}",
                    marks=pytest.mark.xfail(reason=reason, strict=False) if reason else (),
                )


@pytest.fixture(params=list(rule_cases()))
def rule_run(request):
    """(document, the config numbers used, the chunks) for one chunker."""
    doc, budget, strategy = request.param
    max_tokens, overlap_tokens = BUDGETS[budget]
    chunks = run(copy.deepcopy(doc), strategy, max_tokens, overlap_tokens)
    return doc, (strategy, max_tokens, overlap_tokens), chunks


def test_rule_fixtures_produce_chunks(rule_run):
    # Guards the other rules: they would all pass trivially on an empty list.
    doc, _, chunks = rule_run
    assert chunks, f"no chunks for {doc.doc_id}"


def test_ids_are_unique(rule_run):
    _, _, chunks = rule_run
    ids = [c.chunk_id for c in chunks]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    assert not duplicates, f"duplicate chunk ids: {duplicates}"


def test_ids_are_the_same_on_a_second_run(rule_run):
    doc, (strategy, max_tokens, overlap_tokens), first = rule_run
    second = run(copy.deepcopy(doc), strategy, max_tokens, overlap_tokens)
    assert [c.chunk_id for c in second] == [c.chunk_id for c in first]
    assert [c.text for c in second] == [c.text for c in first]


def test_n_tokens_is_within_the_limit(rule_run):
    _, (_, max_tokens, _), chunks = rule_run
    embed = EmbedConfig()
    limit = min(max_tokens, tokens.chunk_limit(embed.model, embed.passage_prefix))
    for c in chunks:
        assert c.n_tokens <= limit, f"{c.chunk_id} says {c.n_tokens} tokens > {limit}"
        # n_tokens must also be true (schema: counted with the embedding
        # tokenizer, prefix included), or a chunker could pass by under-reporting.
        actual = tokens.count_tokens(embed.passage_prefix + c.text, embed.model)
        assert c.n_tokens == actual, f"{c.chunk_id} says {c.n_tokens} tokens, has {actual}"


def test_no_chunk_is_empty(rule_run):
    _, _, chunks = rule_run
    empty = [c.chunk_id for c in chunks if not c.text.strip()]
    assert not empty, f"empty chunks: {empty}"


# (document, budget, strategy) -> why that chunker is expected to break the rule there.
TEXT_EXPECTED_FAILURES = {
    ("kestrel_segments", "small_32", "section"): (
        "REP-08 design: a table too long for one chunk is split between rows and each "
        "later part starts with a repeated copy of the header row, so those parts are "
        "not an exact slice of the page (the one exception the section chunker documents)"
    ),
}


@pytest.mark.parametrize("rule_run", list(rule_cases(TEXT_EXPECTED_FAILURES)), indirect=True)
def test_chunk_text_is_cut_from_the_document(rule_run):
    doc, _, chunks = rule_run
    pages = {p.page: p.text for p in text_pages(doc)}
    # A chunk may cross pages, and chunkers join pages differently ("\n\n",
    # skipping blank pages or not), so only there whitespace is compared loosely.
    whole = squash(" ".join(pages.values()))
    for c in chunks:
        if c.page_start == c.page_end:
            # On one page the text must be an exact slice of that very page.
            assert c.text in pages.get(c.page_start, ""), (
                f"{c.chunk_id} is not an exact piece of page {c.page_start}: {c.text!r}"
            )
        else:
            assert squash(c.text) in whole, f"{c.chunk_id} is not in the document: {c.text!r}"


def test_page_range_is_valid(rule_run):
    doc, _, chunks = rule_run
    pages_with_text = {p.page for p in text_pages(doc)}
    for c in chunks:
        assert c.page_start <= c.page_end, f"{c.chunk_id}: {c.page_start} > {c.page_end}"
        assert c.page_start in pages_with_text, f"{c.chunk_id} starts on a page with no text"
        assert c.page_end in pages_with_text, f"{c.chunk_id} ends on a page with no text"


# --- Part 2: 10 financial cases ---------------------------------------------


@dataclass(frozen=True)
class FinancialCase:
    name: str
    blocks: tuple[Block, ...]  # the snippet, after its section heading
    pairs: tuple[tuple[str, str], ...]  # (period, figure): must share a chunk
    explanation: str  # the sentence that explains...
    explains: str  # ...this figure: must share a chunk with it


CASES = [
    FinancialCase(
        name="revenue_two_years",
        blocks=(
            heading("Revenue"),
            block(
                "Revenue from operations: FY2024 ₹8,412 crore; FY2025 ₹9,630 crore. "
                "The increase was primarily attributable to higher domestic sales of "
                "industrial pumps."
            ),
        ),
        pairs=(("FY2024", "₹8,412 crore"), ("FY2025", "₹9,630 crore")),
        explanation="The increase was primarily attributable to higher domestic sales",
        explains="₹9,630 crore",
    ),
    FinancialCase(
        name="net_profit_and_year",
        blocks=(
            heading("Profitability"),
            block(
                "Net profit for FY2025 stood at ₹1,214 crore, compared with ₹987 crore "
                "in FY2024. Lower finance costs after the early repayment of term loans "
                "supported the improvement."
            ),
        ),
        pairs=(("FY2025", "₹1,214 crore"), ("FY2024", "₹987 crore")),
        explanation="Lower finance costs after the early repayment of term loans",
        explains="₹1,214 crore",
    ),
    FinancialCase(
        name="ebitda_with_explanation",
        blocks=(
            heading("EBITDA"),
            block(
                "EBITDA for the year ended 31 March 2025 was ₹2,356 crore (FY2024: "
                "₹2,018 crore), and the EBITDA margin was 24.5%."
            ),
            block(
                "EBITDA excludes the one-time gain of ₹142 crore on the sale of the Pune "
                "warehouse, which is reported under other income."
            ),
        ),
        pairs=(("year ended 31 March 2025", "₹2,356 crore"), ("FY2024", "₹2,018 crore")),
        explanation="EBITDA excludes the one-time gain of ₹142 crore",
        explains="₹2,356 crore",
    ),
    FinancialCase(
        name="operating_expenses_pct_change",
        blocks=(
            heading("Operating Expenses"),
            block(
                "Operating expenses rose 11.2% to ₹6,074 crore in FY2025, from ₹5,462 "
                "crore in FY2024. Employee costs and ocean freight charges accounted for "
                "most of the increase."
            ),
        ),
        pairs=(("FY2025", "₹6,074 crore"), ("FY2024", "₹5,462 crore"), ("11.2%", "₹6,074 crore")),
        explanation="Employee costs and ocean freight charges accounted for most",
        explains="₹6,074 crore",
    ),
    FinancialCase(
        name="total_assets_table",
        blocks=(
            heading("Balance Sheet"),
            table(
                "₹ crore | 31 March 2025 | 31 March 2024",
                "Total assets | 18,450 | 16,905",
                "Total equity | 11,032 | 9,870",
            ),
            block(
                "Total assets grew mainly because of capital work-in-progress at the new "
                "Hosur plant."
            ),
        ),
        pairs=(("31 March 2025", "18,450"), ("31 March 2024", "16,905")),
        explanation="Total assets grew mainly because of capital work-in-progress",
        explains="18,450",
    ),
    FinancialCase(
        name="debt_and_reporting_date",
        blocks=(
            heading("Borrowings"),
            block(
                "As at 31 March 2025, outstanding borrowings were ₹3,280 crore, of which "
                "₹740 crore is repayable within twelve months. Borrowings fell from ₹4,115 "
                "crore at 31 March 2024 because the company prepaid its 2027 debentures."
            ),
        ),
        pairs=(("31 March 2025", "₹3,280 crore"), ("31 March 2024", "₹4,115 crore")),
        explanation="because the company prepaid its 2027 debentures",
        explains="₹3,280 crore",
    ),
    FinancialCase(
        name="cash_flow_with_explanation",
        blocks=(
            heading("Cash Flow"),
            block(
                "Net cash generated from operating activities in FY2025 was ₹1,905 crore "
                "(FY2024: ₹1,512 crore)."
            ),
            block(
                "The improvement reflects faster collection of trade receivables, with "
                "debtor days falling from 71 to 58."
            ),
        ),
        pairs=(("FY2025", "₹1,905 crore"), ("FY2024", "₹1,512 crore")),
        explanation="The improvement reflects faster collection of trade receivables",
        explains="₹1,905 crore",
    ),
    FinancialCase(
        name="gross_profit_and_revenue",
        blocks=(
            heading("Gross Profit"),
            table(
                "₹ crore | FY2025 | FY2024",
                "Revenue from operations | 9,630 | 8,412",
                "Cost of materials consumed | 5,201 | 4,688",
                "Gross profit | 4,429 | 3,724",
            ),
            block("Gross margin improved to 46.0% from 44.3% as copper prices eased."),
        ),
        pairs=(("FY2025", "4,429"), ("FY2025", "9,630"), ("Gross profit", "4,429")),
        explanation="Gross margin improved to 46.0% from 44.3%",
        explains="4,429",
    ),
    FinancialCase(
        name="yoy_growth_and_base",
        blocks=(
            heading("Order Book"),
            block(
                "The order book grew 18.4% year on year to ₹12,780 crore at the end of "
                "FY2025, from a base of ₹10,794 crore in FY2024. Export orders from "
                "European rail operators contributed about half of the growth."
            ),
        ),
        pairs=(
            ("FY2025", "₹12,780 crore"),
            ("FY2024", "₹10,794 crore"),
            ("18.4%", "₹10,794 crore"),
        ),
        explanation="Export orders from European rail operators contributed",
        explains="18.4%",
    ),
    FinancialCase(
        name="segment_revenue_and_descriptions",
        blocks=(
            heading("Segment Revenue"),
            table(
                "Segment revenue (₹ crore) | FY2025 | FY2024",
                "Industrial Pumps | 5,870 | 5,016",
                "Power Transmission | 2,644 | 2,371",
                "Agri Solutions | 1,116 | 1,025",
            ),
            block(
                "Industrial Pumps supplies centrifugal and slurry pumps to mining companies "
                "and water utilities."
            ),
        ),
        pairs=(("FY2025", "Industrial Pumps | 5,870"), ("FY2025", "Agri Solutions | 1,116")),
        explanation="Industrial Pumps supplies centrifugal and slurry pumps",
        explains="Industrial Pumps | 5,870",
    ),
]

# Every case sits in the same surroundings: some report text before it (so
# chunk boundaries do not simply fall at its edges) and a paragraph after it.
PREAMBLE = (
    heading("Directors' Report"),
    block(
        "The Directors present the annual report of Kestrel Components Ltd together "
        "with the audited financial statements for the year ended 31 March 2025. "
        "Figures are consolidated unless stated otherwise."
    ),
)
CLOSING = block("The Board reviewed these results at its meeting held on 14 May 2025.")


def case_document(case: FinancialCase) -> Document:
    return Document(
        doc_id=f"kestrel_{case.name}",
        source_path="kestrel.pdf",
        pages=[Page(1, "ok", [*PREAMBLE, *case.blocks, CLOSING])],
    )


def test_case_strings_are_written_exactly_once_in_their_snippet():
    # If a figure appeared twice, "same chunk" could be met by the wrong copy.
    assert len(CASES) == 10
    assert len({c.name for c in CASES}) == 10
    for case in CASES:
        text = case_document(case).pages[0].text
        figures = {f for _, f in case.pairs} | {case.explains}
        for figure in figures:
            assert text.count(figure) == 1, f"{case.name}: {figure!r} is not unique"
        assert text.count(case.explanation) == 1, case.name


# The issue's setting (512 tokens, default overlap), and a tight one: a
# chunk that holds one snippet comfortably but not the whole page around it.
CASE_BUDGETS = {"default_512": (512, 50), "tight_48": (48, 8)}

# Why the fixed chunker fails some cases at the tight budget: its windows are
# 48 words long and start every 40 words wherever that falls, and an 8-word
# overlap is too short to carry a figure into the next window. The cuts depend
# only on word counts (pinned above), so they are the same on every run.
FIXED = "fixed chunker (48 tokens, 8 overlap) cuts blindly: "

# (budget, strategy, case name) -> why that chunker is expected to fail there.
PERIOD_EXPECTED_FAILURES = {
    ("tight_48", "fixed", "gross_profit_and_revenue"): FIXED
    + "window 1 ends inside the table before the 'Gross profit' row, and window 2, "
    "which has that row, starts below the 'FY2025' header row",
    ("tight_48", "fixed", "yoy_growth_and_base"): FIXED
    + "window 1 ends before the base figure ₹10,794 crore, and window 2 starts after "
    "'18.4%', so the growth rate never meets its base",
    ("tight_48", "fixed", "segment_revenue_and_descriptions"): FIXED
    + "window 1 ends after the 'Industrial Pumps' row, and window 2, which has the "
    "'Agri Solutions' row, starts below the 'FY2025' header row",
}
EXPLANATION_EXPECTED_FAILURES = {
    ("tight_48", "fixed", "revenue_two_years"): FIXED
    + "window 1 ends midway through the explanation, and window 2 starts between "
    "'₹9,630' and 'crore'",
    ("tight_48", "fixed", "net_profit_and_year"): FIXED
    + "window 1 ends midway through the explanation, and window 2 starts after "
    "'₹1,214 crore'",
    ("tight_48", "fixed", "operating_expenses_pct_change"): FIXED
    + "window 1 ends midway through the explanation, and window 2 starts after "
    "'₹6,074 crore'",
    ("tight_48", "fixed", "yoy_growth_and_base"): FIXED
    + "window 1 ends before the explanation, and window 2 starts after '18.4%'",
}


def case_params(expected_failures: dict[tuple[str, str, str], str]):
    """One param per (budget, chunker, case); xfail the ones listed, with their reason."""
    for budget in CASE_BUDGETS:
        for strategy in STRATEGIES:
            for case in CASES:
                reason = expected_failures.get((budget, strategy, case.name))
                marks = pytest.mark.xfail(reason=reason, strict=False) if reason else ()
                yield pytest.param(
                    budget, strategy, case, id=f"{budget}-{strategy}-{case.name}", marks=marks
                )


@pytest.mark.parametrize(
    ("budget", "strategy", "case"), list(case_params(PERIOD_EXPECTED_FAILURES))
)
def test_period_stays_with_its_figure(budget, strategy, case):
    chunks = run(case_document(case), strategy, *CASE_BUDGETS[budget])
    for period, figure in case.pairs:
        assert any(period in c.text and figure in c.text for c in chunks), (
            f"no chunk has both {period!r} and {figure!r}:\n{show(chunks)}"
        )


@pytest.mark.parametrize(
    ("budget", "strategy", "case"), list(case_params(EXPLANATION_EXPECTED_FAILURES))
)
def test_explanation_stays_with_its_figure(budget, strategy, case):
    chunks = run(case_document(case), strategy, *CASE_BUDGETS[budget])
    assert any(case.explanation in c.text and case.explains in c.text for c in chunks), (
        f"no chunk has both {case.explains!r} and its explanation:\n{show(chunks)}"
    )
