"""Integration tests for chunk embeddings and semantic search, run in throwaway databases.

All legal text is fictional, and the embedding model is a fictional word-hash model.
"""

import asyncio
import dataclasses
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.embeddings import (
    EmbeddingModelMismatchError,
    EmbeddingsNotReadyError,
    delete_model,
    index_chunks,
    pending_chunks,
    require_current_vectors,
)
from lexbh.embeddings.cli import main as index_main
from lexbh.embeddings.models import MODELS, EmbeddingModel
from lexbh.evaluation.cli import main as evaluation_main
from lexbh.evaluation.metrics import distinct_articles
from lexbh.evaluation.run import build_retriever
from lexbh.ingestion import parse_law
from lexbh.retrieval import search_lexical
from lexbh.retrieval.cli import main as search_main
from lexbh.retrieval.semantic import RRF_K, search_hybrid, search_semantic
from lexbh.storage import store_law
from tests.unit.embeddings.fakes import FAKE_MODEL, FakeEmbedder, fake_vector
from tests.unit.evaluation.test_dataset import FICTIONAL_DATASET
from tests.unit.ingestion.helpers import LATIN_FIXTURE, METADATA

pytestmark = pytest.mark.integration


@pytest.fixture
async def engine(migrated_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_database_url, poolclass=NullPool)
    try:
        await store_law(engine, parse_law(LATIN_FIXTURE.read_text(encoding="utf-8"), METADATA))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def indexed(engine: AsyncEngine) -> AsyncEngine:
    await index_chunks(engine, FakeEmbedder())
    return engine


async def scalar(engine: AsyncEngine, statement: str) -> object:
    async with engine.connect() as connection:
        return (await connection.execute(text(statement))).scalar_one()


async def chunk_count(engine: AsyncEngine) -> int:
    count = await scalar(engine, "SELECT count(*) FROM chunks")
    assert isinstance(count, int)
    return count


async def test_indexing_embeds_every_chunk_once(engine: AsyncEngine) -> None:
    total = await chunk_count(engine)
    embedder = FakeEmbedder()
    progress: list[tuple[int, int]] = []

    first = await index_chunks(
        engine, embedder, batch_size=4, progress=lambda done, all_: progress.append((done, all_))
    )
    second = await index_chunks(engine, embedder)

    assert (first.embedded, first.already_current, first.still_missing) == (total, 0, 0)
    assert (second.embedded, second.already_current, second.still_missing) == (0, total, 0)
    assert len(embedder.documents) == total
    assert embedder.documents[0].startswith("Fiktivni zakon, izmišljen za testove")
    assert progress[-1] == (total, total)
    assert [done for done, _ in progress] == sorted({*range(4, total, 4), total})
    assert await scalar(engine, "SELECT count(*) FROM chunk_embeddings") == total
    assert await scalar(engine, "SELECT vector_dims(embedding) FROM chunk_embeddings LIMIT 1") == 32


async def test_stored_hash_matches_the_embedded_text(indexed: AsyncEngine) -> None:
    async with indexed.connect() as connection:
        assert await pending_chunks(connection, FAKE_MODEL) == 0
        await require_current_vectors(connection, FAKE_MODEL)


async def test_only_missing_and_stale_vectors_are_embedded_again(indexed: AsyncEngine) -> None:
    async with indexed.begin() as connection:
        await connection.execute(
            text("DELETE FROM chunk_embeddings WHERE chunk_id = 'fiktivni-zakon:cl-4:k-1'")
        )
        await connection.execute(
            text(
                "UPDATE chunk_embeddings SET input_sha256 = repeat('0', 64) "
                "WHERE chunk_id = 'fiktivni-zakon:cl-5:k-1'"
            )
        )
    embedder = FakeEmbedder()
    progress: list[tuple[int, int]] = []

    outcome = await index_chunks(
        indexed, embedder, progress=lambda done, all_: progress.append((done, all_))
    )

    assert (outcome.embedded, outcome.still_missing) == (2, 0)
    assert progress == [(2, 2)]
    assert [document.splitlines()[-1] for document in embedder.documents] == [
        "Registar vodi izmišljeni ured.",
        "Upis u registar je besplatan.",
    ]


