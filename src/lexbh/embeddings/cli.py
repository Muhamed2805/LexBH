"""Embed the stored chunks with an embedding model, so that semantic search can find them."""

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
    EmbedderLoader,
    EmbedderLoadError,
    database_problem,
    database_url,
    load_embedder,
    one_line,
    write,
)
from lexbh.embeddings.embedder import Embedder, EmbeddingError, LocalEmbedder
from lexbh.embeddings.models import DEFAULT_MODEL, MODELS
from lexbh.embeddings.store import (
    EmbeddingModelMismatchError,
    IndexOutcome,
    delete_model,
    index_chunks,
)

_EXIT_DONE = 0
_EXIT_INCOMPLETE = 1
_EXIT_FAILURE = 2

_DEFAULT_BATCH_SIZE = 32
_MAX_BATCH_SIZE = 1024


class _IndexError(Exception):
    """A failure that ends the run with exit code 2."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _IndexError(message)


def _batch_size(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if not 1 <= number <= _MAX_BATCH_SIZE:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {_MAX_BATCH_SIZE}")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="python -m lexbh.embeddings.cli",
        description=(
            "Embed every stored chunk that has no current vector from the model. "
            "Chunks that already have one are skipped."
        ),
        allow_abbrev=False,
    )
    parser.add_argument(
        "--model",
        choices=sorted(MODELS),
        default=DEFAULT_MODEL,
        help=f"embedding model (default: {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--batch-size",
        type=_batch_size,
        default=_DEFAULT_BATCH_SIZE,
        help=f"chunks embedded and written together (default: {_DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="delete the model's stored vectors first, for example after a revision change",
    )
    return parser


def _report_progress(done: int, total: int) -> None:
    write(sys.stderr, f"embedded {done} of {total} chunks\n")


async def _index(url: str, embedder: Embedder, args: argparse.Namespace) -> IndexOutcome:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        if args.rebuild:
            await delete_model(engine, embedder.model)
        return await index_chunks(
            engine, embedder, batch_size=args.batch_size, progress=_report_progress
        )
    finally:
        await engine.dispose()


def _run(args: argparse.Namespace, loader: EmbedderLoader) -> int:
    model = MODELS[args.model]
    try:
        url = database_url()
        embedder = load_embedder(loader, model)
    except (DatabaseUrlError, EmbedderLoadError) as error:
        raise _IndexError(str(error)) from None
    try:
        outcome = asyncio.run(_index(url, embedder, args))
    except EmbeddingModelMismatchError as error:
        raise _IndexError(f"{error}; use --rebuild to replace them") from None
    except EmbeddingError as error:
        raise _IndexError(str(error)) from None
    except SQLAlchemyError as error:
        raise _IndexError(database_problem(error)) from error
    except OSError as error:
        raise _IndexError(f"cannot reach the database ({type(error).__name__})") from None

    write(
        sys.stdout,
        f"{model.name}: embedded {outcome.embedded} chunks, "
        f"{outcome.already_current} were already current\n",
    )
    if outcome.still_missing:
        write(
            sys.stdout,
            f"{outcome.still_missing} chunks changed while they were embedded; run again\n",
        )
        return _EXIT_INCOMPLETE
    return _EXIT_DONE


def main(argv: Sequence[str] | None = None, *, loader: EmbedderLoader = LocalEmbedder) -> int:
    """Run the indexing and return the process exit code."""
    try:
        return _run(_build_parser().parse_args(argv), loader)
    except _IndexError as error:
        write(sys.stderr, f"error: {one_line(str(error))}\n")
        return _EXIT_FAILURE
    except SystemExit:  # Raised by argparse only after it has printed --help.
        return _EXIT_DONE


if __name__ == "__main__":
    raise SystemExit(main())
