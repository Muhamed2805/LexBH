"""Run evaluation cases against a retriever that ranks stored articles."""

from collections.abc import Awaitable, Callable, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lexbh.evaluation.dataset import EvalCase
from lexbh.evaluation.metrics import CaseResult, distinct_articles
from lexbh.retrieval.lexical import MAX_LIMIT, search_lexical

Retriever = Callable[[AsyncConnection, str], Awaitable[list[str]]]
"""Return the ids of the articles that answer a question, best first."""


async def lexical_articles(connection: AsyncConnection, question: str) -> list[str]:
    hits = await search_lexical(connection, question, limit=MAX_LIMIT)
    return distinct_articles(hit.article_id for hit in hits)


RETRIEVERS: dict[str, Retriever] = {"lexical": lexical_articles}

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
        CaseResult(case=case, ranking=tuple(await retriever(connection, case.question)))
        for case in cases
    ]
