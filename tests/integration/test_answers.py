"""Integration tests for answers, run in throwaway databases.

All legal text is fictional, and the embedding model is a fictional word-hash model.
"""

import asyncio
from collections.abc import AsyncIterator

import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.answering import MAX_CITATIONS, Answerer, CitationError, cite
from lexbh.config import Settings
from lexbh.embeddings import EmbeddingsNotReadyError, index_chunks
from lexbh.embeddings.models import DEFAULT_MODEL
from lexbh.evaluation.answers import main as answers_main
from lexbh.ingestion import Jurisdiction, parse_law
from lexbh.main import create_app
from lexbh.retrieval.lexical import search_lexical
from lexbh.retrieval.places import applicable_jurisdictions
from lexbh.storage import store_law
from tests.conftest import running_client
from tests.unit.embeddings.fakes import FAKE_MODEL, FakeEmbedder
from tests.unit.evaluation.test_answers import FICTIONAL_UNANSWERABLE
from tests.unit.evaluation.test_dataset import FICTIONAL_DATASET
from tests.unit.ingestion.helpers import LATIN_FIXTURE, METADATA

pytestmark = pytest.mark.integration

LAW = parse_law(LATIN_FIXTURE.read_text(encoding="utf-8"), METADATA)
QUESTION = "Ko vodi registar?"


@pytest.fixture
async def engine(migrated_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_database_url, poolclass=NullPool)
    try:
        await store_law(engine, LAW)
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def indexed(engine: AsyncEngine) -> AsyncEngine:
    await index_chunks(engine, FakeEmbedder())
    return engine


async def change(engine: AsyncEngine, statement: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(statement))


async def test_quotes_whole_articles_exactly_as_the_law_says(indexed: AsyncEngine) -> None:
    answer = await Answerer(FakeEmbedder(), -1.0).answer(indexed, QUESTION)

    async with indexed.connect() as connection:
        source: str = (await connection.execute(text("SELECT source_text FROM laws"))).scalar_one()
    assert len(answer.citations) == MAX_CITATIONS
    assert len({citation.article_id for citation in answer.citations}) == MAX_CITATIONS
    scores = [citation.score for citation in answer.citations]
    assert scores == sorted(scores, reverse=True)
    for citation in answer.citations:
        assert citation.quote == source[citation.start : citation.end]
        assert citation.law_title == METADATA.title
        assert citation.jurisdiction == METADATA.jurisdiction


@pytest.mark.parametrize(
    ("place", "expected"),
    [
        (None, {"fiktivni-zakon", "fiktivni-fbih", "fiktivni-rs"}),
        (Jurisdiction.FBIH, {"fiktivni-zakon", "fiktivni-fbih"}),
        (Jurisdiction.RS, {"fiktivni-zakon", "fiktivni-rs"}),
        (Jurisdiction.BD, {"fiktivni-zakon"}),
    ],
)
async def test_a_place_limits_answers_to_the_laws_that_apply_there(
    engine: AsyncEngine, place: Jurisdiction | None, expected: set[str]
) -> None:
    source = "Član 1.\nRegistar vodi izmišljeni ured."
    for law_id, jurisdiction in (
        ("fiktivni-fbih", Jurisdiction.FBIH),
        ("fiktivni-rs", Jurisdiction.RS),
    ):
        metadata = METADATA.model_copy(update={"law_id": law_id, "jurisdiction": jurisdiction})
        await store_law(engine, parse_law(source, metadata))
    await index_chunks(engine, FakeEmbedder())

    answer = await Answerer(FakeEmbedder(), -1.0).answer(engine, source, place)
    async with engine.connect() as connection:
        jurisdictions = applicable_jurisdictions(place)
        lexical = await search_lexical(connection, QUESTION, limit=100, jurisdictions=jurisdictions)

    assert {citation.law_id for citation in answer.citations} == expected
    assert {hit.law_id for hit in lexical} == expected


async def test_citations_name_the_source_of_their_law(indexed: AsyncEngine) -> None:
    await change(
        indexed,
        "UPDATE laws SET source_url = 'https://primjer.test/zakon.pdf', official = true",
    )

    answer = await Answerer(FakeEmbedder(), -1.0).answer(indexed, QUESTION)

    for citation in answer.citations:
        assert citation.source_url == "https://primjer.test/zakon.pdf"
        assert citation.official
        assert citation.article_occurrence == 1


async def test_every_article_can_be_quoted(indexed: AsyncEngine) -> None:
    async with indexed.connect() as connection:
        rows = await connection.execute(text("SELECT id FROM articles"))
        ids: list[str] = list(rows.scalars())
        citations = await cite(connection, [(article_id, 0.5) for article_id in ids])

    assert [citation.article_id for citation in citations] == ids


