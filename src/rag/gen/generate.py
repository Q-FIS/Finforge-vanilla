"""Step 8: ask the model the question, with the passages, and read its answer.

Owner: G3        Issues: GEN-06 (parse the answer), GEN-07 (this function)
Prompt text: G1, issue GEN-03

The model must reply with JSON like:
    {"status": "answered", "answer": "₹1,45,000 crore [C1]",
     "citations": [{"tag": "C1", "quote": "Revenue from operations 1,45,000"}]}


"""

from __future__ import annotations

import json
import re

from rag.config import PromptConfig
from rag.gen.llm import LLM
from rag.gen.prompts import render_messages
from rag.schema import Answer, Citation, Context


def parse_answer(reply: str) -> tuple[Answer | None, str]:
    # Check whether the model returned an empty reply.
    if not reply.strip():
        return None, "the reply was empty"

    # Separate the model's reply into individual lines.
    lines = reply.splitlines()

    # Store only the lines we want to keep.
    cleaned_lines = []

    # Ignore Markdown code fences.
    for line in lines:
        if not line.strip().startswith("```"):
            cleaned_lines.append(line)

    # Join the remaining lines back into one string.
    cleaned_reply = "\n".join(cleaned_lines)

    # Find the first opening brace and last closing brace.
    start = cleaned_reply.find("{")
    end = cleaned_reply.rfind("}")

    # Check whether a JSON object was found.
    if start == -1 or end == -1:
        return None, "no JSON object found in the reply"

    # Extract the JSON part, including both braces.
    json_text = cleaned_reply[start : end + 1]

    # Convert the extracted JSON string into a Python object.
    try:
        data = json.loads(json_text)

    # Return the parsing error if the JSON is invalid.
    except ValueError as error:
        return None, str(error)

    # The JSON must represent an object (Python dictionary).
    if not isinstance(data, dict):
        return None, (f"the JSON must be an object, got {type(data).__name__}")

    # Check whether all required fields exist.
    for field in ("status", "answer", "citations"):
        if field not in data:
            return None, f"missing required field '{field}'"

    # Get and validate the status.
    status = data["status"]

    if status not in ("answered", "insufficient_evidence"):
        return None, (f"status must be 'answered' or 'insufficient_evidence', got {status!r}")

    # Get and validate the answer text.
    answer = data["answer"]

    if not isinstance(answer, str):
        return None, f"answer must be a string, got {type(answer).__name__}"

    # Get the citations from the parsed JSON.
    citations_data = data["citations"]

    if not isinstance(citations_data, list):
        return None, (f"citations must be a list, got {type(citations_data).__name__}")

    # Check each citation in the list.
    for citation_data in citations_data:
        # Each citation must be a dictionary.
        if not isinstance(citation_data, dict):
            return None, (f"each citation must be an object, got {type(citation_data).__name__}")

        # Check whether the citation has a tag field.
        if "tag" not in citation_data:
            return None, "citation is missing required field 'tag'"

        # Get and validate the citation tag.
        tag = citation_data["tag"]

        if not isinstance(tag, str) or re.fullmatch(r"C\d+", tag) is None:
            return None, f"citation tag must match 'C<number>', got {tag!r}"

        # Check whether the citation has a quote field.
        if "quote" not in citation_data:
            return None, "citation is missing required field 'quote'"

        # Get and validate the supporting quote.
        quote = citation_data["quote"]

        if not isinstance(quote, str):
            return None, (f"citation quote must be a string, got {type(quote).__name__}")

    # Convert the validated citation dictionaries into Citation objects.
    citations = [Citation(tag=item["tag"], quote=item["quote"]) for item in citations_data]

    # Create the final Answer object.
    result = Answer(
        status=status,
        text=answer,
        citations=citations,
        raw=reply,
    )

    # Return the Answer object and an empty error message.
    return result, ""


def generate_answer(question: str, context: Context, llm: LLM, cfg: PromptConfig) -> Answer:
    """Build the prompt, call the model, and retry once if its reply is invalid."""

    # 1. Select the prompt template.
    if not context.passages:
        template = "closed_book_v1"
    else:
        template = cfg.template

    # 2. Build the initial conversation.
    messages = render_messages(template, question, context.text)

    # 3. Make the first LLM call and parse its response.
    reply, usage = llm.complete(messages)
    usage.prompt_version = template
    answer, error = parse_answer(reply)

    # 4. If parsing failed, ask the LLM to correct its response.
    if answer is None:
        messages += [
            {"role": "assistant", "content": reply},
            {
                "role": "user",
                "content": f"Your reply was not valid: {error}. Reply again with JSON only.",
            },
        ]

        # 5. Make the second LLM call.
        retry_reply, retry_usage = llm.complete(messages)
        retry_answer, retry_error = parse_answer(retry_reply)

        # 6. Add token usage from both calls.
        usage.tokens_in += retry_usage.tokens_in
        usage.tokens_out += retry_usage.tokens_out

        # 7. If the second response is also invalid, return an error.
        if retry_answer is None:
            return Answer(
                status="error",
                text="",
                citations=[],
                raw=retry_reply,
                usage=usage,
                error=retry_error,
            )

        answer = retry_answer

    # 8. Attach the accumulated usage information to the answer.
    answer.usage = usage

    return answer
