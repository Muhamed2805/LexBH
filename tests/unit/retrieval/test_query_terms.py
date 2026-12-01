"""Unit tests for turning a folded question into full-text search terms."""

import pytest

from lexbh.retrieval import query_terms
from lexbh.retrieval.lexical import STOPWORDS


@pytest.mark.parametrize(
    ("folded", "expected"),
    [
        ("zalba", ["zalb:*"]),
        ("zalbe", ["zalb:*"]),
        ("postupku", ["postup:*"]),
        ("organ", ["orga:*"]),
        ("rok", ["rok"]),
        ("rada", ["rada"]),
        ("220", ["220"]),
        ("12345678", ["12345678"]),
    ],
)
def test_long_words_match_by_prefix_and_short_words_exactly(
    folded: str, expected: list[str]
) -> None:
    assert query_terms(folded) == expected


def test_prefix_keeps_at_least_four_letters() -> None:
    assert query_terms("zvono") == ["zvon:*"]
    assert query_terms("zvonar") == ["zvon:*"]


def test_stopwords_punctuation_and_repeats_are_dropped() -> None:
    assert query_terms("koji je rok za zalbu, a koji rok za tuzbu?") == [
        "rok",
        "zalb:*",
        "tuzb:*",
    ]


def test_question_of_only_stopwords_has_no_terms() -> None:
    assert query_terms("da li je to u clanu zakona?") == []
    assert query_terms("") == []


def test_characters_outside_folded_latin_split_words() -> None:
    assert query_terms("zalba-rok_2030") == ["zalb:*", "rok", "2030"]


def test_stopwords_are_folded_forms() -> None:
    assert all(word == word.lower() and word.isascii() and word.isalpha() for word in STOPWORDS)