async def test_the_minimum_score_decides_what_is_quoted(indexed: AsyncEngine) -> None:
    everything = await Answerer(FakeEmbedder(), -1.0).answer(indexed, QUESTION)
    best, second, *_ = everything.citations
    assert best.score > second.score

    exact = await Answerer(FakeEmbedder(), best.score).answer(indexed, QUESTION)
    above = await Answerer(FakeEmbedder(), best.score + 1e-6).answer(indexed, QUESTION)

    assert exact.citations == (best,)
    assert above.citations == ()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE articles SET text = text || ' Izmišljen dodatak.'",
        "UPDATE articles SET start_offset = start_offset + 1",
        "UPDATE articles SET text = '', end_offset = start_offset",
    ],
)
async def test_refuses_a_quote_that_differs_from_the_law(
    indexed: AsyncEngine, statement: str
) -> None:
    await change(indexed, statement)

    with pytest.raises(CitationError, match="differs from its law"):
        await Answerer(FakeEmbedder(), -1.0).answer(indexed, QUESTION)


async def test_refuses_to_quote_an_article_that_is_not_stored(indexed: AsyncEngine) -> None:
    async with indexed.connect() as connection:
        with pytest.raises(CitationError, match="fiktivni-zakon:cl-999 is not stored"):
            await cite(connection, [("fiktivni-zakon:cl-999", 0.9)])


async def test_refuses_to_answer_when_a_chunk_has_no_vector(indexed: AsyncEngine) -> None:
    await change(indexed, "DELETE FROM chunk_embeddings WHERE chunk_id = 'fiktivni-zakon:cl-5:k-1'")

    with pytest.raises(EmbeddingsNotReadyError, match="1 chunks"):
        await Answerer(FakeEmbedder(), -1.0).answer(indexed, QUESTION)


async def test_endpoint_answers_from_the_database(
    indexed: AsyncEngine, migrated_database_url: str
) -> None:
    settings = Settings(
        _env_file=None,
        environment="test",
        database_url=SecretStr(migrated_database_url),
        answers_enabled=True,
    )
    app = create_app(settings, answerer_loader=lambda: Answerer(FakeEmbedder(), -1.0))

    async with running_client(app) as client:
        responses = await asyncio.gather(
            *(client.post("/api/ask", json={"question": QUESTION}) for _ in range(5))
        )

    expected = await Answerer(FakeEmbedder(), -1.0).answer(indexed, QUESTION)
    for response in responses:
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "answered"
        assert [item["quote"] for item in body["citations"]] == [
            citation.quote for citation in expected.citations
        ]


async def test_endpoint_is_unavailable_without_vectors(
    engine: AsyncEngine, migrated_database_url: str
) -> None:
    settings = Settings(
        _env_file=None,
        environment="test",
        database_url=SecretStr(migrated_database_url),
        answers_enabled=True,
    )
    app = create_app(settings, answerer_loader=lambda: Answerer(FakeEmbedder(), -1.0))

    async with running_client(app) as client:
        response = await client.post("/api/ask", json={"question": QUESTION})

    assert response.status_code == 503


def test_evaluation_reports_answers_and_refusals(
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def prepare() -> None:
        engine = create_async_engine(migrated_database_url, poolclass=NullPool)
        try:
            await store_law(engine, LAW)
            await index_chunks(engine, FakeEmbedder())
        finally:
            await engine.dispose()

    asyncio.run(prepare())
    monkeypatch.setattr("lexbh.evaluation.answers.MODELS", {DEFAULT_MODEL: FAKE_MODEL})
    monkeypatch.setenv("LEXBH_DATABASE_URL", migrated_database_url)
    paths = [str(FICTIONAL_DATASET), str(FICTIONAL_UNANSWERABLE)]

    assert answers_main([*paths, "--min-score=1", "--errors"], loader=FakeEmbedder) == 0
    refusing = capsys.readouterr().out
    assert answers_main([*paths, "--min-score=-1"], loader=FakeEmbedder) == 0
    answering = capsys.readouterr().out

    assert "questions with an answer: 4" in refusing
    assert "  right article quoted   0\n" in refusing
    assert "  refused                4\n" in refusing
    assert "  refused                2\n" in refusing
    assert "ko-vodi-registar: refused\n" in refusing
    assert answering.count("  refused                0\n") == 2
    assert "    not-legal            0 of 1\n" in answering
    assert "ko-vodi-registar" not in answering


def test_evaluation_names_relevant_articles_that_are_not_stored(
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", migrated_database_url)
    paths = [str(FICTIONAL_DATASET), str(FICTIONAL_UNANSWERABLE)]

    assert answers_main(paths, loader=FakeEmbedder) == 2
    assert "4 relevant articles are not stored: fiktivni-zakon:cl-14" in capsys.readouterr().err
