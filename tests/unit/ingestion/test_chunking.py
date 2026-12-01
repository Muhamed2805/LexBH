"""Unit tests for splitting articles into retrieval chunks. All legal text is fictional."""

from itertools import pairwise
from pathlib import Path

import pytest

from lexbh.ingestion.chunking import MAX_CHUNK_CHARACTERS, chunk_article, chunk_law
from lexbh.ingestion.models import Article, ParsedLaw
from tests.unit.ingestion.helpers import CYRILLIC_FIXTURE, LATIN_FIXTURE, parse, parse_fixture

FIXTURES = [LATIN_FIXTURE, CYRILLIC_FIXTURE]


def article_text(*paragraphs: str) -> str:
    return "\n".join(["Član 1.", *paragraphs])


def only_article(text: str) -> tuple[ParsedLaw, Article]:
    law = parse(text).law
    assert len(law.articles) == 1
    return law, law.articles[0]


def assert_chunks_cover_the_article(law: ParsedLaw, article: Article, limit: int) -> None:
    chunks = chunk_article(law, article, limit)
    source = law.source_text
    assert chunks[0].start == article.start
    assert source[chunks[-1].end : article.end].strip() == ""
    for chunk in chunks:
        assert source[chunk.start : chunk.end] == chunk.text
        assert chunk.text == chunk.text.strip()
    for previous, current in pairwise(chunks):
        assert source[previous.end : current.start].strip() == ""


@pytest.mark.parametrize("path", FIXTURES)
def test_fixture_articles_are_single_chunks(path: Path) -> None:
    law = parse_fixture(path).law

    chunks = chunk_law(law)

    assert [chunk.article_id for chunk in chunks] == [article.id for article in law.articles]
    assert {chunk.ordinal for chunk in chunks} == {1}
    assert [chunk.id for chunk in chunks] == [f"{article.id}:k-1" for article in law.articles]
    for chunk, article in zip(chunks, law.articles, strict=True):
        assert chunk.text == article.text.rstrip()
        assert chunk.start == article.start


@pytest.mark.parametrize("path", FIXTURES)
@pytest.mark.parametrize("limit", [10, 40, 80, MAX_CHUNK_CHARACTERS])
def test_chunks_are_exact_spans_that_cover_each_article(path: Path, limit: int) -> None:
    law = parse_fixture(path).law

    for article in law.articles:
        assert_chunks_cover_the_article(law, article, limit)


def test_long_article_is_split_between_paragraphs() -> None:
    first = "(1) Prvi izmišljeni stav o zvonima."
    second = "(2) Drugi izmišljeni stav o zvonarima."
    third = "(3) Treći izmišljeni stav o tornjevima."
    law, article = only_article(article_text(first, second, third))

    chunks = chunk_article(law, article, limit=len(f"Član 1.\n{first}\n{second}"))

    assert [chunk.text for chunk in chunks] == [f"Član 1.\n{first}\n{second}", third]
    assert [chunk.ordinal for chunk in chunks] == [1, 2]
    assert chunks[1].id == f"{article.id}:k-2"


def test_long_paragraph_is_split_between_its_points() -> None:
    intro = "(1) Izmišljena zvona su:"
    points = ["a) gradska izmišljena zvona,", "b) seoska izmišljena zvona,", "c) crkvena zvona."]
    law, article = only_article(article_text(intro, *points))

    chunks = chunk_article(law, article, limit=40)

    assert [chunk.text for chunk in chunks] == [f"Član 1.\n{intro}", *points]
    assert_chunks_cover_the_article(law, article, 40)


def test_paragraph_without_points_is_never_cut() -> None:
    sentence = "(1) " + " ".join(["Izmišljeno zvono zvoni."] * 10)
    law, article = only_article(article_text(sentence, "(2) Kratko."))

    chunks = chunk_article(law, article, limit=50)

    assert [chunk.text for chunk in chunks] == [f"Član 1.\n{sentence}", "(2) Kratko."]
    assert len(chunks[0].text) > 50


def test_points_of_a_short_paragraph_stay_together() -> None:
    law, article = only_article(
        article_text("(1) Zvona su:", "a) gradska,", "b) seoska.", "(2) " + "Dugi stav. " * 8)
    )

    chunks = chunk_article(law, article, limit=60)

    assert chunks[0].text == "Član 1.\n(1) Zvona su:\na) gradska,\nb) seoska."


def test_paragraph_that_fits_in_a_chunk_is_not_split_between_points() -> None:
    first = "(1) Kratak stav."
    second = "(2) Izmišljena zvona su:\na) gradska izmišljena zvona,\nb) seoska izmišljena zvona."
    law, article = only_article(article_text(first, second))

    chunks = chunk_article(law, article, limit=90)

    assert [chunk.text for chunk in chunks] == [f"Član 1.\n{first}", second]


def test_context_names_the_law_the_structure_and_the_article() -> None:
    law = parse_fixture(LATIN_FIXTURE).law
    by_label = {chunk.article_id: chunk for chunk in chunk_law(law)}

    first = by_label[law.articles[0].id]
    second = by_label[law.articles[1].id]

    title = law.metadata.title
    assert first.context == (
        f"{title} > DIO PRVI OPŠTE ODREDBE > GLAVA I PREDMET ZAKONA > Član 1 - Predmet zakona"
    )
    assert second.context.endswith("> Član 2 - Značenje izraza")
