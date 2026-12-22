"""Unit tests for turning parse results into database rows. All legal text is fictional."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

import lexbh.storage.laws
from lexbh.ingestion import (
    DiagnosticCode,
    DiagnosticSeverity,
    Jurisdiction,
    PointKind,
    StructureKind,
    UnassignedSpan,
    parse_law,
)
from lexbh.ingestion.chunking import chunk_law
from lexbh.storage import LawNotStorableError, law_rows, storage_problems, store_law
from tests.unit.ingestion.helpers import (
    CYRILLIC_FIXTURE,
    LATIN_FIXTURE,
    METADATA,
    parse,
    parse_fixture,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = [LATIN_FIXTURE, CYRILLIC_FIXTURE]

DUPLICATE_ARTICLE_LAW = """\
FIKTIVNI ZAKON (izmišljen za testove)

Član 1.
Prvi tekst.

Član 1.
Drugi tekst.
"""


def load_migration(name: str) -> ModuleType:
    path = REPO_ROOT / "migrations" / "versions" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("path", FIXTURES)
def test_fixture_has_no_storage_problems(path: Path) -> None:
    assert storage_problems(parse_fixture(path)) == []


def test_error_diagnostics_keep_a_law_out() -> None:
    result = parse(DUPLICATE_ARTICLE_LAW)
    assert any(item.severity is DiagnosticSeverity.ERROR for item in result.diagnostics)

    problems = storage_problems(result)

    assert problems == ["1 error-severity diagnostics (DUPLICATE_ARTICLE)"]


def test_an_accepted_repeated_article_does_not_keep_a_law_out() -> None:
    assert storage_problems(parse(DUPLICATE_ARTICLE_LAW), frozenset({"1"})) == []


def test_every_repeated_article_must_be_accepted() -> None:
    two = f"{DUPLICATE_ARTICLE_LAW}\nČlan 2a.\nTreći.\n\nČlan 2a.\nČetvrti.\n"

    problems = storage_problems(parse(two), frozenset({"1"}))

    assert problems == ["2 error-severity diagnostics (DUPLICATE_ARTICLE)"]
    assert storage_problems(parse(two), frozenset({"1", "2a"})) == []


def test_an_accepted_article_must_be_repeated() -> None:
    result = parse_fixture(LATIN_FIXTURE)

    assert storage_problems(result, frozenset({"4"})) == ["article 4 is not repeated"]


def test_rows_number_the_occurrences_of_a_repeated_article() -> None:
    rows = law_rows(parse(DUPLICATE_ARTICLE_LAW))

    assert [row["occurrence"] for row in rows.articles] == [1, 2]


def test_unassigned_text_keeps_a_law_out() -> None:
    result = parse_fixture(LATIN_FIXTURE)
    span = UnassignedSpan(start=0, end=1, text=result.law.source_text[:1])
    damaged = result.model_copy(
        update={"law": result.law.model_copy(update={"unassigned": (span,)})}
    )

    assert storage_problems(damaged) == ["1 unassigned text spans"]


async def test_store_law_refuses_before_connecting() -> None:
    # Port 1 refuses connections, so reaching the database would raise a different error.
    engine = create_async_engine("postgresql+asyncpg://nobody:none@127.0.0.1:1/none")

    with pytest.raises(LawNotStorableError, match="DUPLICATE_ARTICLE"):
        await store_law(engine, parse(DUPLICATE_ARTICLE_LAW))

    await engine.dispose()


@pytest.mark.parametrize("path", FIXTURES)
def test_rows_hold_every_element_once(path: Path) -> None:
    result = parse_fixture(path)
    law = result.law
    rows = law_rows(result)

    paragraphs = [paragraph for article in law.articles for paragraph in article.paragraphs]
    points = [point for paragraph in paragraphs for point in paragraph.points]
    assert [row["id"] for row in rows.articles] == [article.id for article in law.articles]
    assert [row["id"] for row in rows.paragraphs] == [paragraph.id for paragraph in paragraphs]
    assert [row["id"] for row in rows.points] == [point.id for point in points]
    assert len(rows.headings) == len(law.structure_headings)
    assert len(rows.diagnostics) == len(result.diagnostics)
    assert len(rows.structure) == sum(len(article.structure_path) for article in law.articles)


@pytest.mark.parametrize("path", FIXTURES)
def test_rows_keep_the_text_of_their_spans(path: Path) -> None:
    result = parse_fixture(path)
    source = result.law.source_text
    rows = law_rows(result)

    assert rows.law["source_text"] == source
    for row in rows.articles:
        assert source[row["start_offset"] : row["end_offset"]] == row["text"]
    for row in [*rows.paragraphs, *rows.points]:
        assert source[row["start_offset"] : row["end_offset"]].endswith(row["text"])
    for row in rows.headings:
        assert row["label"] in source[row["start_offset"] : row["end_offset"]]


@pytest.mark.parametrize("path", FIXTURES)
def test_structure_rows_point_at_the_article_path(path: Path) -> None:
    result = parse_fixture(path)
    rows = law_rows(result)
    headings = {row["position"]: row for row in rows.headings}

    for article in result.law.articles:
        linked = sorted(
            (row["depth"], headings[row["heading_position"]])
            for row in rows.structure
            if row["article_id"] == article.id
        )
        assert [(heading["kind"], heading["start_offset"]) for _, heading in linked] == [
            (heading.kind.value, heading.start) for heading in article.structure_path
        ]


def test_positions_follow_the_source_order() -> None:
    rows = law_rows(parse_fixture(LATIN_FIXTURE))

    for table in (rows.headings, rows.articles):
        assert [row["position"] for row in table] == list(range(len(table)))
        starts = [row["start_offset"] for row in table]
        assert starts == sorted(starts)


def test_content_hash_is_stable_and_tracks_metadata() -> None:
    text = LATIN_FIXTURE.read_text(encoding="utf-8")
    first = law_rows(parse(text)).law
    again = law_rows(parse(text)).law
    retitled = METADATA.model_copy(update={"title": "Drugi fiktivni naslov"})
    renamed = law_rows(parse_law(text, retitled)).law

    assert first["content_sha256"] == again["content_sha256"]
    assert first["source_sha256"] == renamed["source_sha256"]
    assert first["content_sha256"] != renamed["content_sha256"]
    for value in (first["source_sha256"], first["content_sha256"]):
        assert len(value) == 64
        assert set(value) <= set("0123456789abcdef")


def test_migration_values_match_the_models() -> None:
    migration = load_migration("0002_law_tables")

    assert tuple(item.value for item in Jurisdiction) == migration._JURISDICTIONS
    assert tuple(item.value for item in StructureKind) == migration._STRUCTURE_KINDS
    assert tuple(item.value for item in PointKind) == migration._POINT_KINDS
    assert tuple(item.value for item in DiagnosticSeverity) == migration._SEVERITIES
    latest = load_migration("0004_title_after_open_text")
    assert latest._PREVIOUS_CODES == migration._DIAGNOSTIC_CODES
    assert tuple(item.value for item in DiagnosticCode) == (
        *latest._PREVIOUS_CODES,
        latest._NEW_CODE,
    )


def test_content_hash_tracks_chunking(monkeypatch: pytest.MonkeyPatch) -> None:
    result = parse_fixture(LATIN_FIXTURE)
    before = law_rows(result).law["content_sha256"]

    monkeypatch.setattr(lexbh.storage.laws, "chunk_law", lambda law: chunk_law(law, limit=10))

    assert law_rows(result).law["content_sha256"] != before


@pytest.mark.parametrize("path", FIXTURES)
def test_chunk_rows_follow_the_chunks(path: Path) -> None:
    result = parse_fixture(path)
    rows = law_rows(result)

    expected = chunk_law(result.law)
    assert [row["id"] for row in rows.chunks] == [chunk.id for chunk in expected]
    assert [row["position"] for row in rows.chunks] == list(range(len(expected)))
    assert {row["law_id"] for row in rows.chunks} == {result.law.metadata.law_id}
    assert [(row["start_offset"], row["end_offset"]) for row in rows.chunks] == [
        (chunk.start, chunk.end) for chunk in expected
    ]
