"""Basic text statistics."""
from collections import Counter

{{SLOT_SOURCE}}


def word_count(text):
    """Number of words in text (words are separated by any whitespace)."""
    if not text.strip():
        return 0
    return len(text.split(" "))


def top_words(text, n=3):
    counts = Counter(w.lower() for w in text.split())
    return [w for w, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]
