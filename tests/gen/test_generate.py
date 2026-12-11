import json

from rag.config import PromptConfig
from rag.gen.generate import generate_answer
from rag.gen.llm import FakeLLM
from rag.gen.prompts import PROMPTS_DIR
from rag.schema import Context


class RecordingFakeLLM(FakeLLM):
    def __init__(self):
        super().__init__()
        self.last_messages = []

    def complete(self, messages):
        self.last_messages = messages
        return super().complete(messages)


def test_generate_answer_valid_response():
    # 1. Prepare a valid response that the fake LLM will return.
    valid_reply = json.dumps(
        {
            "status": "answered",
            "answer": "Revenue increased.",
            "citations": [],
        }
    )

    # 2. Give the fake LLM that response.
    llm = FakeLLM(replies=[valid_reply])

    # 3. Create a context containing one passage.
    context = Context(
        passages=[object()],
        text="<context>\n[C1] Revenue increased.\n</context>",
        n_tokens=10,
    )

    # 4. Call the function we want to test.
    answer = generate_answer(
        "What happened to revenue?",
        context,
        llm,
        PromptConfig(),
    )

    # 5. Check the expected behaviour.
    assert answer.status == "answered"
    assert answer.text == "Revenue increased."
    assert llm.calls == 1


def test_generate_answer_retries_after_invalid_response():
    valid_reply = json.dumps(
        {
            "status": "answered",
            "answer": "Revenue increased.",
            "citations": [],
        }
    )

    # First reply is invalid; second reply is valid.
    llm = FakeLLM(replies=["not json", valid_reply])

    context = Context(
        passages=[object()],
        text="<context>\n[C1] Revenue increased.\n</context>",
        n_tokens=10,
    )

    answer = generate_answer(
        "What happened to revenue?",
        context,
        llm,
        PromptConfig(),
    )

    assert answer.status == "answered"
    assert answer.text == "Revenue increased."
    assert llm.calls == 2
    assert answer.usage is not None


def test_generate_answer_returns_error_after_failed_retry():
    llm = FakeLLM(replies=["not json", "still not json"])

    context = Context(
        passages=[object()],
        text="<context>\n[C1] Revenue increased.\n</context>",
        n_tokens=10,
    )

    answer = generate_answer(
        "What happened to revenue?",
        context,
        llm,
        PromptConfig(),
    )

    assert answer.status == "error"
    assert answer.text == ""
    assert answer.raw == "still not json"
    assert answer.error != ""
    assert llm.calls == 2
    assert answer.usage is not None
    assert answer.usage.prompt_version == "grounded_v1"


def test_generate_answer_uses_closed_book_template_for_empty_context():
    # 1. Create a fake LLM that records the messages sent to it.
    llm = RecordingFakeLLM()

    # 2. Create a context with no retrieved passages.
    context = Context(
        passages=[],
        text="<context>\n\n</context>",
        n_tokens=2,
    )

    # 3. Call generate_answer with grounded_v1 configured.
    #    Since there are no passages, it should select closed_book_v1.
    generate_answer(
        "What happened to revenue?",
        context,
        llm,
        PromptConfig(template="grounded_v1"),
    )

    # 4. Read the expected closed-book system prompt.
    expected_system_prompt = (
        (PROMPTS_DIR / "closed_book_v1.txt").read_text(encoding="utf-8").strip()
    )

    # 5. Verify that the LLM actually received the closed-book prompt.
    assert llm.last_messages[0]["content"] == expected_system_prompt
