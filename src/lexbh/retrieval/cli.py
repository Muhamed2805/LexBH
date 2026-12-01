"""Search the stored laws from the command line, to inspect what retrieval finds."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from typing import NoReturn

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.cli_support import (
    DatabaseUrlError,
    database_problem,
    database_url,
    one_line,
    write,
)
from lexbh.retrieval.lexical import DEFAULT_LIMIT, MAX_LIMIT, SearchHit, search_lexical

_EXIT_FOUND = 0
_EXIT_NOTHING = 1
_EXIT_FAILURE = 2


_EXCERPT_LENGTH = 300


class _SearchError(Exception):
    """A failure that ends the run with exit code 2."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _SearchError(message)


def _limit(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if not 1 <= number <= MAX_LIMIT:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {MAX_LIMIT}")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="python -m lexbh.retrieval.cli",
        description="Search the stored laws by their words and print the best chunks.",
        allow_abbrev=False,
    )
    parser.add_argument("question", help="question or keywords, in Latin or Cyrillic script")
    parser.add_argument(
        "--limit",
        type=_limit,
        default=DEFAULT_LIMIT,
        help=f"hits to show (default: {DEFAULT_LIMIT})",
    )
    parser.add_argument(
        "--law-id", action="append", dest="law_ids", help="search only this law; repeatable"
    )
    return parser


def _render(hits: list[SearchHit]) -> str:
    lines: list[str] = []
    for rank, hit in enumerate(hits, start=1):
        title = f" - {hit.article_title}" if hit.article_title else ""
        excerpt = one_line(hit.text)
        if len(excerpt) > _EXCERPT_LENGTH:
            excerpt = f"{excerpt[:_EXCERPT_LENGTH]}..."
        lines += [
            f"{rank}. {hit.law_title}, {hit.article_label}{title}  [score {hit.score:.4f}]",
            f"   {hit.context}",
            f"   chunk {hit.chunk_id}, characters {hit.start}-{hit.end}",
            f"   {excerpt}",
            "",
        ]
    return "\n".join(lines)


async def _search(url: str, args: argparse.Namespace) -> list[SearchHit]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return await search_lexical(
                connection, args.question, limit=args.limit, law_ids=args.law_ids
            )
    finally:
        await engine.dispose()


def _run(args: argparse.Namespace) -> int:
    try:
        url = database_url()
    except DatabaseUrlError as error:
        raise _SearchError(str(error)) from None
    try:
        hits = asyncio.run(_search(url, args))
    except SQLAlchemyError as error:
        raise _SearchError(database_problem(error)) from error
    except OSError as error:
        raise _SearchError(f"cannot reach the database ({type(error).__name__})") from None
    if not hits:
        write(sys.stdout, "no matching chunks\n")
        return _EXIT_NOTHING
    write(sys.stdout, _render(hits))
    return _EXIT_FOUND


def main(argv: Sequence[str] | None = None) -> int:
    """Run the search and return the process exit code."""
    try:
        return _run(_build_parser().parse_args(argv))
    except _SearchError as error:
        write(sys.stderr, f"error: {one_line(str(error))}\n")
        return _EXIT_FAILURE
    except SystemExit:  # Raised by argparse only after it has printed --help.
        return _EXIT_FOUND


if __name__ == "__main__":
    raise SystemExit(main())
