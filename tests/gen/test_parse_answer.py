from rag.gen.generate import parse_answer


def test_parse_answer_valid_reply():
    # A valid JSON reply from the model.
    reply = """
    {
        "status": "answered",
        "answer": "Revenue was 500 crore.",
        "citations": [
            {
                "tag": "C1",
                "quote": "Revenue from operations was 500 crore."
            }
        ]
    }
    """

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing succeeded.
    assert error == ""
    assert answer is not None

    # Check the contents of the parsed answer.
    assert answer.status == "answered"
    assert answer.text == "Revenue was 500 crore."
    assert answer.citations[0].tag == "C1"
    assert answer.citations[0].quote == "Revenue from operations was 500 crore."
    assert answer.raw == reply


def test_parse_answer_with_extra_text():
    # The model's reply contains text before and after the JSON.
    reply = """
    Here is the answer you requested:

    {
        "status": "answered",
        "answer": "Revenue was 500 crore.",
        "citations": []
    }

    I hope this helps!
    """

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing succeeded despite the extra text.
    assert error == ""
    assert answer is not None

    # Check that the JSON content was extracted correctly.
    assert answer.status == "answered"
    assert answer.text == "Revenue was 500 crore."
    assert answer.citations == []

    # The original reply should remain unchanged.
    assert answer.raw == reply


def test_parse_answer_with_code_fences():
    # The model's reply contains JSON inside Markdown code fences.
    reply = """```json
{
    "status": "answered",
    "answer": "Revenue was 500 crore.",
    "citations": []
}
```"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing succeeded.
    assert error == ""
    assert answer is not None

    # Check the parsed answer.
    assert answer.status == "answered"
    assert answer.text == "Revenue was 500 crore."
    assert answer.citations == []


def test_parse_answer_with_extra_text_and_code_fences():
    # The model adds extra text and wraps the JSON in code fences.
    reply = """Here is the answer:

```json
{
    "status": "answered",
    "answer": "Revenue was 500 crore.",
    "citations": []
}
```

I hope this helps!"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing succeeded.
    assert error == ""
    assert answer is not None

    # Check the parsed answer.
    assert answer.status == "answered"
    assert answer.text == "Revenue was 500 crore."
    assert answer.citations == []

    # The original reply should remain unchanged.
    assert answer.raw == reply


def test_parse_answer_with_single_quotes():
    # The model incorrectly uses single quotes instead of double quotes.
    reply = """{
        'status': 'answered',
        'answer': 'Revenue was 500 crore.',
        'citations': []
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error.startswith("Expecting property name enclosed in double quotes")


def test_parse_answer_with_missing_status():
    # The model's reply is missing the required status field.
    reply = """{
        "answer": "Revenue was 500 crore.",
        "citations": []
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == "missing required field 'status'"


def test_parse_answer_with_missing_answer():
    # The model's reply is missing the required answer field.
    reply = """{
        "status": "answered",
        "citations": []
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == "missing required field 'answer'"


def test_parse_answer_with_missing_citations():
    # The model's reply is missing the required citations field.
    reply = """{
        "status": "answered",
        "answer": "Revenue was 500 crore."
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == "missing required field 'citations'"


def test_parse_answer_with_unknown_status():
    # The model returns a status that is not allowed.
    reply = """{
        "status": "maybe",
        "answer": "Revenue was 500 crore.",
        "citations": []
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == ("status must be 'answered' or 'insufficient_evidence', got 'maybe'")


def test_parse_answer_with_non_string_answer():
    # The model returns a number instead of a string for the answer.
    reply = """{
        "status": "answered",
        "answer": 500,
        "citations": []
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == "answer must be a string, got int"


def test_parse_answer_with_non_list_citations():
    # The model returns a string instead of a list for citations.
    reply = """{
        "status": "answered",
        "answer": "Revenue was 500 crore.",
        "citations": "C1"
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == "citations must be a list, got str"


def test_parse_answer_with_invalid_citation_tag():
    # The model returns a citation tag that does not follow the C1 format.
    reply = """{
        "status": "answered",
        "answer": "Revenue was 500 crore.",
        "citations": [
            {
                "tag": "1",
                "quote": "Revenue from operations was 500 crore."
            }
        ]
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == "citation tag must match 'C<number>', got '1'"


def test_parse_answer_with_non_string_citation_quote():
    # The model returns a number instead of a string for the citation quote.
    reply = """{
        "status": "answered",
        "answer": "Revenue was 500 crore.",
        "citations": [
            {
                "tag": "C1",
                "quote": 500
            }
        ]
    }"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == "citation quote must be a string, got int"


def test_parse_answer_with_truncated_json():
    # The model stops generating before completing the JSON.
    reply = """{
        "status": "answered",
        "answer": "Revenue was 500 crore.",
        "citations": [
            {
                "tag": "C1",
                "quote": "Revenue"""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error != ""


def test_parse_answer_with_empty_reply():
    # The model returns an empty reply.
    reply = ""

    # Parse the model's reply.
    answer, error = parse_answer(reply)

    # Check that parsing failed.
    assert answer is None
    assert error == "the reply was empty"


def test_parse_answer_with_missing_citation_tag():
    reply = """
    {
        "status": "answered",
        "answer": "Profit was 100 crore",
        "citations": [
            {"quote": "Profit for the year 100"}
        ]
    }
    """

    answer, error = parse_answer(reply)

    assert answer is None
    assert error == "citation is missing required field 'tag'"


def test_parse_answer_with_missing_citation_quote():
    reply = """
    {
        "status": "answered",
        "answer": "Profit was 100 crore",
        "citations": [
            {"tag": "C1"}
        ]
    }
    """

    answer, error = parse_answer(reply)

    assert answer is None
    assert error == "citation is missing required field 'quote'"
