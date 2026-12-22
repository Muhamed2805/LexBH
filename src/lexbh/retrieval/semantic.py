"""Search stored chunks by the meaning of a question, and fuse it with full-text search.

Semantic search ranks chunks by the cosine similarity of their vectors to the question vector.
The search is exact, which is fast enough for the laws stored so far; an approximate index can
be added per model when that changes. Hybrid search fuses the full-text and the semantic
ranking with reciprocal rank fusion, which needs no tuning of score scales.
"""

import dataclasses
from collections.abc import Sequence

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncConnection

from lexbh.embeddings.models import EmbeddingModel
from lexbh.embeddings.store import vector_literal
from lexbh.ingestion.models import Jurisdiction
from lexbh.retrieval.lexical import DEFAULT_LIMIT, MAX_LIMIT, SearchHit, search_lexical

RRF_K = 60
"""The usual constant of reciprocal rank fusion. It damps the weight of the very first ranks."""

_SEARCH = text(
    """
    SELECT k.id AS chunk_id, k.law_id, l.title AS law_title, k.article_id,
           a.label AS article_label, a.title AS article_title, k.context, k.text,
           k.start_offset, k.end_offset,
           1 - (e.embedding <=> q.vector) AS score
    FROM chunk_embeddings e
    JOIN chunks k ON k.id = e.chunk_id
    JOIN articles a ON a.id = k.article_id
    JOIN laws l ON l.id = k.law_id
    CROSS JOIN (SELECT CAST(CAST(:embedding AS text) AS vector) AS vector) q
    WHERE e.model = :model
      AND (CAST(:law_ids AS text[]) IS NULL OR k.law_id = ANY(CAST(:law_ids AS text[])))
      AND (CAST(:jurisdictions AS text[]) IS NULL
           OR l.jurisdiction = ANY(CAST(:jurisdictions AS text[])))
    ORDER BY e.embedding <=> q.vector, k.law_id, k.position
    LIMIT :limit
    """
).bindparams(bindparam("law_ids", value=None), bindparam("jurisdictions", value=None))


def _check_limit(limit: int) -> None:
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")


async def search_semantic(
    connection: AsyncConnection,
    query_vector: Sequence[float],
    model: EmbeddingModel,
    *,
    limit: int = DEFAULT_LIMIT,
    law_ids: Sequence[str] | None = None,
    jurisdictions: Sequence[Jurisdiction] | None = None,
) -> list[SearchHit]:
    """Return the chunks whose vectors from ``model`` are closest to the question vector."""
    _check_limit(limit)
    if len(query_vector) != model.dimensions:
        raise ValueError(
            f"the question vector has {len(query_vector)} dimensions; "
            f"{model.name} has {model.dimensions}"
        )
    rows = await connection.execute(
        _SEARCH,
        {
            "embedding": vector_literal(query_vector),
            "model": model.name,
            "law_ids": list(law_ids) if law_ids is not None else None,
            "jurisdictions": (
                [item.value for item in jurisdictions] if jurisdictions is not None else None
            ),
            "limit": limit,
        },
    )
    return [
        SearchHit(
            chunk_id=row.chunk_id,
            law_id=row.law_id,
            law_title=row.law_title,
            article_id=row.article_id,
            article_label=row.article_label,
            article_title=row.article_title,
            context=row.context,
            text=row.text,
            start=row.start_offset,
            end=row.end_offset,
            score=float(row.score),
        )
        for row in rows
    ]


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[str]], *, k: int = RRF_K
) -> list[tuple[str, float]]:
    """Fuse rankings of ids. Each id scores the sum of 1 / (k + rank) over the rankings.

    Equal scores keep the order in which the ids first appear, ranking by ranking.
    """
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda entry: -entry[1])


async def search_hybrid(
    connection: AsyncConnection,
    question: str,
    query_vector: Sequence[float],
    model: EmbeddingModel,
    *,
    limit: int = DEFAULT_LIMIT,
    law_ids: Sequence[str] | None = None,
    jurisdictions: Sequence[Jurisdiction] | None = None,
) -> list[SearchHit]:
    """Fuse the best full-text and semantic chunks. A hit's score is its fused score."""
    _check_limit(limit)
    lexical = await search_lexical(
        connection, question, limit=MAX_LIMIT, law_ids=law_ids, jurisdictions=jurisdictions
    )
    semantic = await search_semantic(
        connection,
        query_vector,
        model,
        limit=MAX_LIMIT,
        law_ids=law_ids,
        jurisdictions=jurisdictions,
    )
    hits = {hit.chunk_id: hit for hit in (*lexical, *semantic)}
    fused = reciprocal_rank_fusion(
        [[hit.chunk_id for hit in lexical], [hit.chunk_id for hit in semantic]]
    )
    return [dataclasses.replace(hits[chunk_id], score=score) for chunk_id, score in fused[:limit]]
