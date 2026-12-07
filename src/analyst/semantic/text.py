"""Shared text normalisation for lexical scoring and the offline hash embedder."""

from __future__ import annotations

import re

_WORD = re.compile(r"[a-z0-9]+")

STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "by",
        "can",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "our",
        "per",
        "than",
        "that",
        "the",
        "their",
        "there",
        "these",
        "this",
        "to",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "which",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "you",
        "your",
        "me",
        "my",
        "much",
        "many",
    }
)


def stem(word: str) -> str:
    """Very light suffix stripper: billing/billed/bills -> bill, tickets -> ticket."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    for suffix in ("ings", "ing", "ed", "s"):
        if word.endswith(suffix) and not word.endswith("ss") and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def words(text: str) -> list[str]:
    """Lower-cased word tokens, underscores split, no stemming, stopwords kept."""
    return _WORD.findall(text.lower().replace("_", " "))


def terms(text: str) -> list[str]:
    """Stemmed content terms (stopwords removed), in order, duplicates kept."""
    return [stem(w) for w in words(text) if w not in STOPWORDS]