class ChangingEmbedder(FakeEmbedder):
    """Changes the text of one chunk while its batch is being embedded."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self._url = url

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        asyncio.run(self._change())
        return super().embed_documents(texts)

    async def _change(self) -> None:
        engine = create_async_engine(self._url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "UPDATE chunks SET text = text || ' Izmijenjeno.' "
                        "WHERE id = 'fiktivni-zakon:cl-4:k-1'"
                    )
                )
        finally:
            await engine.dispose()


async def test_vector_of_text_that_changed_meanwhile_is_not_written(
    engine: AsyncEngine, migrated_database_url: str
) -> None:
    total = await chunk_count(engine)

    outcome = await index_chunks(engine, ChangingEmbedder(migrated_database_url), batch_size=1000)

    assert (outcome.embedded, outcome.still_missing) == (total, 1)
    assert await scalar(engine, "SELECT count(*) FROM chunk_embeddings") == total - 1


async def test_vectors_from_other_weights_are_refused(indexed: AsyncEngine) -> None:
    retrained = dataclasses.replace(FAKE_MODEL, revision="1" * 40)

    with pytest.raises(EmbeddingModelMismatchError, match="rebuild them"):
        await index_chunks(indexed, FakeEmbedder(retrained))
    async with indexed.connect() as connection:
        with pytest.raises(EmbeddingModelMismatchError):
            await require_current_vectors(connection, retrained)

    await delete_model(indexed, retrained)
    outcome = await index_chunks(indexed, FakeEmbedder(retrained))

    assert outcome.already_current == 0
    assert await scalar(indexed, "SELECT revision FROM embedding_models") == "1" * 40


async def test_search_needs_current_vectors(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        with pytest.raises(EmbeddingsNotReadyError, match=r"^no vectors from fiktivni-model"):
            await require_current_vectors(connection, FAKE_MODEL)
    await index_chunks(engine, FakeEmbedder())
    async with engine.begin() as connection:
        await connection.execute(
            text("DELETE FROM chunk_embeddings WHERE chunk_id LIKE :pattern"),
            {"pattern": "%:cl-4:%"},
        )
        with pytest.raises(EmbeddingsNotReadyError, match=r"^1 chunks have no current vector"):
            await require_current_vectors(connection, FAKE_MODEL)


async def test_loading_a_law_again_drops_its_vectors(indexed: AsyncEngine) -> None:
    changed = LATIN_FIXTURE.read_text(encoding="utf-8").replace(
        "Registar vodi izmišljeni ured.", "Registar vodi drugi izmišljeni ured."
    )
    await store_law(indexed, parse_law(changed, METADATA))

    outcome = await index_chunks(indexed, FakeEmbedder())

    assert outcome.already_current == 0
    assert outcome.embedded == await chunk_count(indexed)


def query(question: str) -> list[float]:
    return fake_vector(FAKE_MODEL.query_prompt + question)


async def test_semantic_search_ranks_by_similarity(indexed: AsyncEngine) -> None:
    async with indexed.connect() as connection:
        hits = await search_semantic(connection, query("Nadzor inspektor"), FAKE_MODEL, limit=3)
        everything = await search_semantic(connection, query("x"), FAKE_MODEL, limit=100)
        other_law = await search_semantic(
            connection, query("Nadzor"), FAKE_MODEL, law_ids=["drugi-zakon"]
        )

    assert hits[0].article_id == "fiktivni-zakon:cl-7"
    assert hits[0].text.endswith("\nNadzor vrši izmišljeni inspektor.")
    assert [hit.score for hit in hits] == sorted((hit.score for hit in hits), reverse=True)
    assert 0 < hits[0].score <= 1
    assert len(hits) == 3
    assert len(everything) == await chunk_count(indexed)
    assert other_law == []


async def test_semantic_search_checks_its_arguments(indexed: AsyncEngine) -> None:
    async with indexed.connect() as connection:
        with pytest.raises(ValueError, match="has 2 dimensions; fiktivni-model has 32"):
            await search_semantic(connection, [1.0, 0.0], FAKE_MODEL)
        with pytest.raises(ValueError, match="limit must be between 1 and 100"):
            await search_semantic(connection, query("x"), FAKE_MODEL, limit=0)
        with pytest.raises(ValueError, match="limit must be between 1 and 100"):
            await search_hybrid(connection, "x", query("x"), FAKE_MODEL, limit=101)


async def test_hybrid_search_fuses_both_rankings(indexed: AsyncEngine) -> None:
    question = "Ko vodi registar?"
    async with indexed.connect() as connection:
        lexical = await search_lexical(connection, question, limit=100)
        semantic = await search_semantic(connection, query(question), FAKE_MODEL, limit=100)
        hybrid = await search_hybrid(connection, question, query(question), FAKE_MODEL, limit=5)

    lexical_rank = {hit.chunk_id: rank for rank, hit in enumerate(lexical, start=1)}
    semantic_rank = {hit.chunk_id: rank for rank, hit in enumerate(semantic, start=1)}
    assert len(hybrid) == 5
    assert hybrid[0].article_id == "fiktivni-zakon:cl-4"
    for hit in hybrid:
        expected = sum(
            1 / (RRF_K + ranks[hit.chunk_id])
            for ranks in (lexical_rank, semantic_rank)
            if hit.chunk_id in ranks
        )
        assert hit.score == pytest.approx(expected)
    assert [hit.score for hit in hybrid] == sorted((hit.score for hit in hybrid), reverse=True)


async def test_hybrid_search_fuses_full_depth_rankings_at_every_limit(
    indexed: AsyncEngine,
) -> None:
    question = "Ko vodi registar i nadzor?"
    async with indexed.connect() as connection:
        deepest = await search_hybrid(connection, question, query(question), FAKE_MODEL, limit=100)
        for limit in range(1, len(deepest) + 1):
            hits = await search_hybrid(
                connection, question, query(question), FAKE_MODEL, limit=limit
            )
            assert hits == deepest[:limit]


async def test_evaluation_retrievers_rank_articles_of_their_search(indexed: AsyncEngine) -> None:
    question = "Ko vodi registar?"
    embedder = FakeEmbedder()
    async with indexed.connect() as connection:
        semantic = await search_semantic(connection, query(question), FAKE_MODEL, limit=100)
        hybrid = await search_hybrid(connection, question, query(question), FAKE_MODEL, limit=100)
        ranked = {
            name: await build_retriever(name, embedder)(connection, question, None)
            for name in ("semantic", "hybrid")
        }

    assert ranked == {
        "semantic": distinct_articles(hit.article_id for hit in semantic),
        "hybrid": distinct_articles(hit.article_id for hit in hybrid),
    }
    assert ranked["semantic"] != ranked["hybrid"]
    assert embedder.queries == [question, question]


@pytest.fixture
def fake_model_registered(monkeypatch: pytest.MonkeyPatch, migrated_database_url: str) -> str:
    monkeypatch.setitem(MODELS, FAKE_MODEL.name, FAKE_MODEL)
    monkeypatch.setenv("LEXBH_DATABASE_URL", migrated_database_url)
    return migrated_database_url


def fake_loader(model: EmbeddingModel) -> FakeEmbedder:
    return FakeEmbedder(model)


async def test_index_command_embeds_then_skips(
    engine: AsyncEngine, fake_model_registered: str, capsys: pytest.CaptureFixture[str]
) -> None:
    total = await chunk_count(engine)
    args = ["--model", FAKE_MODEL.name, "--batch-size", "1000"]

    assert await asyncio.to_thread(index_main, args, loader=fake_loader) == 0
    assert await asyncio.to_thread(index_main, args, loader=fake_loader) == 0
    assert await asyncio.to_thread(index_main, [*args, "--rebuild"], loader=fake_loader) == 0

    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        f"fiktivni-model: embedded {total} chunks, 0 were already current",
        f"fiktivni-model: embedded 0 chunks, {total} were already current",
        f"fiktivni-model: embedded {total} chunks, 0 were already current",
    ]
    assert captured.err.splitlines() == [f"embedded {total} of {total} chunks"] * 2


async def test_index_command_points_to_rebuild_after_a_revision_change(
    indexed: AsyncEngine,
    fake_model_registered: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setitem(MODELS, FAKE_MODEL.name, dataclasses.replace(FAKE_MODEL, revision="2" * 40))

    assert (
        await asyncio.to_thread(index_main, ["--model", FAKE_MODEL.name], loader=fake_loader) == 2
    )

    error = capsys.readouterr().err
    assert error.startswith("error: stored vectors of fiktivni-model come from ")
    assert error.endswith("; use --rebuild to replace them\n")


async def test_index_command_reports_chunks_that_changed(
    engine: AsyncEngine, fake_model_registered: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def changing(model: EmbeddingModel) -> FakeEmbedder:
        return ChangingEmbedder(fake_model_registered)

    code = await asyncio.to_thread(index_main, ["--model", FAKE_MODEL.name], loader=changing)

    assert code == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        "1 chunks changed while they were embedded; run again"
    )


async def test_search_command_modes(
    indexed: AsyncEngine, fake_model_registered: str, capsys: pytest.CaptureFixture[str]
) -> None:
    question = "Ko vodi registar?"
    async with indexed.connect() as connection:
        expected = {
            "semantic": await search_semantic(connection, query(question), FAKE_MODEL, limit=1),
            "hybrid": await search_hybrid(
                connection, question, query(question), FAKE_MODEL, limit=1
            ),
        }

    for mode, (hit,) in expected.items():
        args = [question, "--mode", mode, "--model", FAKE_MODEL.name, "--limit", "1"]
        assert await asyncio.to_thread(search_main, args, loader=fake_loader) == 0
        first_line = capsys.readouterr().out.splitlines()[0]
        assert ", Član 4  " in first_line
        assert first_line.endswith(f"[score {hit.score:.4f}]")


async def test_search_command_needs_vectors(
    engine: AsyncEngine, fake_model_registered: str, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["registar", "--mode", "semantic", "--model", FAKE_MODEL.name]

    assert await asyncio.to_thread(search_main, args, loader=fake_loader) == 2

    assert capsys.readouterr().err == (
        "error: no vectors from fiktivni-model are stored; "
        "run python -m lexbh.embeddings.cli --model fiktivni-model\n"
    )


async def test_evaluation_command_measures_semantic_retrieval(
    indexed: AsyncEngine,
    fake_model_registered: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report_path = tmp_path / "report.json"
    args = [
        str(FICTIONAL_DATASET),
        "--retriever",
        "hybrid",
        "--model",
        FAKE_MODEL.name,
        "--report",
        str(report_path),
    ]
    embedders: list[FakeEmbedder] = []

    def recording(model: EmbeddingModel) -> FakeEmbedder:
        embedders.append(FakeEmbedder(model))
        return embedders[-1]

    assert await asyncio.to_thread(evaluation_main, args, loader=recording) == 0

    assert capsys.readouterr().out.startswith("hybrid (fiktivni-model) retrieval, 4 cases\n")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert (report["retriever"], report["model"]) == ("hybrid", "fiktivni-model")
    assert [len(embedder.queries) for embedder in embedders] == [4]
    cases = {case["id"]: case for case in report["cases"]}
    assert cases["ko-vodi-registar"]["first_relevant_rank"] == 1


async def test_evaluation_command_needs_vectors(
    engine: AsyncEngine, fake_model_registered: str, capsys: pytest.CaptureFixture[str]
) -> None:
    loads: list[EmbeddingModel] = []

    def recording(model: EmbeddingModel) -> FakeEmbedder:
        loads.append(model)
        return FakeEmbedder(model)

    args = [str(FICTIONAL_DATASET), "--retriever", "semantic", "--model", FAKE_MODEL.name]

    assert await asyncio.to_thread(evaluation_main, args, loader=recording) == 2

    assert capsys.readouterr().err.startswith("error: no vectors from fiktivni-model are stored")
    assert loads == []


async def test_semantic_search_reads_only_the_vectors_of_its_model(indexed: AsyncEngine) -> None:
    other = dataclasses.replace(FAKE_MODEL, name="drugi-fiktivni-model")
    await index_chunks(indexed, FakeEmbedder(other))

    async with indexed.connect() as connection:
        hits = await search_semantic(connection, query("x"), FAKE_MODEL, limit=100)

    assert len(hits) == await chunk_count(indexed)
    assert len({hit.chunk_id for hit in hits}) == len(hits)
