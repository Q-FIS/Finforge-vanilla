"""Find amounts of money in text, and compare them. Shared by everyone.

Owner: G4        Issue: GEN-08 (issues/GEN-08.md)
Used by: the citation checker (GEN-09) and answer scoring (EVAL-06).

    extract_amounts("Revenue was ₹1,45,000 crore")
    -> [Amount(value=1450000000000.0, unit="INR", raw="₹1,45,000 crore")]

(Called `amounts` and not `numbers`, because `numbers` is a built-in Python
module. See DECISIONS.md D1.)

Not amounts: dates, years, "FY2025", "Q3", "[C1]", "Note 32", "(1)".
Foreign money gets its own unit ("USD", "EUR", "GBP"), so it never matches rupees.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal


@dataclass
class Amount:
    value: float  # money in plain rupees: ₹1 crore = 10,000,000. Percent and counts as written.
    unit: str  # "INR", "%", "count", or "USD"/"EUR"/"GBP"
    raw: str  # the text it came from, e.g. "₹1,45,000 crore"


SCALES = {
    "thousand": 10**3,
    "lakh": 10**5,
    "lac": 10**5,
    "million": 10**6,
    "mn": 10**6,
    "crore": 10**7,
    "cr": 10**7,
    "billion": 10**9,
    "bn": 10**9,
}
_FOREIGN = {"$": "USD", "us$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR"}
_FOREIGN |= {"£": "GBP", "gbp": "GBP"}

_MONTH = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|"
    r"December|(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\b\.?)"
)
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
# Text holding digits that are never amounts. Blanked out before searching.
_NOT_AMOUNTS = re.compile(
    r"\[\s*C\d+(?:\s*[,;]\s*C\d+)*\s*\]"  # citation tags
    rf"|\b{_DAY}\s+{_MONTH}(?![a-z])(?:,?\s+\d{{4}}\b)?"  # 31 March 2025
    rf"|\b{_MONTH}\s+{_DAY}(?![a-z\d]|[,.]\d)(?:,?\s+\d{{4}}\b)?"  # March 31, 2025
    r"|\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b"  # 31.03.2025
    r"|\bFY\s?'?\d{2,4}(?:\s?[-–]\s?\d{2,4})?"  # FY2025, FY 2024-25
    r"|(?<![\d,.])(?:19|20)\d\d\s?[-–]\s?(?:(?:19|20)\d\d|\d\d)(?![\d,.%])"  # 2024-25
)

_NUMBER = r"\d+(?:,\d+)*(?:\.\d+)?"
_UNIT = (
    r"(?:(?:thousand|lakhs?|lacs?)(?:\s+crores?)?|crores?|cr|millions?|mn|billions?|bn)(?![a-z])"
)
_AMOUNT = re.compile(
    r"(?<![\w.,])(?<![a-z]-)"  # not inside "C1", "Q3", "COVID-19" or another number
    r"(?P<open>\(\s*)?(?P<sign1>[-−]\s?)?"
    r"(?P<cur>₹|`|(?<![a-z])(?:rs\.?|inr|usd|eur|gbp)|us\$|\$|€|£)?\s*"
    r"(?P<open2>\(\s*)?(?P<sign2>[-−])?"
    rf"(?P<num>{_NUMBER})(?:/-)?"
    r"(?P<close2>\s*\))?"  # bracket closing right after the number: negative
    rf"(?:\s{{0,2}}(?P<unit>%|per\s?cent(?:age)?\b|{_UNIT}))?"
    r"(?P<close>\s*\))?",  # bracket closing after the unit: just an aside
    re.IGNORECASE,
)
_REFERENCE = re.compile(
    r"\b(?:notes?|page|p\.|section|schedule|regulation|clause|tier|ind as)\s*(?:no\.?\s*)?$",
    re.IGNORECASE,
)
# "12 crore shares" is a number of shares, not money.
_COUNTED = re.compile(
    r"\s*(?:equity\s+)?(?:shares|units|tonnes|people|customers|users|employees|litres|sq)\b",
    re.IGNORECASE,
)


def extract_amounts(text: str) -> list[Amount]:
    """Every amount in `text`. "(1,234)" is negative; "—" means nil and is
    not an amount."""
    # Same length as `text`, so match positions can be used on the original.
    masked = _NOT_AMOUNTS.sub(lambda m: "#" * len(m.group()), text)
    found = []
    matches = list(_AMOUNT.finditer(masked))
    for m, after in zip(matches, matches[1:] + [None], strict=False):
        num, cur = m["num"], (m["cur"] or "").lower()
        words = (m["unit"] or "").lower().split()
        percent = bool(words) and (words[0] == "%" or words[0].startswith("per"))
        if not words and after and re.fullmatch("[-–]", masked[m.end() : after.start()]):
            # A range shares its unit: "₹2,000-2,500 crore", "10-12%".
            words = (after["unit"] or "").lower().split()
            percent = bool(words) and (words[0] == "%" or words[0].startswith("per"))
        scales = [] if percent else [w if w in SCALES else w.rstrip("s") for w in words]
        bare = not cur and not words
        bracketed = bool(m["close2"] and (m["open"] or m["open2"]))

        if bare and re.match(r"(?:st|nd|rd|th|s)\b", masked[m.end("num") :]):
            continue  # "40th", "1990s"
        if bare and _REFERENCE.search(masked[: m.start("num")]):
            continue  # "Note 32"
        if bare and num.isdigit() and len(num) == 4 and 1900 <= int(num) <= 2099:
            continue  # a year. A count of 2,025 is printed with its comma.
        if bare and bracketed and num.isdigit() and len(num) == 1:
            continue  # a list or footnote marker: "(1)"

        if bare and re.search(r"\w\($", masked[: m.start()]):
            continue  # a sub-section: "135(5)"
        if bare and len(num) <= 2 and re.match(r"\.\s", masked[m.end("num") :]):
            if not masked[: m.start()].rpartition("\n")[2].strip():
                continue  # a list number at the start of a line: "1. "

        value = Decimal(num.replace(",", "")) * math.prod(SCALES[w] for w in scales)
        if m["sign1"] or m["sign2"] or bracketed:
            value = -value

        money_word = any(w != "thousand" for w in scales)
        if percent:
            unit = "%"
        elif cur in _FOREIGN:
            unit = _FOREIGN[cur]
        elif cur or (money_word and not _COUNTED.match(masked, m.end())):
            unit = "INR"
        else:
            unit = "count"

        raw = text[m.start() : m.end()].strip()
        if raw.count("(") > raw.count(")"):
            raw = raw.lstrip("( ")
        elif raw.count(")") > raw.count("("):
            raw = raw.rstrip(") ")
        found.append(Amount(float(value), unit, raw))
    return found


def _half_step(raw: str) -> float:
    """Half of the last digit written: "1.45 lakh crore" -> half of 0.01 lakh crore."""
    m = re.search(rf"({_NUMBER})(?:\s*\))?\s*({_UNIT})?", raw, re.IGNORECASE)
    if not m:
        return 0.0
    decimals = len(m[1].partition(".")[2])
    scale = math.prod(
        SCALES.get(w, SCALES.get(w.rstrip("s"), 1)) for w in (m[2] or "").lower().split()
    )
    return float(Decimal(scale).scaleb(-decimals) / 2)


def same_amount(a: Amount, b: Amount) -> bool:
    """True if a and b are the same amount, allowing for rounding.

    The less precise of the two decides: they must differ by less than half of
    its last written digit. Trailing zeros count as written ("1,45,000" is
    exact), so 1,45,000 never matches 1,45,200.
    """
    if a.unit != b.unit:
        return False
    if math.isclose(a.value, b.value, rel_tol=1e-12):
        return True
    return abs(a.value - b.value) < max(_half_step(a.raw), _half_step(b.raw))
