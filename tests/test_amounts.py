import pytest

from rag.amounts import Amount, extract_amounts, same_amount

CRORE = 10**7


@pytest.mark.parametrize(
    ("text", "value", "unit"),
    [
        ("₹1,45,000 crore", 145000 * CRORE, "INR"),
        ("Rs. 3.2 lakh", 320000, "INR"),
        ("Rs.500", 500, "INR"),
        ("INR 450 million", 450e6, "INR"),
        ("₹1.45 lakh crore", 1.45e12, "INR"),
        ("₹1450 billion", 1.45e12, "INR"),
        ("₹5 thousand crore", 5000 * CRORE, "INR"),
        ("12 Cr.", 12 * CRORE, "INR"),
        ("₹1,45,000\ncrore", 145000 * CRORE, "INR"),
        ("(1,234.5)", -1234.5, "count"),
        ("₹(384) crore", -384 * CRORE, "INR"),
        ("(384) crore", -384 * CRORE, "INR"),
        ("-₹384 crore", -384 * CRORE, "INR"),
        ("(₹500 crore)", 500 * CRORE, "INR"),
        ("12.5%", 12.5, "%"),
        ("4 per cent", 4, "%"),
        ("(20.8%)", 20.8, "%"),
        ("1,45,000", 145000, "count"),
        ("23,450 employees", 23450, "count"),
        ("12 crore shares", 12 * CRORE, "count"),
        ("US$ 2 billion", 2e9, "USD"),
    ],
)
def test_single_amount(text, value, unit):
    [amount] = extract_amounts(text)
    assert amount.value == pytest.approx(value)
    assert amount.unit == unit


@pytest.mark.parametrize(
    "text",
    [
        "—",
        "-",
        "FY2025",
        "FY 2024-25",
        "2024-25",
        "March 31, 2025",
        "31 March 2025",
        "31.03.2025",
        "in 2025",
        "[C1] [C2, C3]",
        "Q3 and H1",
        "COVID-19",
        "Note 32",
        "(1) Revenue",
        "the 40th report",
        "Section 135(5)",
        "Tier 1 capital",
        "1. Revenue",
    ],
)
def test_not_amounts(text):
    assert extract_amounts(text) == []


def test_issue_examples():
    revenue = extract_amounts("Revenue rose to ₹1,45,000 crore, up 20.8%.")
    assert [a.raw for a in revenue] == ["₹1,45,000 crore", "20.8%"]
    assert extract_amounts("Impairment (1,234) — see note") == [Amount(-1234.0, "count", "(1,234)")]


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("₹1.45 lakh crore", "₹1,45,000 crore", True),
        ("₹1450 billion", "Rs. 1.45 lakh crore", True),
        ("₹169 billion", "₹16,900 crore", True),
        ("₹1.69 lakh crore", "₹16,900 crore", False),  # ten times bigger
        ("21%", "20.8%", True),
        ("₹1.5 lakh crore", "₹1,45,000 crore", False),
        ("₹1,45,000 crore", "₹1,45,200 crore", False),
        ("₹16,900 crore", "₹18,200 crore", False),
        ("₹16,900 crore", "₹16,900 lakh", False),
        ("₹16,900 crore", "16,900%", False),
        ("(384)", "384", False),
    ],
)
def test_same_amount(a, b, same):
    assert same_amount(extract_amounts(a)[0], extract_amounts(b)[0]) is same


@pytest.mark.parametrize(
    ("text", "values", "unit"),
    [
        ("₹2,000-2,500 crore", [2000 * CRORE, 2500 * CRORE], "INR"),
        ("grew 10-12%", [10, 12], "%"),
    ],
)
def test_range_shares_its_unit(text, values, unit):
    assert [(a.value, a.unit) for a in extract_amounts(text)] == [(v, unit) for v in values]
