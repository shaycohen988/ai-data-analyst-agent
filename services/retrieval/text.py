"""Text rules used both when the index is built and when it is searched."""

import re
import unicodedata

STOP_WORDS = frozenset(
    [
        "the",
        "a",
        "an",
        "of",
        "in",
        "is",
        "are",
        "was",
        "were",
        "what",
        "which",
        "who",
        "how",
        "many",
        "much",
        "for",
        "to",
        "and",
        "or",
        "by",
        "on",
        "with",
        "that",
        "from",
        "among",
        "have",
        "has",
        "had",
        "does",
        "do",
        "did",
        "at",
        "as",
        "be",
        "it",
        "its",
        "than",
        "list",
        "name",
        "please",
        "their",
        "there",
        "this",
        "those",
        "these",
        "if",
        "give",
    ]
)


def words(text: str) -> str:
    """`FreeMealCount (K-12)` becomes `free meal count k 12`."""
    split = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return " ".join(re.findall(r"[^\W_]+", split)).lower()


def keyword_query(text: str) -> str:
    """An FTS5 query that matches any of the words that carry meaning."""
    unique = dict.fromkeys(word for word in words(text).split() if word not in STOP_WORDS)
    return " OR ".join(f'"{word}"' for word in unique)


def normalize(value: str) -> str:
    """Ignores case, accents and extra spaces, so `München` and `munchen` are the same."""
    decomposed = unicodedata.normalize("NFKD", value)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.casefold().split())


def trigram_query(normalized: str) -> str:
    """An FTS5 query that matches any three-letter piece, which tolerates typing errors."""
    pieces = dict.fromkeys(normalized[i : i + 3] for i in range(len(normalized) - 2))
    return " OR ".join('"{}"'.format(piece.replace('"', '""')) for piece in pieces)
