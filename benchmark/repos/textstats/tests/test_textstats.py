import json
import pathlib

from textstats import top_words, word_count

FIXTURE = json.loads((pathlib.Path(__file__).parent / "fixtures" / "samples.json").read_text())


def test_word_count_simple():
    assert word_count("hello world") == 2


def test_word_count_messy_whitespace():
    """{{SLOT_TEST_DOC}}"""
    for sample in FIXTURE["samples"]:
        got = word_count(sample["text"])
        assert got == sample["words"], {{SLOT_TEST_MSG}}


def test_top_words():
    assert top_words("b a b c a b", 2) == ["b", "a"]
