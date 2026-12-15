"""Store parsed laws in PostgreSQL.

A law is replaced as a whole, in one transaction, and its spans are checked against its source
text before the transaction commits. Storing the same parse result again changes nothing.
"""

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import Table, bindparam, delete, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from lexbh.ingestion.chunking import chunk_law
from lexbh.ingestion.models import Article, DiagnosticCode, DiagnosticSeverity, ParseResult
from lexbh.storage.schema import (
    article_paragraphs,
    article_points,
    article_structure,
    articles,
    chunks,
    law_diagnostics,
    laws,
    structure_headings,
)

Row = dict[str, Any]


class LawNotStorableError(ValueError):
    """Raised when a parse result has problems that would make its citations wrong."""

    def __init__(self, law_id: str, problems: list[str]) -> None:
        super().__init__(f"{law_id} cannot be stored: {'; '.join(problems)}")
        self.problems = problems


class StorageIntegrityError(RuntimeError):
    """Raised when stored spans do not match the stored source text. Nothing is committed."""


class StoreOutcome(StrEnum):
    CREATED = "created"
    REPLACED = "replaced"
    UNCHANGED = "unchanged"


@dataclass(frozen=True, slots=True)
class LawRows:
    """The rows of one law, in insertion order."""

    law: Row
    headings: list[Row]
    articles: list[Row]
    structure: list[Row]
    paragraphs: list[Row]
    points: list[Row]
    chunks: list[Row]
    diagnostics: list[Row]


def _number(article: Article) -> str:
    return f"{article.number}{article.suffix or ''}"


def storage_problems(
    result: ParseResult, accepted_repeats: frozenset[str] = frozenset()
) -> list[str]:
    """Describe what keeps a parse result out of the database. An empty list means none.

    ``accepted_repeats`` holds the numbers of articles, such as ``178`` or ``271a``, that someone
    has checked: the law itself prints them more than once.
    """
    problems: list[str] = []
    counts = Counter(_number(article) for article in result.law.articles)
    repeated = {number for number, count in counts.items() if count > 1}
    errors = [item for item in result.diagnostics if item.severity is DiagnosticSeverity.ERROR]
    if repeated <= accepted_repeats:
        errors = [item for item in errors if item.code is not DiagnosticCode.DUPLICATE_ARTICLE]
    for number in sorted(accepted_repeats - repeated):
        problems.append(f"article {number} is not repeated")
    if errors:
        codes = sorted({item.code.value for item in errors})
        problems.append(f"{len(errors)} error-severity diagnostics ({', '.join(codes)})")
    if result.law.unassigned:
        problems.append(f"{len(result.law.unassigned)} unassigned text spans")
    return problems


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _span(start: int, end: int) -> Row:
    return {"start_offset": start, "end_offset": end}


def law_rows(result: ParseResult) -> LawRows:
    """Turn a parse result into rows. Performs no I/O."""
    law = result.law
    metadata = law.metadata
    law_id = metadata.law_id

    heading_positions = {
        (heading.start, heading.end): position
        for position, heading in enumerate(law.structure_headings)
    }
    headings = [
        {
            "law_id": law_id,
            "position": position,
            "kind": heading.kind.value,
            "label": heading.label,
            "title": heading.title,
            **_span(heading.start, heading.end),
        }
        for position, heading in enumerate(law.structure_headings)
    ]

    occurrences: Counter[str] = Counter()
    article_rows: list[Row] = []
    structure: list[Row] = []
    paragraphs: list[Row] = []
    points: list[Row] = []
    for position, article in enumerate(law.articles):
        occurrences[_number(article)] += 1
        article_rows.append(
            {
                "id": article.id,
                "law_id": law_id,
                "position": position,
                "number": article.number,
                "suffix": article.suffix,
                "occurrence": occurrences[_number(article)],
                "label": article.label,
                "title": article.title,
                "text": article.text,
                **_span(article.start, article.end),
            }
        )
        structure.extend(
            {
                "article_id": article.id,
                "depth": depth,
                "law_id": law_id,
                "heading_position": heading_positions[(heading.start, heading.end)],
            }
            for depth, heading in enumerate(article.structure_path)
        )
        for paragraph_position, paragraph in enumerate(article.paragraphs):
            paragraphs.append(
                {
                    "id": paragraph.id,
                    "article_id": article.id,
                    "position": paragraph_position,
                    "number": paragraph.number,
                    "text": paragraph.text,
                    **_span(paragraph.start, paragraph.end),
                }
            )
            points.extend(
                {
                    "id": point.id,
                    "paragraph_id": paragraph.id,
                    "position": point_position,
                    "kind": point.kind.value,
                    "label": point.label,
                    "text": point.text,
                    **_span(point.start, point.end),
                }
                for point_position, point in enumerate(paragraph.points)
            )

    chunk_rows = [
        {
            "id": chunk.id,
            "law_id": law_id,
            "article_id": chunk.article_id,
            "position": position,
            "ordinal": chunk.ordinal,
            "context": chunk.context,
            "text": chunk.text,
            **_span(chunk.start, chunk.end),
        }
        for position, chunk in enumerate(chunk_law(law))
    ]

    diagnostics = [
        {
            "law_id": law_id,
            "position": position,
            "code": item.code.value,
            "severity": item.severity.value,
            "message": item.message,
            "line": item.line,
            "source_offset": item.offset,
        }
        for position, item in enumerate(result.diagnostics)
    ]

    law_row: Row = {
        "id": law_id,
        "title": metadata.title,
        "jurisdiction": metadata.jurisdiction.value,
        "gazette_citation": metadata.gazette_citation,
        "published_on": metadata.published_on,
        "effective_from": metadata.effective_from,
        "source_url": metadata.source_url,
        "official": metadata.official,
        "source_text": law.source_text,
        "source_sha256": _sha256(law.source_text),
        "preamble": law.preamble,
        "preamble_end": law.preamble_end,
        "closing_text": law.closing_text,
        "closing_start": law.closing_start,
    }
    rows = LawRows(
        law=law_row,
        headings=headings,
        articles=article_rows,
        structure=structure,
        paragraphs=paragraphs,
        points=points,
        chunks=chunk_rows,
        diagnostics=diagnostics,
    )
    # Hash every row, so that a change in parsing or chunking replaces the stored law.
    law_row["content_sha256"] = _sha256(json.dumps(asdict(rows), sort_keys=True, default=str))
    return rows


