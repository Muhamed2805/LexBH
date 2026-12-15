"""Integration tests for storing parsed laws, run in throwaway databases.

All legal text is fictional.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.ingestion import ArticleParagraph, ParseResult, parse_law
from lexbh.ingestion.load import main
from lexbh.storage import (
    LawNotStorableError,
    StorageIntegrityError,
    StoreOutcome,
    law_rows,
    metadata,
    store_law,
)
from tests.integration.conftest import alembic_config
from tests.unit.ingestion.helpers import CYRILLIC_FIXTURE, LATIN_FIXTURE, METADATA
from tests.unit.storage.test_rows import DUPLICATE_ARTICLE_LAW

pytestmark = pytest.mark.integration

LAW_TABLES = (
    "laws",
    "structure_headings",
    "articles",
    "article_structure",
    "article_paragraphs",
    "article_points",
    "chunks",
    "law_diagnostics",
)
EMBEDDING_TABLES = ("embedding_models", "chunk_embeddings")


def parse_with(source: str, **changes: Any) -> ParseResult:
    return parse_law(source, METADATA.model_copy(update=changes))


LATIN = LATIN_FIXTURE.read_text(encoding="utf-8")
CYRILLIC = CYRILLIC_FIXTURE.read_text(encoding="utf-8")


@pytest.fixture
async def engine(migrated_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_database_url, poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


async def scalar(engine: AsyncEngine, statement: str, **params: object) -> Any:
    async with engine.connect() as connection:
        return (await connection.execute(text(statement), params)).scalar()


async def table_counts(engine: AsyncEngine) -> dict[str, int]:
    return {table: await scalar(engine, f"SELECT count(*) FROM {table}") for table in LAW_TABLES}


def expected_counts(*results: ParseResult) -> dict[str, int]:
    counts = dict.fromkeys(LAW_TABLES, 0)
    for result in results:
        rows = law_rows(result)
        counts["laws"] += 1
        counts["structure_headings"] += len(rows.headings)
        counts["articles"] += len(rows.articles)
        counts["article_structure"] += len(rows.structure)
        counts["article_paragraphs"] += len(rows.paragraphs)
        counts["article_points"] += len(rows.points)
        counts["chunks"] += len(rows.chunks)
        counts["law_diagnostics"] += len(rows.diagnostics)
    return counts


async def test_store_creates_every_row(engine: AsyncEngine) -> None:
    result = parse_with(LATIN)

    assert await store_law(engine, result) is StoreOutcome.CREATED

    assert await table_counts(engine) == expected_counts(result)
    assert await scalar(engine, "SELECT source_text FROM laws") == result.law.source_text


async def test_stored_text_matches_the_source_span_in_python(engine: AsyncEngine) -> None:
    result = parse_with(LATIN)
    await store_law(engine, result)

    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text("SELECT id, text, start_offset, end_offset FROM articles ORDER BY position")
            )
        ).all()

    source = result.law.source_text
    assert [row.id for row in rows] == [article.id for article in result.law.articles]
    for row in rows:
        assert source[row.start_offset : row.end_offset] == row.text


async def test_storing_the_same_result_again_changes_nothing(engine: AsyncEngine) -> None:
    await store_law(engine, parse_with(LATIN))
    stored_at = await scalar(engine, "SELECT ingested_at FROM laws")

    assert await store_law(engine, parse_with(LATIN)) is StoreOutcome.UNCHANGED

    assert await scalar(engine, "SELECT ingested_at FROM laws") == stored_at


async def test_a_changed_result_replaces_the_law_without_leftovers(engine: AsyncEngine) -> None:
    await store_law(engine, parse_with(LATIN))
    retitled = parse_with(LATIN, title="Drugi fiktivni naslov")

    assert await store_law(engine, retitled) is StoreOutcome.REPLACED

    assert await table_counts(engine) == expected_counts(retitled)
    assert await scalar(engine, "SELECT title FROM laws") == "Drugi fiktivni naslov"


async def test_laws_are_kept_apart(engine: AsyncEngine) -> None:
    latin = parse_with(LATIN)
    cyrillic = parse_with(CYRILLIC, law_id="fiktivni-zakon-cirilica")
    await store_law(engine, latin)
    await store_law(engine, cyrillic)
    assert await table_counts(engine) == expected_counts(latin, cyrillic)

    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM laws WHERE id = 'fiktivni-zakon'"))

    assert await table_counts(engine) == expected_counts(cyrillic)


async def test_concurrent_first_loads_store_the_law_once(engine: AsyncEngine) -> None:
    result = parse_with(LATIN)

    outcomes = await asyncio.gather(*(store_law(engine, result) for _ in range(3)))

    assert sorted(outcomes) == sorted([StoreOutcome.CREATED, *[StoreOutcome.UNCHANGED] * 2])
    assert await table_counts(engine) == expected_counts(result)


async def test_unstorable_result_is_refused(engine: AsyncEngine) -> None:
    with pytest.raises(LawNotStorableError):
        await store_law(engine, parse_with(DUPLICATE_ARTICLE_LAW))

    assert await scalar(engine, "SELECT count(*) FROM laws") == 0


def tamper_article(result: ParseResult) -> ParseResult:
    article = result.law.articles[0]
    articles = (article.model_copy(update={"text": article.text + "!"}), *result.law.articles[1:])
    return result.model_copy(update={"law": result.law.model_copy(update={"articles": articles})})


def replace_paragraph(
    result: ParseResult, location: tuple[int, int], paragraph: ArticleParagraph
) -> ParseResult:
    article_index, paragraph_index = location
    law = result.law
    article = law.articles[article_index]
    paragraphs = list(article.paragraphs)
    paragraphs[paragraph_index] = paragraph
    articles = list(law.articles)
    articles[article_index] = article.model_copy(update={"paragraphs": tuple(paragraphs)})
    return result.model_copy(update={"law": law.model_copy(update={"articles": tuple(articles)})})


def paragraph_at(result: ParseResult, location: tuple[int, int]) -> ArticleParagraph:
    return result.law.articles[location[0]].paragraphs[location[1]]


def first_with_points(result: ParseResult) -> tuple[int, int]:
    for article_index, article in enumerate(result.law.articles):
        for paragraph_index, paragraph in enumerate(article.paragraphs):
            if paragraph.points:
                return article_index, paragraph_index
    raise AssertionError("the fixture has no point")


def span_of(paragraph: ArticleParagraph) -> dict[str, Any]:
    """Another element's span with its matching text, so that only containment is wrong."""
    return {"start": paragraph.start, "end": paragraph.end, "text": paragraph.text}


