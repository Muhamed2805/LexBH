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
from typing import NoReturn

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.cli_support import (
    DatabaseUrlError,
    database_problem,
    database_url,
    write,
)
from lexbh.ingestion.models import Jurisdiction, ParseResult
from lexbh.ingestion.source import (
    DEFAULT_ENCODING,
    LawSourceError,
    build_metadata,
    glyph_replacement,
    read_law,
)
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
    parser.add_argument("--source-url", help="web address the file was downloaded from")
    parser.add_argument(
        "--official",
        action="store_true",
        help="the text comes from an official gazette; otherwise it is shown as unofficial",
    )
    parser.add_argument(
        "--accept-repeated-article",
        action="append",
        default=[],
        metavar="NUMBER",
        help=(
            "article number that the law itself prints more than once, such as 178 or 271a; "
            "repeatable. Check the source first"
        ),
    )
    parser.add_argument(
        "--replace-glyph",
        action="append",
        default=[],
        type=glyph_replacement,
        metavar="PAGE=TEXT",
        help=(
            "text of a glyph that a PDF page does not map to a character, read from the print; "
            "repeatable, in reading order for one page"
        ),
    )
    parser.add_argument(
        "--encoding",
        help=f"Python codec name for text files (default: {DEFAULT_ENCODING}); not for PDFs",
    )
    return parser


def _summary(result: ParseResult) -> str:
    law = result.law
    paragraphs = [paragraph for article in law.articles for paragraph in article.paragraphs]
    points = sum(len(paragraph.points) for paragraph in paragraphs)
    return (
        f"{len(law.articles)} articles, {len(paragraphs)} paragraphs, {points} points, "
        f"{len(law.structure_headings)} structure headings, "
        f"{len(result.diagnostics)} diagnostics"
    )


async def _store(
    engine: AsyncEngine, result: ParseResult, accepted: frozenset[str]
) -> StoreOutcome:
    try:
        return await store_law(engine, result, accepted)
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
            source_url=args.source_url,
            official=args.official,
        )
        source = read_law(args.path, metadata, args.encoding, args.replace_glyph)
    except LawSourceError as error:
        raise _LoadError(str(error)) from error

    result = source.result
    accepted = frozenset(args.accept_repeated_article)
    problems = storage_problems(result, accepted)
    if source.needs_review:
        problems.append("PDF pages need review; run python -m lexbh.ingestion.cli for details")
    if problems:
        write(sys.stderr, f"refused {metadata.law_id}: {'; '.join(problems)}\n")
        return _EXIT_REFUSED

    try:
        engine = create_async_engine(database_url(), poolclass=NullPool)
    except DatabaseUrlError as error:
        raise _LoadError(str(error)) from None
    try:
        outcome = asyncio.run(_store(engine, result, accepted))
    except LawNotStorableError as error:
        write(sys.stderr, f"refused {error}\n")
        return _EXIT_REFUSED
    except StorageIntegrityError as error:
        raise _LoadError(f"nothing stored: {error}") from error
    except SQLAlchemyError as error:
        raise _LoadError(f"nothing stored: {database_problem(error)}") from error
    except OSError as error:
        raise _LoadError(
            f"nothing stored: cannot reach the database ({type(error).__name__})"
        ) from None

    write(sys.stdout, f"{outcome.value} {metadata.law_id}: {_summary(result)}\n")
    return _EXIT_STORED


def main(argv: Sequence[str] | None = None) -> int:
    """Run the load and return the process exit code."""
    try:
        return _load(_build_parser().parse_args(argv))
    except _LoadError as error:
        write(sys.stderr, f"error: {' '.join(str(error).split())}\n")
        return _EXIT_FAILURE
    except SystemExit:  # Raised by argparse only after it has printed --help.
        return _EXIT_STORED


if __name__ == "__main__":
    raise SystemExit(main())
