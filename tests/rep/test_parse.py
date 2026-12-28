import json
from pathlib import Path

import pymupdf
import pytest

from rag.config import ParseConfig
from rag.match import normalize
from rag.rep import parse as parser
from rag.rep.parse import parse_pdf

FIXTURES = Path(__file__).parents[1] / "fixtures"
PDF = FIXTURES / "acme_ar_fy2025.pdf"
EXPECTED = json.loads((FIXTURES / "acme_ar_fy2025.expected.json").read_text(encoding="utf-8"))


def test_parse_fixture_pages_status_order_and_geometry():
    doc = parse_pdf(PDF, "acme_ar_fy2025", ParseConfig())

    assert doc.doc_id == "acme_ar_fy2025"
    assert doc.source_path == str(PDF)
    assert doc.parse_seconds >= 0
    assert len(doc.pages) == EXPECTED["page_count"]

    for page, expected in zip(doc.pages, EXPECTED["pages"], strict=True):
        assert page.page == expected["page"]
        assert page.status == expected["status"]
        assert page.width > 0
        assert page.height > 0

        text = normalize(page.text)
        position = 0
        for fragment in expected["in_order"]:
            found = text.find(normalize(fragment), position)
            assert found >= 0, f"page {page.page}: {fragment!r} missing or out of order"
            position = found + 1

        assert [block.order for block in page.blocks] == list(range(len(page.blocks)))
        assert all(block.block_type == "paragraph" for block in page.blocks)

    assert doc.pages[0].blocks[1].bold
    assert doc.pages[5].reason == "0 characters, page has an image"


def test_parse_missing_path_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        parse_pdf(tmp_path / "missing.pdf", "missing", ParseConfig())


def test_empty_and_short_text_pages_are_not_misclassified(tmp_path):
    path = tmp_path / "short-pages.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        short_page = pdf.new_page()
        short_page.insert_text((20, 20), "short")
        pdf.save(path)

    doc = parse_pdf(path, "short-pages", ParseConfig())

    assert [page.status for page in doc.pages] == ["empty", "ok"]


def test_page_failure_does_not_drop_other_pages(tmp_path, monkeypatch):
    class Rect:
        width = 100.0
        height = 200.0

    class PdfPage:
        rect = Rect()

        def get_text(self, _format):
            return {
                "blocks": [
                    {
                        "type": 0,
                        "bbox": (10, 10, 50, 20),
                        "lines": [{"spans": [{"text": "page text", "size": 10, "flags": 0}]}],
                    }
                ]
            }

        def get_images(self):
            return []

    class Pdf:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def __len__(self):
            return 2

        def __getitem__(self, index):
            if index == 1:
                raise RuntimeError("broken page")
            return PdfPage()

    path = tmp_path / "report.pdf"
    path.touch()
    monkeypatch.setattr(parser.pymupdf, "open", lambda _path: Pdf())

    doc = parse_pdf(path, "report", ParseConfig())

    assert [page.status for page in doc.pages] == ["ok", "failed"]
    assert doc.pages[0].blocks[0].text == "page text"
    assert doc.pages[1].reason == "broken page"
