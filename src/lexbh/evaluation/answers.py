"""Measure answers: whether they quote a right article, and whether LexBH refuses when it must."""

import argparse
import asyncio
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.answering import MIN_SCORES, Answerer, CitationError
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
from lexbh.embeddings.embedder import EmbeddingError, LocalEmbedder
from lexbh.embeddings.models import DEFAULT_MODEL, MODELS
from lexbh.embeddings.store import EmbeddingModelMismatchError, EmbeddingsNotReadyError
from lexbh.evaluation.dataset import (
    DatasetError,
    EvalCase,
    UnanswerableCase,
    load_cases,
    load_unanswerable,
)
from lexbh.evaluation.run import missing_articles

_EXIT_DONE = 0
_EXIT_FAILURE = 2


class _EvaluationError(Exception):
    """A failure that ends the run with exit code 2."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _EvaluationError(message)


@dataclass(frozen=True, slots=True)
class Outcome:
    """A question, the articles quoted for it, and its best score if it got an answer."""

    case: EvalCase | UnanswerableCase
    cited: tuple[str, ...]
    score: float | None

    @property
    def refused(self) -> bool:
        return not self.cited

    @property
    def correct(self) -> bool:
        """An answer is correct if it quotes a right article, and a refusal if none exists."""
        if isinstance(self.case, UnanswerableCase):
            return self.refused
        return any(article_id in self.case.relevant for article_id in self.cited)


def _score(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = math.nan
    if not -1 <= number <= 1:
        raise argparse.ArgumentTypeError("must be a number from -1 to 1")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="python -m lexbh.evaluation.answers",
        description=(
            "Answer the questions of both datasets and report how many answers quote a right "
            "article and how many questions without an answer are refused."
        ),
        allow_abbrev=False,
    )
    parser.add_argument("answerable", type=Path, help="questions with their right articles")
    parser.add_argument("unanswerable", type=Path, help="questions that no stored law answers")
    parser.add_argument(
        "--min-score",
        type=_score,
        default=MIN_SCORES[DEFAULT_MODEL],
        help="lowest score that counts as an answer (default: %(default)s)",
    )
    parser.add_argument("--errors", action="store_true", help="list every wrong outcome")
    return parser


async def _measure(
    url: str,
    answerable: list[EvalCase],
    unanswerable: list[UnanswerableCase],
    min_score: float,
    loader: EmbedderLoader,
) -> list[Outcome]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            missing = await missing_articles(connection, answerable)
        if missing:
            raise _EvaluationError(
                f"{len(missing)} relevant articles are not stored: {', '.join(missing)}"
            )
        embedder = await asyncio.to_thread(load_embedder, loader, MODELS[DEFAULT_MODEL])
        answerer = Answerer(embedder, min_score)
        cases: list[EvalCase | UnanswerableCase] = [*answerable, *unanswerable]
        outcomes = []
        for case in cases:
            citations = (await answerer.answer(engine, case.question, case.place)).citations
            outcomes.append(
                Outcome(
                    case=case,
                    cited=tuple(citation.article_id for citation in citations),
                    score=citations[0].score if citations else None,
                )
            )
        return outcomes
    finally:
        await engine.dispose()


def summary(outcomes: Sequence[Outcome]) -> str:
    """Summarize questions with an answer, then questions without one, overall and per tag."""
    answerable = [item for item in outcomes if isinstance(item.case, EvalCase)]
    unanswerable = [item for item in outcomes if isinstance(item.case, UnanswerableCase)]
    right = sum(item.correct for item in answerable)
    refused = sum(item.refused for item in answerable)
    lines = [
        f"questions with an answer: {len(answerable)}",
        f"  right article quoted   {right}",
        f"  only wrong articles    {len(answerable) - right - refused}",
        f"  refused                {refused}",
        f"questions without an answer: {len(unanswerable)}",
        f"  refused                {sum(item.refused for item in unanswerable)}",
    ]
    for tag in sorted({tag for item in unanswerable for tag in item.case.tags}):
        group = [item for item in unanswerable if tag in item.case.tags]
        lines.append(f"    {tag:<20} {sum(item.refused for item in group)} of {len(group)}")
    return "\n".join(lines) + "\n"


def errors(outcomes: Sequence[Outcome]) -> str:
    """List every wrong outcome with what was quoted instead."""
    lines = []
    for item in outcomes:
        if not item.correct:
            found = ", ".join(item.cited) or "refused"
            score = "" if item.score is None else f" ({item.score:.3f})"
            lines.append(f"{item.case.id}: {found}{score}\n")
    return "".join(lines)


def _run(args: argparse.Namespace, loader: EmbedderLoader) -> int:
    try:
        answerable = load_cases(args.answerable)
        unanswerable = load_unanswerable(args.unanswerable)
        outcomes = asyncio.run(
            _measure(database_url(), answerable, unanswerable, args.min_score, loader)
        )
    except (
        CitationError,
        DatabaseUrlError,
        DatasetError,
        EmbedderLoadError,
        EmbeddingError,
        EmbeddingModelMismatchError,
        EmbeddingsNotReadyError,
    ) as error:
        raise _EvaluationError(str(error)) from None
    except SQLAlchemyError as error:
        raise _EvaluationError(database_problem(error)) from error
    except OSError as error:
        raise _EvaluationError(f"cannot reach the database ({type(error).__name__})") from None
    output = f"{DEFAULT_MODEL}, minimum score {args.min_score}\n{summary(outcomes)}"
    if args.errors:
        output += f"\n{errors(outcomes)}"
    write(sys.stdout, output)
    return _EXIT_DONE


def main(argv: Sequence[str] | None = None, *, loader: EmbedderLoader = LocalEmbedder) -> int:
    """Run the measurement and return the process exit code."""
    try:
        return _run(_build_parser().parse_args(argv), loader)
    except _EvaluationError as error:
        write(sys.stderr, f"error: {one_line(str(error))}\n")
        return _EXIT_FAILURE
    except SystemExit:  # Raised by argparse only after it has printed --help.
        return _EXIT_DONE


if __name__ == "__main__":
    raise SystemExit(main())
