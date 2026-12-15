"""Run evaluation cases against a retriever that ranks stored articles."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lexbh.embeddings.embedder import Embedder
from lexbh.evaluation.dataset import EvalCase
from lexbh.evaluation.metrics import CaseResult, distinct_articles
from lexbh.ingestion.models import Jurisdiction
from lexbh.retrieval.lexical import MAX_LIMIT, SearchHit, search_lexical
from lexbh.retrieval.places import applicable_jurisdictions
from lexbh.retrieval.semantic import search_hybrid, search_semantic

Retriever = Callable[[AsyncConnection, str, Jurisdiction | None], Awaitable[list[str]]]
"""Return the ids of the articles that answer a question in a place, best first."""

RETRIEVERS = ("lexical", "semantic", "hybrid")
EMBEDDING_RETRIEVERS = frozenset({"semantic", "hybrid"})


def _articles(hits: Sequence[SearchHit]) -> list[str]:
    return distinct_articles(hit.article_id for hit in hits)


async def lexical_articles(
    connection: AsyncConnection, question: str, place: Jurisdiction | None = None
) -> list[str]:
    jurisdictions = applicable_jurisdictions(place)
    return _articles(
        await search_lexical(connection, question, limit=MAX_LIMIT, jurisdictions=jurisdictions)
    )


def build_retriever(name: str, embedder: Embedder | None = None) -> Retriever:
    """Return the named retriever. Semantic and hybrid retrieval need an embedder."""
    if name == "lexical":
        return lexical_articles
    if name not in EMBEDDING_RETRIEVERS:
        raise ValueError(f"unknown retriever {name!r}")
    if embedder is None:
        raise ValueError(f"{name} retrieval needs an embedder")
    model = embedder.model

    async def embed(question: str) -> list[float]:
        (vector,) = await asyncio.to_thread(embedder.embed_queries, [question])
        return vector

    async def semantic(
        connection: AsyncConnection, question: str, place: Jurisdiction | None = None
    ) -> list[str]:
        vector = await embed(question)
        jurisdictions = applicable_jurisdictions(place)
        return _articles(
            await search_semantic(
                connection, vector, model, limit=MAX_LIMIT, jurisdictions=jurisdictions
            )
        )

    async def hybrid(
        connection: AsyncConnection, question: str, place: Jurisdiction | None = None
    ) -> list[str]:
        vector = await embed(question)
        jurisdictions = applicable_jurisdictions(place)
        return _articles(
            await search_hybrid(
                connection, question, vector, model, limit=MAX_LIMIT, jurisdictions=jurisdictions
            )
        )

    return semantic if name == "semantic" else hybrid


_STORED = text("SELECT id FROM articles WHERE id = ANY(CAST(:ids AS text[]))")


async def missing_articles(connection: AsyncConnection, cases: Sequence[EvalCase]) -> list[str]:
    """Relevant article ids that are not stored, sorted. A stale dataset would skew results."""
    wanted = sorted({article_id for case in cases for article_id in case.relevant})
    stored: set[str] = set((await connection.execute(_STORED, {"ids": wanted})).scalars())
    return [article_id for article_id in wanted if article_id not in stored]


async def evaluate(
    connection: AsyncConnection, cases: Sequence[EvalCase], retriever: Retriever
) -> list[CaseResult]:
    return [
        CaseResult(case=case, ranking=tuple(await retriever(connection, case.question, case.place)))
        for case in cases
    ]