async def store_law(
    engine: AsyncEngine, result: ParseResult, accepted_repeats: frozenset[str] = frozenset()
) -> StoreOutcome:
    """Store a parse result, replacing any earlier version of the same law."""
    law_id = result.law.metadata.law_id
    problems = storage_problems(result, accepted_repeats)
    if problems:
        raise LawNotStorableError(law_id, problems)
    rows = law_rows(result)

    async with engine.begin() as connection:
        # Serialize concurrent loads of one law, including its first load.
        await connection.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(law_id, 0)))
        )
        stored_hash = (
            await connection.execute(select(laws.c.content_sha256).where(laws.c.id == law_id))
        ).scalar_one_or_none()
        if stored_hash == rows.law["content_sha256"]:
            return StoreOutcome.UNCHANGED
        if stored_hash is not None:
            await connection.execute(delete(laws).where(laws.c.id == law_id))

        await connection.execute(insert(laws), [rows.law])
        for table, table_rows in (
            (structure_headings, rows.headings),
            (articles, rows.articles),
            (article_structure, rows.structure),
            (article_paragraphs, rows.paragraphs),
            (article_points, rows.points),
            (chunks, rows.chunks),
            (law_diagnostics, rows.diagnostics),
        ):
            await _insert(connection, table, table_rows)
        await _verify_spans(connection, law_id)

    return StoreOutcome.CREATED if stored_hash is None else StoreOutcome.REPLACED


async def _insert(connection: AsyncConnection, table: Table, rows: list[Row]) -> None:
    if rows:
        await connection.execute(insert(table), rows)


# Each query returns the id of the first element whose stored text disagrees with the span of
# the source text that it claims, or that lies outside the element that contains it. The text
# of a paragraph or point ends its span; a heading's span contains its label.
# Offsets are 0-based and PostgreSQL substr() is 1-based; both count characters.
_SPAN_CHECKS = {
    "article": """
        SELECT a.id FROM articles a JOIN laws l ON l.id = a.law_id
        WHERE l.id = :law_id
          AND (a.end_offset > char_length(l.source_text)
               OR substr(l.source_text, a.start_offset + 1, a.end_offset - a.start_offset)
                  <> a.text)
        LIMIT 1
    """,
    "paragraph": """
        SELECT p.id FROM article_paragraphs p
        JOIN articles a ON a.id = p.article_id JOIN laws l ON l.id = a.law_id
        WHERE l.id = :law_id
          AND (p.start_offset < a.start_offset OR p.end_offset > a.end_offset
               OR right(substr(l.source_text, p.start_offset + 1, p.end_offset - p.start_offset),
                        char_length(p.text)) <> p.text)
        LIMIT 1
    """,
    "point": """
        SELECT t.id FROM article_points t
        JOIN article_paragraphs p ON p.id = t.paragraph_id
        JOIN articles a ON a.id = p.article_id JOIN laws l ON l.id = a.law_id
        WHERE l.id = :law_id
          AND (t.start_offset < p.start_offset OR t.end_offset > p.end_offset
               OR right(substr(l.source_text, t.start_offset + 1, t.end_offset - t.start_offset),
                        char_length(t.text)) <> t.text)
        LIMIT 1
    """,
    "chunk": """
        SELECT k.id FROM chunks k
        JOIN articles a ON a.id = k.article_id JOIN laws l ON l.id = a.law_id
        WHERE l.id = :law_id
          AND (k.law_id <> a.law_id
               OR k.start_offset < a.start_offset OR k.end_offset > a.end_offset
               OR substr(l.source_text, k.start_offset + 1, k.end_offset - k.start_offset)
                  <> k.text)
        LIMIT 1
    """,
    "structure heading": """
        SELECT h.position::text FROM structure_headings h JOIN laws l ON l.id = h.law_id
        WHERE l.id = :law_id
          AND (h.end_offset > char_length(l.source_text)
               OR strpos(substr(l.source_text, h.start_offset + 1, h.end_offset - h.start_offset),
                         h.label) = 0)
        LIMIT 1
    """,
}


async def _verify_spans(connection: AsyncConnection, law_id: str) -> None:
    for element, query in _SPAN_CHECKS.items():
        statement = text(query).bindparams(bindparam("law_id"))
        mismatch = (await connection.execute(statement, {"law_id": law_id})).scalar()
        if mismatch is not None:
            raise StorageIntegrityError(
                f"{element} {mismatch} of {law_id} does not match its span of the source text"
            )
