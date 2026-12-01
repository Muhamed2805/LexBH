"""Parse a local law file and store it in the database.

The law is refused when the parser reports an error-severity diagnostic or unassigned text, or
when PDF pages need review, because its citations could then point at the wrong text.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import NoReturn, TextIO

from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.config import Settings
from lexbh.ingestion.models import Jurisdiction, ParseResult
from lexbh.ingestion.source import DEFAULT_ENCODING, LawSourceError, build_metadata, read_law
from lexbh.storage import (
    LawNotStorableError,
    StorageIntegrityError,
    StoreOutcome,
    storage_problems,
    store_law,
)

_EXIT_STORED = 0
_EXIT_REFUSED = 1
_EXIT_FAILURE = 2

_UNDEFINED_TABLE = "42P01"


class _LoadError(Exception):
    """A failure that ends the run with exit code 2."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _LoadError(message)


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an ISO date (YYYY-MM-DD): {value!r}") from None


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="python -m lexbh.ingestion.load",
        description=(
            "Parse a law file (text or .pdf) and store it in the database, replacing any "
            "earlier version of the same law. Run the migrations first."
        ),
        allow_abbrev=False,
    )
    parser.add_argument("path", type=Path, help="text or .pdf file to store")
    parser.add_argument("--law-id", required=True, help="lowercase slug of the law")
    parser.add_argument("--title", required=True, help="official title of the law")
    parser.add_argument(
        "--jurisdiction",
        required=True,
        choices=[jurisdiction.value for jurisdiction in Jurisdiction],
        help="jurisdiction of the law",
    )
    parser.add_argument("--gazette-citation", help="official gazette citation of the text")
    parser.add_argument("--published-on", type=_iso_date, help="publication date, YYYY-MM-DD")
    parser.add_argument("--effective-from", type=_iso_date, help="effective date, YYYY-MM-DD")
    parser.add_argument(
        "--encoding",
        help=f"Python codec name for text files (default: {DEFAULT_ENCODING}); not for PDFs",
    )
    return parser


def _write(stream: TextIO, text: str) -> None:
    """Write text, escaping every character that the stream cannot encode."""
    encoding = stream.encoding or "utf-8"
    stream.write(text.encode(encoding, "backslashreplace").decode(encoding))


def _summary(result: ParseResult) -> str:
    law = result.law
    paragraphs = [paragraph for article in law.articles for paragraph in article.paragraphs]
    points = sum(len(paragraph.points) for paragraph in paragraphs)
    return (
        f"{len(law.articles)} articles, {len(paragraphs)} paragraphs, {points} points, "
        f"{len(law.structure_headings)} structure headings, "
        f"{len(result.diagnostics)} diagnostics"
    )


def _database_problem(error: SQLAlchemyError) -> str:
    """Name the failure without echoing driver messages, which can contain credentials."""
    if isinstance(error, DBAPIError) and getattr(error.orig, "sqlstate", None) == _UNDEFINED_TABLE:
        return "the law tables do not exist; run alembic upgrade head first"
    cause = error.orig if isinstance(error, DBAPIError) else error
    return f"database error ({type(cause).__name__})"


async def _store(engine: AsyncEngine, result: ParseResult) -> StoreOutcome:
    try:
        return await store_law(engine, result)
    finally:
        await engine.dispose()


def _load(args: argparse.Namespace) -> int:
    try:
        metadata = build_metadata(
            args.law_id,
            args.title,
            args.jurisdiction,
            gazette_citation=args.gazette_citation,
            published_on=args.published_on,
            effective_from=args.effective_from,
        )
        source = read_law(args.path, metadata, args.encoding)
    except LawSourceError as error:
        raise _LoadError(str(error)) from error

    result = source.result
    problems = storage_problems(result)
    if source.needs_review:
        problems.append("PDF pages need review; run python -m lexbh.ingestion.cli for details")
    if problems:
        _write(sys.stderr, f"refused {metadata.law_id}: {'; '.join(problems)}\n")
        return _EXIT_REFUSED

    try:
        database_url = Settings().database_url.get_secret_value()
    except ValidationError:
        raise _LoadError("LEXBH_DATABASE_URL is missing or invalid") from None
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        outcome = asyncio.run(_store(engine, result))
    except LawNotStorableError as error:
        _write(sys.stderr, f"refused {error}\n")
        return _EXIT_REFUSED
    except StorageIntegrityError as error:
        raise _LoadError(f"nothing stored: {error}") from error
    except SQLAlchemyError as error:
        raise _LoadError(f"nothing stored: {_database_problem(error)}") from error
    except OSError as error:
        raise _LoadError(
            f"nothing stored: cannot reach the database ({type(error).__name__})"
        ) from None

    _write(sys.stdout, f"{outcome.value} {metadata.law_id}: {_summary(result)}\n")
    return _EXIT_STORED


def main(argv: Sequence[str] | None = None) -> int:
    """Run the load and return the process exit code."""
    try:
        return _load(_build_parser().parse_args(argv))
    except _LoadError as error:
        _write(sys.stderr, f"error: {' '.join(str(error).split())}\n")
        return _EXIT_FAILURE
    except SystemExit:  # Raised by argparse only after it has printed --help.
        return _EXIT_STORED


if __name__ == "__main__":
    raise SystemExit(main())
