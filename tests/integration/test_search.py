"""Integration tests for full-text search, run in throwaway databases.

All legal text is fictional.
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import replace

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

import lexbh.storage.laws
from lexbh.ingestion import ParsedLaw, parse_law
from lexbh.ingestion.chunking import Chunk, chunk_law
from lexbh.retrieval import SearchHit, search_lexical
from lexbh.retrieval.cli import main
from lexbh.storage import StorageIntegrityError, store_law
from tests.unit.ingestion.helpers import CYRILLIC_FIXTURE, LATIN_FIXTURE, METADATA

pytestmark = pytest.mark.integration

LATIN_ID = "fiktivni-zakon"
CYRILLIC_ID = "fiktivni-zakon-cirilica"


@pytest.fixture
async def engine(migrated_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_database_url, poolclass=NullPool)
    try:
        await store_law(engine, parse_law(LATIN_FIXTURE.read_text(encoding="utf-8"), METADATA))
        cyrillic = METADATA.model_copy(update={"law_id": CYRILLIC_ID})
        await store_law(engine, parse_law(CYRILLIC_FIXTURE.read_text(encoding="utf-8"), cyrillic))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def connection(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    async with engine.connect() as connection:
        yield connection


def articles(hits: list[SearchHit], law_id: str = LATIN_ID) -> list[str]:
    """Article ids of the hits in one law, without the law prefix."""
    prefix = f"{law_id}:"
    return [hit.article_id.removeprefix(prefix) for hit in hits if hit.law_id == law_id]


@pytest.mark.parametrize(
    ("value", "folded"),
    [
        ("Žalba ČĆŠĐŽ čćšđž", "zalba ccsdz ccsdz"),
        ("ЖАЛБА против рјешења", "zalba protiv rjesenja"),
        ("Љубав Њива Џеп љ њ џ", "ljubav njiva dzep lj nj dz"),
        ("Član 12a.", "clan 12a."),
    ],
)
async def test_fold_removes_script_case_and_diacritics(
    connection: AsyncConnection, value: str, folded: str
) -> None:
    result = await connection.execute(text("SELECT lexbh_fold(:value)"), {"value": value})

    assert result.scalar_one() == folded


async def test_another_inflection_finds_the_article(connection: AsyncConnection) -> None:
    hits = await search_lexical(connection, "evidencija")

    assert articles(hits) == ["cl-9"]
    assert articles(hits, CYRILLIC_ID) == ["cl-9"]


@pytest.mark.parametrize(
    "question",
    ["registar besplatan", "REGISTAR BESPLATAN", "регистар бесплатан", "Регистар бесплатан"],
)
async def test_latin_cyrillic_and_case_find_the_same_chunks(
    connection: AsyncConnection, question: str
) -> None:
    hits = await search_lexical(connection, question)

    assert articles(hits)[0] == "cl-5"
    assert articles(hits, CYRILLIC_ID)[0] == "cl-5"


async def test_words_without_diacritics_match_words_with_them(
    connection: AsyncConnection,
) -> None:
    hits = await search_lexical(connection, "izvjestaj", law_ids=[LATIN_ID])

    assert set(articles(hits)) == {"cl-10", "cl-11"}


async def test_chunk_that_matches_more_words_ranks_first(connection: AsyncConnection) -> None:
    hits = await search_lexical(connection, "upis registar besplatan", law_ids=[LATIN_ID])

    assert articles(hits)[0] == "cl-5"
    assert [hit.score for hit in hits] == sorted((hit.score for hit in hits), reverse=True)


async def test_law_filter_and_limit_apply(connection: AsyncConnection) -> None:
    hits = await search_lexical(connection, "zvona", law_ids=[CYRILLIC_ID], limit=2)

    assert len(hits) == 2
    assert {hit.law_id for hit in hits} == {CYRILLIC_ID}


async def test_hit_is_an_exact_span_of_the_law(connection: AsyncConnection) -> None:
    hit = (await search_lexical(connection, "besplatan", law_ids=[LATIN_ID]))[0]
    source: str = (
        await connection.execute(
            text("SELECT source_text FROM laws WHERE id = :id"), {"id": LATIN_ID}
        )
    ).scalar_one()

    assert source[hit.start : hit.end] == hit.text
    assert hit.law_title == METADATA.title
    assert hit.article_label == "Član 5"
    assert hit.context.endswith("> Član 5")


@pytest.mark.parametrize("question", ["", "da li je to u zakonu?", "?!", "   "])
async def test_question_without_usable_words_finds_nothing(
    connection: AsyncConnection, question: str
) -> None:
    assert await search_lexical(connection, question) == []


@pytest.mark.parametrize(
    "question", ["registar & | ! ( ) :* <-> '", "registar') OR 1=1 --", "registar:*A & !x"]
)
async def test_query_syntax_in_a_question_is_treated_as_words(
    connection: AsyncConnection, question: str
) -> None:
    hits = await search_lexical(connection, question, law_ids=[LATIN_ID])

    assert "cl-4" in articles(hits)


@pytest.mark.parametrize("limit", [0, 101])
async def test_limit_out_of_range_is_rejected(connection: AsyncConnection, limit: int) -> None:
    with pytest.raises(ValueError, match="limit"):
        await search_lexical(connection, "registar", limit=limit)


def changed_text(law: ParsedLaw) -> list[Chunk]:
    chunks = chunk_law(law)
    return [replace(chunks[0], text=f"{chunks[0].text}!"), *chunks[1:]]


def moved_outside_its_article(law: ParsedLaw) -> list[Chunk]:
    """Give the first chunk the span and text of another article, so only containment fails."""
    chunks = chunk_law(law)
    other = chunks[-1]
    return [replace(chunks[0], start=other.start, end=other.end, text=other.text), *chunks[1:]]


@pytest.mark.parametrize("tamper", [changed_text, moved_outside_its_article])
async def test_chunk_that_does_not_match_its_span_is_not_stored(
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tamper: Callable[[ParsedLaw], list[Chunk]],
) -> None:
    monkeypatch.setattr(lexbh.storage.laws, "chunk_law", tamper)
    engine = create_async_engine(migrated_database_url, poolclass=NullPool)
    try:
        with pytest.raises(StorageIntegrityError, match=r"^chunk "):
            await store_law(engine, parse_law(LATIN_FIXTURE.read_text(encoding="utf-8"), METADATA))
        async with engine.connect() as connection:
            count: int = (
                await connection.execute(text("SELECT count(*) FROM chunks"))
            ).scalar_one()
        assert count == 0
    finally:
        await engine.dispose()


def test_search_command_prints_citations(
    engine: AsyncEngine,
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", migrated_database_url)

    assert main(["registar besplatan", "--limit", "1", "--law-id", LATIN_ID]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith(f"1. {METADATA.title}, Član 5  [score ")
    assert lines[2].startswith(f"   chunk {LATIN_ID}:cl-5:k-1, characters ")
    assert lines[3] == "   Clanak 5. Upis u registar je besplatan."


def test_search_command_exits_1_when_nothing_matches(
    engine: AsyncEngine,
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", migrated_database_url)

    assert main(["nepostojecarijec"]) == 1

    assert capsys.readouterr().out == "no matching chunks\n"


def test_search_command_asks_for_migrations(
    temporary_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", temporary_database_url)

    assert main(["registar"]) == 2

    assert capsys.readouterr().err == (
        "error: the database schema is out of date; run alembic upgrade head first\n"
    )
