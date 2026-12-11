"""Build the system and user messages sent to the language model.

Owner: G1        Issue: GEN-03 (issues/GEN-03.md)

Prompt text lives in plain files under prompts/<template>.txt so every wording
change shows up clearly in review and snapshot tests.
"""

from __future__ import annotations

from pathlib import Path

PROMPTS_DIR = (Path(__file__).parent / "prompts").resolve()


def render_messages(template: str, question: str, context_text: str) -> list[dict[str, str]]:
    """Read prompts/<template>.txt and return [system message, user message]."""
    if (
        not template
        or template != template.strip()
        or "/" in template
        or "\\" in template
        or ".." in template
    ):
        raise ValueError(f"invalid prompt template name: {template!r}")

    path = (PROMPTS_DIR / f"{template}.txt").resolve()
    if path.parent != PROMPTS_DIR:
        raise ValueError(f"invalid prompt template name: {template!r}")
    if not path.is_file():
        raise FileNotFoundError(f"prompt template {template!r} not found at {path}")

    system_text = path.read_text(encoding="utf-8").strip()
    user_text = f"{context_text}\n\nQuestion: {question}"
    return [
        {"role": "system", "content": system_text},
        {"role": "user", "content": user_text},
    ]