def tamper_paragraph_text(result: ParseResult) -> ParseResult:
    paragraph = paragraph_at(result, (0, 0))
    changed = paragraph.model_copy(update={"text": "Izmišljen tekst."})
    return replace_paragraph(result, (0, 0), changed)


def tamper_paragraph_outside_article(result: ParseResult) -> ParseResult:
    elsewhere = result.law.articles[-1].paragraphs[-1]
    moved = paragraph_at(result, (0, 0)).model_copy(update={**span_of(elsewhere), "points": ()})
    return replace_paragraph(result, (0, 0), moved)


def replace_first_point(result: ParseResult, **changes: Any) -> ParseResult:
    location = first_with_points(result)
    paragraph = paragraph_at(result, location)
    point = paragraph.points[0].model_copy(update=changes)
    changed = paragraph.model_copy(update={"points": (point, *paragraph.points[1:])})
    return replace_paragraph(result, location, changed)


def tamper_point_text(result: ParseResult) -> ParseResult:
    return replace_first_point(result, text="izmišljena tačka;")


def tamper_point_outside_paragraph(result: ParseResult) -> ParseResult:
    article_index, _ = first_with_points(result)
    other = result.law.articles[article_index - 1 if article_index else -1].paragraphs[0]
    return replace_first_point(result, **span_of(other))


def tamper_heading(result: ParseResult) -> ParseResult:
    law = result.law
    heading = law.structure_headings[0].model_copy(update={"label": "XLIX"})
    headings = (heading, *law.structure_headings[1:])
    return result.model_copy(
        update={"law": law.model_copy(update={"structure_headings": headings})}
    )


@pytest.mark.parametrize(
    ("tamper", "element"),
    [
        (tamper_article, "article"),
        (tamper_paragraph_text, "paragraph"),
        (tamper_paragraph_outside_article, "paragraph"),
        (tamper_point_text, "point"),
        (tamper_point_outside_paragraph, "point"),
        (tamper_heading, "structure heading"),
    ],
)
async def test_span_mismatch_rolls_back_the_whole_law(
    engine: AsyncEngine, tamper: Callable[[ParseResult], ParseResult], element: str
) -> None:
    with pytest.raises(StorageIntegrityError, match=f"^{element} "):
        await store_law(engine, tamper(parse_with(LATIN)))

    assert await table_counts(engine) == dict.fromkeys(LAW_TABLES, 0)


async def test_failed_replacement_keeps_the_stored_version(engine: AsyncEngine) -> None:
    await store_law(engine, parse_with(LATIN))
    damaged = tamper_article(parse_with(LATIN, title="Drugi fiktivni naslov"))

    with pytest.raises(StorageIntegrityError):
        await store_law(engine, damaged)

    assert await scalar(engine, "SELECT title FROM laws") == METADATA.title
    assert await table_counts(engine) == expected_counts(parse_with(LATIN))


async def test_one_law_cannot_hold_one_occurrence_of_an_article_twice(engine: AsyncEngine) -> None:
    await store_law(engine, parse_with(LATIN))
    duplicate = """
        INSERT INTO articles (id, law_id, position, number, suffix, occurrence, label, text,
                              start_offset, end_offset)
        SELECT id || '-copy', law_id, position + 1000, number, suffix, occurrence, label, text,
               start_offset, end_offset
        FROM articles WHERE suffix IS NULL ORDER BY position LIMIT 1
    """

    with pytest.raises(IntegrityError, match="uq_articles_law_id_number_suffix_occurrence"):
        async with engine.begin() as connection:
            await connection.execute(text(duplicate))


