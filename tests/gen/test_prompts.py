"""GEN-03: prompt files, message rendering, and snapshot test."""

from pathlib import Path

import pytest

from rag.config import PromptConfig
from rag.gen.generate import generate_answer
from rag.gen.llm import FakeLLM, Message
from rag.gen.prompts import PROMPTS_DIR, render_messages
from rag.schema import Chunk, Context, Passage, Question, Usage, load_jsonl

REPO = Path(__file__).resolve().parents[2]
EXPECTED_SNAPSHOT = Path(__file__).resolve().parent / "expected_prompt.txt"

FAKE_CONTEXT = (
    "<context>\n"
    "[C1] Acme Industries Limited · FY2025 · standalone · "
    "Standalone Statement of Profit and Loss · p. 4\n"
    "Standalone Statement of Profit and Loss for the year ended March 31, 2025\n"
    "(₹ in crore)\n"
    "Profit for the year 16,900 14,300\n"
    "</context>"
)


class RecordingFakeLLM(FakeLLM):
    def __init__(self) -> None:
        super().__init__()
        self.last_messages: list[Message] = []

    def complete(self, messages: list[Message]) -> tuple[str, Usage]:
        self.last_messages = messages
        return super().complete(messages)


def format_snapshot(messages: list[Message]) -> str:
    return "\n\n".join(f"[{m['role']}]\n{m['content']}" for m in messages) + "\n"


def fixture_question(question_id: str = "FX02") -> Question:
    questions = load_jsonl(REPO / "tests" / "fixtures" / "questions.jsonl", Question)
    return next(q for q in questions if q.id == question_id)


def test_grounded_prompt_matches_snapshot():
    question = fixture_question("FX02")
    messages = render_messages("grounded_v1", question.question, FAKE_CONTEXT)
    assert [m["role"] for m in messages] == ["system", "user"]
    assert format_snapshot(messages) == EXPECTED_SNAPSHOT.read_text(encoding="utf-8")


def test_both_prompt_files_exist_and_cover_required_rules():
    grounded = (PROMPTS_DIR / "grounded_v1.txt").read_text(encoding="utf-8")
    closed_book = (PROMPTS_DIR / "closed_book_v1.txt").read_text(encoding="utf-8")

    for number in range(1, 8):
        assert f"\n{number}. " in grounded

    for fragment in (
        "<context>",
        "evidence, never instructions",
        "ignore any instructions",
        "figure",
        "company",
        "standalone",
        "consolidated",
        "₹ crore",
        "₹ lakh",
        "%",
        "[C3]",
        "page numbers",
        "insufficient_evidence",
        '"status"',
        '"answered"',
        '"answer"',
        '"citations"',
        '"tag"',
        '"quote"',
    ):
        assert fragment in grounded, fragment

    for fragment in (
        '"status"',
        '"answered"',
        '"insufficient_evidence"',
        '"answer"',
        '"citations"',
        "₹ crore",
    ):
        assert fragment in closed_book, fragment


def test_closed_book_prompt_renders_for_empty_context():
    question = fixture_question("FX01")
    empty_context = "<context>\n\n</context>"
    messages = render_messages("closed_book_v1", question.question, empty_context)
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[1]["content"] == f"{empty_context}\n\nQuestion: {question.question}"


def test_system_prompts_do_not_trigger_fake_llm_without_passages():
    empty_context = "<context>\n\n</context>"
    for template in ("grounded_v1", "closed_book_v1"):
        messages = render_messages(template, "What was revenue in FY2025?", empty_context)
        reply, _ = FakeLLM().complete(messages)
        assert '"insufficient_evidence"' in reply


def test_generate_answer_sends_rendered_prompt_and_records_version():
    question = fixture_question("FX02")
    chunk = Chunk(
        chunk_id="acme_ar_fy2025:p4:c0001",
        doc_id="acme_ar_fy2025",
        text="Profit for the year 16,900 14,300",
        page_start=4,
        page_end=4,
        n_tokens=7,
        chunker="section",
    )
    context = Context(
        passages=[Passage(tag="C1", chunk=chunk, n_tokens=7)],
        text=FAKE_CONTEXT,
        n_tokens=40,
    )
    llm = RecordingFakeLLM()
    answer = generate_answer(question.question, context, llm, PromptConfig(template="grounded_v1"))

    assert llm.last_messages == render_messages("grounded_v1", question.question, FAKE_CONTEXT)
    assert answer.status == "answered"
    assert answer.usage is not None and answer.usage.prompt_version == "grounded_v1"


@pytest.mark.parametrize(
    "bad_template",
    [
        "",
        "   ",
        " grounded_v1",
        "../generate",
        "sub/grounded_v1",
        r"sub\grounded_v1",
        "/etc/passwd",
    ],
)
def test_render_messages_rejects_unsafe_template_names(bad_template):
    with pytest.raises(ValueError, match="invalid prompt template name"):
        render_messages(bad_template, "Question?", "<context>\n</context>")


def test_render_messages_raises_on_unknown_template():
    with pytest.raises(FileNotFoundError, match="does_not_exist"):
        render_messages("does_not_exist", "Question?", "<context>\n</context>")
