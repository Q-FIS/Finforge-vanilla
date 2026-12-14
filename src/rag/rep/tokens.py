"""
Count tokens the way the EMBEDDING model counts them.

Owner: R2        Issue: REP-04 (issues/REP-04.md)

Embedding models read "tokens" (pieces of words), not words, and they have a
maximum number of tokens they can read. Chunks must fit inside that limit,
so the chunkers use these three functions to measure text.
"""

from __future__ import annotations

from functools import cache

from transformers import AutoTokenizer


@cache
def get_tokenizer(model: str):
    """Load and cache the tokenizer for a model."""
    return AutoTokenizer.from_pretrained(model)


def count_tokens(text: str, model: str) -> int:
    """How many tokens `text` is for `model`."""
    tok = get_tokenizer(model)
    return len(tok(text, add_special_tokens=False)["input_ids"])


def token_offsets(text: str, model: str) -> list[tuple[int, int]]:
    """Where each token starts and ends in `text`, as (start, end) positions.

    Chunkers use these to cut the ORIGINAL text, e.g. text[start:end].
    """
    tok = get_tokenizer(model)

    offsets = tok(text, add_special_tokens=False, return_offsets_mapping=True)["offset_mapping"]

    return [tuple(offset) for offset in offsets]


def chunk_limit(model: str, prefix: str = "") -> int:
    """The most tokens one chunk may have for `model`.

    That is the model's maximum, minus its special tokens, minus the tokens
    of the prefix some models need (e.g. "passage: ").
    """
    tok = get_tokenizer(model)

    max_length = min(tok.model_max_length, 512)
    prefix_tokens = count_tokens(prefix, model)

    return max_length - 2 - prefix_tokens
