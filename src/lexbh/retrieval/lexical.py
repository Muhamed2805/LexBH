"""Full-text search over stored chunks.

PostgreSQL has no Bosnian, Croatian, or Serbian dictionary, so search uses the ``simple``
configuration on text folded by ``lexbh_fold`` (Cyrillic to Latin, no diacritics, lowercase).
Words of a question are matched by prefix to cover inflection ("žalba", "žalbe", "žalbom"),
and any matching word counts; ranking favours chunks that match more words close together.
Words that are too common to tell chunks apart are dropped from the question.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncConnection

from lexbh.ingestion.models import Jurisdiction

# Folded forms. Besides function words, this holds words that appear in nearly every chunk of a
# law, such as "član" and "zakon", because ranking does not weigh words by their rarity.
_STOPWORD_TEXT = """
    a ako ali bi bila bile bili bilo bio biti cemu clan clana clanom clanu da do dok gdje i
    ili iz ja je jer jesu jos k ka kad kada kako kakav kakva kakve ko koga koja koje kojeg
    kojem koji kojih kojim kojima kojoj koju koliko kome li mi moze mogu na nad nakon ne
    neki nije niti o od oko on ona one oni ono ova ove ovi ovo ovaj ovog ovom pa po pod
    pri prije prema s sa sam se si smo ste sta sto su svoj ta taj te ti to tog tom u uz
    va vam vas vec za zakon zakona zakonom zakonu zbog
"""
STOPWORDS = frozenset(_STOPWORD_TEXT.split())

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_MIN_PREFIX = 4
_SUFFIX_ALLOWANCE = 2
DEFAULT_LIMIT = 10
MAX_LIMIT = 100


@dataclass(frozen=True, slots=True)
class SearchHit:
    """A chunk that matched a question. ``start`` and ``end`` are offsets into the law text."""

    chunk_id: str
    law_id: str
    law_title: str
    article_id: str
    article_label: str
    article_title: str | None
    context: str
    text: str
    start: int
    end: int
    score: float


def query_terms(folded: str) -> list[str]:
    """Turn a folded question into distinct ``tsquery`` terms, in order of appearance.

    Numbers and short words must match exactly. A longer word matches every word that starts
    with it minus its last two letters, but never with fewer than four letters.
    """
    terms: list[str] = []
    for token in _TOKEN_RE.findall(folded):
        if token in STOPWORDS:
            continue
        if token.isdigit() or len(token) <= _MIN_PREFIX:
            term = token
        else:
            term = f"{token[: max(_MIN_PREFIX, len(token) - _SUFFIX_ALLOWANCE)]}:*"
        if term not in terms:
            terms.append(term)
    return terms


_FOLD = text("SELECT public.lexbh_fold(:question)")

_SEARCH = text(
    """
    SELECT k.id AS chunk_id, k.law_id, l.title AS law_title, k.article_id,
           a.label AS article_label, a.title AS article_title, k.context, k.text,
           k.start_offset, k.end_offset,
           ts_rank_cd(k.search_vector, q.query, 1) AS score
    FROM chunks k
    JOIN articles a ON a.id = k.article_id
    JOIN laws l ON l.id = k.law_id
    CROSS JOIN (SELECT to_tsquery('simple', :tsquery) AS query) q
    WHERE k.search_vector @@ q.query
      AND (CAST(:law_ids AS text[]) IS NULL OR k.law_id = ANY(CAST(:law_ids AS text[])))
      AND (CAST(:jurisdictions AS text[]) IS NULL
           OR l.jurisdiction = ANY(CAST(:jurisdictions AS text[])))
    ORDER BY score DESC, k.law_id, k.position
    LIMIT :limit
    """
).bindparams(bindparam("law_ids", value=None), bindparam("jurisdictions", value=None))


async def search_lexical(
    connection: AsyncConnection,
    question: str,
    *,
    limit: int = DEFAULT_LIMIT,
    law_ids: Sequence[str] | None = None,
    jurisdictions: Sequence[Jurisdiction] | None = None,
) -> list[SearchHit]:
    """Return the best matching chunks, best first. A question without usable words finds none."""
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
    folded: str | None = (await connection.execute(_FOLD, {"question": question})).scalar()
    terms = query_terms(folded or "")
    if not terms:
        return []
    rows = await connection.execute(
        _SEARCH,
        {
            "tsquery": " | ".join(terms),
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
