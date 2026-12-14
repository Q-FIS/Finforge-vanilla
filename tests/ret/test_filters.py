import pytest

from rag.ret.filters import extract_filters
from rag.schema import RegistryEntry


def _entry(company, name, aliases, fy="FY2025"):
    return RegistryEntry(
        doc_id=f"{company}_ar_{fy.lower()}",
        company=company,
        company_name=name,
        aliases=aliases,
        fy=fy,
        url="",
        pages=1,
        sha256="",
    )


REGISTRY = {
    e.doc_id: e
    for e in [
        _entry("infosys", "Infosys Limited", ["Infosys", "Infosys Ltd"]),
        _entry("infosys", "Infosys Limited", ["Infosys", "Infosys Ltd"], fy="FY2024"),
        _entry("acme", "Acme Industries Limited", ["Acme"]),
        _entry("acme_chemicals", "Acme Chemicals Limited", ["Acme Chemicals"]),
    ]
}

CASES = [
    # (question, company, fy, basis)
    ("What was Infosys' consolidated revenue in FY 2024-25?", "infosys", "FY2025", "consolidated"),
    ("Compare Acme's revenue in FY2024 and FY2025", "acme", None, None),
    ("What was revenue?", None, None, None),
    ("Infosys revenue FY2025", "infosys", "FY2025", None),
    ("Infosys revenue FY 2025", "infosys", "FY2025", None),
    ("Infosys revenue FY25", "infosys", "FY2025", None),
    ("Infosys revenue fy25", "infosys", "FY2025", None),
    ("Infosys revenue in 2024-25", "infosys", "FY2025", None),
    ("Infosys revenue in 2024–25", "infosys", "FY2025", None),
    ("Infosys revenue in financial year 2024-25", "infosys", "FY2025", None),
    ("Infosys revenue for FY2024-25", "infosys", "FY2025", None),
    ("Infosys revenue 2024-2025", "infosys", "FY2025", None),
    ("Infosys revenue for the year ended March 31, 2025", "infosys", "FY2025", None),
    ("Infosys revenue on 31st March 2025", "infosys", "FY2025", None),
    ("Infosys revenue on 31 March 2025", "infosys", "FY2025", None),
    ("Infosys revenue in FY2024 and FY2025", "infosys", None, None),
    ("Infosys FY24 vs FY25 revenue", "infosys", None, None),
    ("Infosys FY2025 and FY25", "infosys", "FY2025", None),
    ("Infosys revenue 2020-2024", "infosys", None, None),
    ("Infosys revenue in March 2025", "infosys", None, None),
    ("INFOSYS revenue", "infosys", None, None),
    ("What is Infosys's profit?", "infosys", None, None),
    ("What is Infosys' profit?", "infosys", None, None),
    ("Infosys Ltd profit FY24", "infosys", "FY2024", None),
    ("Acme Chemicals revenue FY25", "acme_chemicals", "FY2025", None),
    ("Acme revenue FY25", "acme", "FY2025", None),
    ("Compare Infosys and Acme revenue", None, None, None),
    ("Infosys   revenue    FY25", "infosys", "FY2025", None),
    ("Does Infosysx exist?", None, None, None),
    ("Standalone profit of Infosys", "infosys", None, "standalone"),
    ("Infosys CONSOLIDATED profit", "infosys", None, "consolidated"),
    ("Infosys standalone and consolidated profit", "infosys", None, None),
    ("Infosys profit FY25 standalone", "infosys", "FY2025", "standalone"),
    ("", None, None, None),
]


@pytest.mark.parametrize("q,company,fy,basis", CASES)
def test_extract_filters(q, company, fy, basis):
    f = extract_filters(q, REGISTRY)
    assert (f.company, f.fy, f.basis) == (company, fy, basis)
    assert f.source == "extracted"
