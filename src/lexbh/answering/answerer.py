"""Answer a question by quoting the stored articles closest to it in meaning.

No language model writes the answer. Each answer is the full text of one or more articles, and
every quote is compared with the source text of its law before it is returned. An answer can
therefore quote the wrong article, but it can never contain words that are not in the law. A
question without a close enough article gets no answer.
"""

import asyncio
import math
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from lexbh.cli_support import EmbedderLoader, load_embedder
from lexbh.embeddings.embedder import Embedder, LocalEmbedder
from lexbh.embeddings.models import DEFAULT_MODEL, MODELS
from lexbh.embeddings.store import require_current_vectors
from lexbh.ingestion.models import Jurisdiction
from lexbh.retrieval.lexical import MAX_LIMIT
from lexbh.retrieval.places import applicable_jurisdictions
from lexbh.retrieval.semantic import search_semantic

MAX_CITATIONS = 3

MIN_SCORES = {"bge-m3": 0.57}
"""Lowest cosine similarity that counts as an answer, per embedding model.

Scores of different models are not comparable, so a model without a measured value cannot answer
questions. Measure a value with ``python -m lexbh.evaluation.answers``.
"""


class CitationError(RuntimeError):
    """Raised when a quote is not exactly what the source text of its law says."""


@dataclass(frozen=True, slots=True)
class Citation:
    """A quoted article. ``start`` and ``end`` are offsets into the law text.

    ``article_occurrence`` is above 1 for a later article of the law with the same number.
    """

    law_id: str
    law_title: str
    jurisdiction: Jurisdiction
    gazette_citation: str | None
    source_url: str | None
    official: bool
    article_id: str
    article_label: str
    article_occurrence: int
    article_title: str | None
    quote: str
    start: int
    end: int
    score: float


@dataclass(frozen=True, slots=True)
class Answer:
    """The quoted articles, best first. Without any, the question has no answer."""

    citations: tuple[Citation, ...]


_ARTICLES = text(
    """
    SELECT a.id, a.law_id, l.title AS law_title, l.jurisdiction, l.gazette_citation,
           l.source_url, l.official, a.label, a.occurrence, a.title, a.text,
           a.start_offset, a.end_offset,
           substr(l.source_text, a.start_offset + 1, a.end_offset - a.start_offset) AS source
    FROM articles a
    JOIN laws l ON l.id = a.law_id
    WHERE a.id = ANY(CAST(:ids AS text[]))
    """
)


async def cite(
    connection: AsyncConnection, scored: Sequence[tuple[str, float]]
) -> tuple[Citation, ...]:
    """Quote the articles, in the given order, after checking each quote against its law."""
    rows = await connection.execute(_ARTICLES, {"ids": [article_id for article_id, _ in scored]})
    found = {row.id: row for row in rows}
    citations = []
    for article_id, score in scored:
        row = found.get(article_id)
        if row is None:
            raise CitationError(f"article {article_id} is not stored")
        if not row.text.strip() or row.text != row.source:
            raise CitationError(f"the text of article {article_id} differs from its law")
        citations.append(
            Citation(
                law_id=row.law_id,
                law_title=row.law_title,
                jurisdiction=Jurisdiction(row.jurisdiction),
                gazette_citation=row.gazette_citation,
                source_url=row.source_url,
                official=row.official,
                article_id=row.id,
                article_label=row.label,
                article_occurrence=row.occurrence,
                article_title=row.title,
                quote=row.text,
                start=row.start_offset,
                end=row.end_offset,
                score=score,
            )
        )
    return tuple(citations)


class Answerer:
    """Answers questions with one embedding model."""

    def __init__(self, embedder: Embedder, min_score: float) -> None:
        if not math.isfinite(min_score):
            raise ValueError("min_score must be a finite number")
        self._embedder = embedder
        self._min_score = min_score
        self._lock = asyncio.Lock()

    async def answer(
        self, engine: AsyncEngine, question: str, place: Jurisdiction | None = None
    ) -> Answer:
        """Return verified quotes. Raise if some stored text has no current vector.

        ``place`` limits the search to the laws that apply there.
        """
        # One question at a time: parallel runs of the model compete for the same CPU cores.
        async with self._lock:
            (vector,) = await asyncio.to_thread(self._embedder.embed_queries, [question])
        async with engine.connect() as connection:
            # The search and the quotes must see the same version of every law.
            await connection.execution_options(isolation_level="REPEATABLE READ")
            await require_current_vectors(connection, self._embedder.model)
            hits = await search_semantic(
                connection,
                vector,
                self._embedder.model,
                limit=MAX_LIMIT,
                jurisdictions=applicable_jurisdictions(place),
            )
            scores: dict[str, float] = {}
            for hit in hits:
                if hit.score >= self._min_score:
                    scores.setdefault(hit.article_id, hit.score)
            return Answer(await cite(connection, list(scores.items())[:MAX_CITATIONS]))


def load_answerer(loader: EmbedderLoader = LocalEmbedder) -> Answerer:
    """Load the default embedding model. This blocks for several seconds."""
    return Answerer(load_embedder(loader, MODELS[DEFAULT_MODEL]), MIN_SCORES[DEFAULT_MODEL])