async def test_an_accepted_repeated_article_is_stored_with_its_occurrence(
    engine: AsyncEngine,
) -> None:
    repeated = parse_with(DUPLICATE_ARTICLE_LAW)

    with pytest.raises(LawNotStorableError, match="DUPLICATE_ARTICLE"):
        await store_law(engine, repeated)
    await store_law(engine, repeated, frozenset({"1"}))

    async with engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT id, number, occurrence FROM articles ORDER BY position")
        )
        stored = [tuple(row) for row in rows]
    assert stored == [("fiktivni-zakon:cl-1", 1, 1), ("fiktivni-zakon:cl-1-dup-2", 1, 2)]


CATALOG_QUERIES = {
    "columns": """
        SELECT table_name, column_name, data_type, character_maximum_length, is_nullable,
               column_default, is_generated, generation_expression
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name <> 'alembic_version'
    """,
    "constraints": """
        SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace AND conrelid <> 0
          AND conrelid::regclass::text <> 'alembic_version'
    """,
    "functions": """
        SELECT p.proname, pg_get_functiondef(p.oid) FROM pg_proc p
        WHERE p.pronamespace = 'public'::regnamespace
          AND NOT EXISTS (SELECT 1 FROM pg_depend d
                          WHERE d.objid = p.oid AND d.deptype = 'e')
    """,
    "extensions": "SELECT extname FROM pg_extension WHERE extname <> 'vector'",
    "indexes": """
        SELECT tablename, indexname, indexdef FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> 'alembic_version'
    """,
}


async def catalog(database_url: str) -> dict[str, set[tuple[Any, ...]]]:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return {
                name: {tuple(row) for row in await connection.execute(text(query))}
                for name, query in CATALOG_QUERIES.items()
            }
    finally:
        await engine.dispose()


async def create_from_metadata(database_url: str) -> None:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            # Migration 0001 enables pgvector; the schema module only describes tables.
            await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await connection.run_sync(metadata.create_all)
    finally:
        await engine.dispose()


def test_migrations_create_exactly_the_schema_module(
    migrated_database_url: str, make_temporary_database: Callable[[], str]
) -> None:
    reference_url = make_temporary_database()
    asyncio.run(create_from_metadata(reference_url))

    migrated = asyncio.run(catalog(migrated_database_url))
    reference = asyncio.run(catalog(reference_url))

    for name in CATALOG_QUERIES:
        assert migrated[name] == reference[name], name
    assert {row[0] for row in migrated["columns"]} == {*LAW_TABLES, *EMBEDDING_TABLES}


def test_downgrade_to_0001_drops_the_law_tables(migrated_database_url: str) -> None:
    command.downgrade(alembic_config(migrated_database_url), "0001")

    tables = asyncio.run(catalog(migrated_database_url))["columns"]
    assert tables == set()


def test_load_command_stores_a_law_file(
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", migrated_database_url)
    args = [str(LATIN_FIXTURE), "--law-id", "fiktivni-zakon", "--title", METADATA.title]
    args += ["--jurisdiction", "BIH", "--gazette-citation", "Fiktivni glasnik 1/26"]
    args += ["--published-on", "2026-01-15", "--official"]
    args += ["--source-url", "https://primjer.test/zakon.pdf"]

    assert main(args) == 0
    assert main(args) == 0

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines] == [
        "created fiktivni-zakon",
        "unchanged fiktivni-zakon",
    ]
    stored = asyncio.run(
        _fetch_one(
            migrated_database_url,
            "SELECT gazette_citation, published_on, source_url, official FROM laws",
        )
    )
    assert stored[0] == "Fiktivni glasnik 1/26"
    assert stored[1].isoformat() == "2026-01-15"
    assert stored[2:] == ("https://primjer.test/zakon.pdf", True)


async def _fetch_one(database_url: str, statement: str) -> tuple[Any, ...]:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return tuple((await connection.execute(text(statement))).one())
    finally:
        await engine.dispose()


def test_load_command_asks_for_migrations(
    temporary_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", temporary_database_url)
    args = [str(LATIN_FIXTURE), "--law-id", "fiktivni-zakon", "--title", METADATA.title]

    assert main([*args, "--jurisdiction", "BIH"]) == 2

    assert capsys.readouterr().err == (
        "error: nothing stored: the database schema is out of date; "
        "run alembic upgrade head first\n"
    )


def test_database_errors_do_not_echo_the_driver_message(
    server_url: URL, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    user = "no_such_lexbh_user"
    url = server_url.set(username=user, password="wrong-password")
    monkeypatch.setenv("LEXBH_DATABASE_URL", url.render_as_string(hide_password=False))
    args = [str(LATIN_FIXTURE), "--law-id", "fiktivni-zakon", "--title", METADATA.title]

    assert main([*args, "--jurisdiction", "BIH"]) == 2

    error = capsys.readouterr().err
    assert error.startswith("error: nothing stored: database error (")
    assert user not in error
    assert "wrong-password" not in error
