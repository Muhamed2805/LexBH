"""Store chunk embeddings in PostgreSQL.

Loading a law again replaces its chunks, which deletes their embeddings, so indexing embeds
exactly the chunks that have no current vector. Each batch commits on its own, so an
interrupted run keeps its progress.
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from lexbh.embeddings.embedder import Embedder, document_text, text_sha256
from lexbh.embeddings.models import EmbeddingModel

# Must agree with document_text() and text_sha256().
_INPUT_SHA256 = "encode(sha256(convert_to(k.context || E'\\n' || k.text, 'UTF8')), 'hex')"


class EmbeddingModelMismatchError(ValueError):
    """Raised when stored vectors come from other weights than the model in use."""


@dataclass(frozen=True, slots=True)
class IndexOutcome:
    embedded: int
    already_current: int
    still_missing: int


def vector_literal(vector: Sequence[float]) -> str:
    """Write a vector as pgvector text input, such as ``[0.25,-1.0]``."""
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


_REGISTERED = text(
    "SELECT repository, revision, dimensions FROM embedding_models WHERE name = :name"
)
_REGISTER = text(
    """
    INSERT INTO embedding_models (name, repository, revision, dimensions)
    VALUES (:name, :repository, :revision, :dimensions)
    ON CONFLICT (name) DO NOTHING
    """
)


async def check_model(connection: AsyncConnection, model: EmbeddingModel) -> bool:
    """Report whether the model is registered. Raise if it was registered with other weights."""
    row = (await connection.execute(_REGISTERED, {"name": model.name})).one_or_none()
    if row is None:
        return False
    expected = (model.repository, model.revision, model.dimensions)
    if tuple(row) != expected:
        raise EmbeddingModelMismatchError(
            f"stored vectors of {model.name} come from {row.repository} at revision "
            f"{row.revision} with {row.dimensions} dimensions; rebuild them for "
            f"{model.repository} at revision {model.revision}"
        )
    return True


async def register_model(connection: AsyncConnection, model: EmbeddingModel) -> None:
    await connection.execute(
        _REGISTER,
        {
            "name": model.name,
            "repository": model.repository,
            "revision": model.revision,
            "dimensions": model.dimensions,
        },
    )
    await check_model(connection, model)


_PENDING = text(
    f"""
    SELECT k.id, k.context, k.text
    FROM chunks k
    LEFT JOIN chunk_embeddings e ON e.chunk_id = k.id AND e.model = :model
    WHERE e.chunk_id IS NULL OR e.input_sha256 <> {_INPUT_SHA256}
    ORDER BY k.law_id, k.position
    """
)
_COUNT_CHUNKS = text("SELECT count(*) FROM chunks")
_COUNT_PENDING = text(
    f"""
    SELECT count(*)
    FROM chunks k
    LEFT JOIN chunk_embeddings e ON e.chunk_id = k.id AND e.model = :model
    WHERE e.chunk_id IS NULL OR e.input_sha256 <> {_INPUT_SHA256}
    """
)
# Writes a vector only while the chunk still holds the embedded text, so that a law loaded
# again during indexing never gets vectors of its old text.
_UPSERT = text(
    f"""
    INSERT INTO chunk_embeddings (chunk_id, model, input_sha256, embedding)
    SELECT k.id, CAST(:model AS text), CAST(:input_sha256 AS text),
        CAST(CAST(:embedding AS text) AS vector)
    FROM chunks k
    WHERE k.id = :chunk_id AND {_INPUT_SHA256} = CAST(:input_sha256 AS text)
    ON CONFLICT (chunk_id, model) DO UPDATE
    SET input_sha256 = EXCLUDED.input_sha256, embedding = EXCLUDED.embedding
    """
)
_DELETE_MODEL = text("DELETE FROM embedding_models WHERE name = :name")


async def pending_chunks(connection: AsyncConnection, model: EmbeddingModel) -> int:
    """Count the chunks without a current vector from the model."""
    count: int = (await connection.execute(_COUNT_PENDING, {"model": model.name})).scalar_one()
    return count


async def delete_model(engine: AsyncEngine, model: EmbeddingModel) -> None:
    """Delete the model's registration and every vector it made."""
    async with engine.begin() as connection:
        await connection.execute(_DELETE_MODEL, {"name": model.name})


async def index_chunks(
    engine: AsyncEngine,
    embedder: Embedder,
    *,
    batch_size: int = 32,
    progress: Callable[[int, int], None] | None = None,
) -> IndexOutcome:
    """Embed every chunk that lacks a current vector from the embedder's model."""
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    model = embedder.model
    async with engine.begin() as connection:
        await register_model(connection, model)
        total: int = (await connection.execute(_COUNT_CHUNKS)).scalar_one()
        pending = (await connection.execute(_PENDING, {"model": model.name})).all()

    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        inputs = [document_text(row.context, row.text) for row in batch]
        vectors = await asyncio.to_thread(embedder.embed_documents, inputs)
        rows = [
            {
                "chunk_id": row.id,
                "model": model.name,
                "input_sha256": text_sha256(value),
                "embedding": vector_literal(vector),
            }
            for row, value, vector in zip(batch, inputs, vectors, strict=True)
        ]
        async with engine.begin() as connection:
            await connection.execute(_UPSERT, rows)
        if progress is not None:
            progress(start + len(batch), len(pending))

    async with engine.connect() as connection:
        missing = await pending_chunks(connection, model)
    return IndexOutcome(
        embedded=len(pending), already_current=total - len(pending), still_missing=missing
    )


class EmbeddingsNotReadyError(RuntimeError):
    """Raised when a search would miss chunks that have no current vector from the model."""


def index_command(model: EmbeddingModel) -> str:
    return f"python -m lexbh.embeddings.cli --model {model.name}"


async def require_current_vectors(connection: AsyncConnection, model: EmbeddingModel) -> None:
    """Raise unless every stored chunk has a current vector from the model's exact weights."""
    if not await check_model(connection, model):
        raise EmbeddingsNotReadyError(
            f"no vectors from {model.name} are stored; run {index_command(model)}"
        )
    missing = await pending_chunks(connection, model)
    if missing:
        raise EmbeddingsNotReadyError(
            f"{missing} chunks have no current vector from {model.name}; run {index_command(model)}"
        )
