"""Measure how well retrieval finds the articles that answer a set of questions."""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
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
from lexbh.embeddings.models import DEFAULT_MODEL, MODELS, EmbeddingModel
from lexbh.embeddings.store import (
    EmbeddingModelMismatchError,
    EmbeddingsNotReadyError,
    require_current_vectors,
)
from lexbh.evaluation.dataset import DatasetError, EvalCase, load_cases
from lexbh.evaluation.metrics import CaseResult, Summary, summarize_by_tag
from lexbh.evaluation.run import (
    EMBEDDING_RETRIEVERS,
    RETRIEVERS,
    build_retriever,
    evaluate,
    missing_articles,
)

_EXIT_DONE = 0
_EXIT_FAILURE = 2

DEFAULT_KS = (1, 3, 5, 10)
_MAX_K = 100
_SHOWN_ARTICLES = 3


class _EvaluationError(Exception):
    """A failure that ends the run with exit code 2."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _EvaluationError(message)


def _k(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if not 1 <= number <= _MAX_K:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {_MAX_K}")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="python -m lexbh.evaluation.cli",
        description=(
            "Run each question of a dataset against the stored laws and report how often "
            "retrieval ranks an article that answers it near the top."
        ),
        allow_abbrev=False,
    )
    parser.add_argument("dataset", type=Path, help="JSON Lines file of evaluation cases")
    parser.add_argument(
        "--retriever", choices=RETRIEVERS, default="lexical", help="retrieval to measure"
    )
    parser.add_argument(
        "--model",
        choices=sorted(MODELS),
        default=DEFAULT_MODEL,
        help=f"embedding model for semantic and hybrid retrieval (default: {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--k",
        type=_k,
        action="append",
        dest="ks",
        help=f"rank cutoff; repeatable (default: {' '.join(map(str, DEFAULT_KS))})",
    )
    parser.add_argument(
        "--misses", action="store_true", help="list the cases with no answer at the largest k"
    )
    parser.add_argument("--report", type=Path, help="also write a JSON report to this file")
    return parser


def _table(summaries: Sequence[Summary], ks: Sequence[int]) -> str:
    deepest = ks[-1]
    width = max(len("group"), *(len(summary.label) for summary in summaries))
    header = [f"{'group':<{width}}", "cases", *(f"hit@{k:<3}" for k in ks)]
    header += [f"recall@{deepest:<3}", "MRR"]
    lines = ["  ".join(header)]
    for summary in summaries:
        row = [f"{summary.label:<{width}}", f"{summary.cases:>5}"]
        row += [f"{summary.hit_at[k]:>7.3f}" for k in ks]
        row += [f"{summary.recall_at[deepest]:>10.3f}", f"{summary.mrr:.3f}"]
        lines.append("  ".join(row))
    return "\n".join(lines) + "\n"


def _misses(results: Sequence[CaseResult], k: int) -> str:
    missed = [result for result in results if not result.hit_at(k)]
    lines = [f"no relevant article in the top {k} for {len(missed)} of {len(results)} cases"]
    for result in missed:
        found = ", ".join(result.ranking[:_SHOWN_ARTICLES]) or "nothing"
        lines += [
            f"  {result.case.id}: {one_line(result.case.question)}",
            f"    expected {', '.join(result.case.relevant)}",
            f"    ranked   {found}",
        ]
    return "\n".join(lines) + "\n"


def _report(
    args: argparse.Namespace,
    ks: Sequence[int],
    summaries: Sequence[Summary],
    results: Sequence[CaseResult],
) -> dict[str, object]:
    return {
        "dataset": str(args.dataset),
        "retriever": args.retriever,
        "model": args.model if args.retriever in EMBEDDING_RETRIEVERS else None,
        "ks": list(ks),
        "summaries": [
            {
                "group": summary.label,
                "cases": summary.cases,
                "hit_at": {str(k): summary.hit_at[k] for k in ks},
                "recall_at": {str(k): summary.recall_at[k] for k in ks},
                "mrr": summary.mrr,
            }
            for summary in summaries
        ],
        "cases": [
            {
                "id": result.case.id,
                "first_relevant_rank": result.first_relevant_rank,
                "ranking": list(result.ranking[: ks[-1]]),
            }
            for result in results
        ],
    }


async def _evaluate(
    url: str, cases: list[EvalCase], args: argparse.Namespace, loader: EmbedderLoader
) -> list[CaseResult]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            missing = await missing_articles(connection, cases)
            if missing:
                raise _EvaluationError(
                    f"{len(missing)} relevant articles are not stored: {', '.join(missing)}; "
                    "load the laws, or update the dataset if their articles were renumbered"
                )
            embedder: Embedder | None = None
            if args.retriever in EMBEDDING_RETRIEVERS:
                model: EmbeddingModel = MODELS[args.model]
                await require_current_vectors(connection, model)
                embedder = await asyncio.to_thread(load_embedder, loader, model)
            retriever = build_retriever(args.retriever, embedder)
            return await evaluate(connection, cases, retriever)
    finally:
        await engine.dispose()


def _run(args: argparse.Namespace, loader: EmbedderLoader) -> int:
    ks = sorted(set(args.ks or DEFAULT_KS))
    try:
        cases = load_cases(args.dataset)
        url = database_url()
    except (DatasetError, DatabaseUrlError) as error:
        raise _EvaluationError(str(error)) from None
    try:
        results = asyncio.run(_evaluate(url, cases, args, loader))
    except (
        EmbeddingsNotReadyError,
        EmbeddingModelMismatchError,
        EmbeddingError,
        EmbedderLoadError,
    ) as error:
        raise _EvaluationError(str(error)) from None
    except SQLAlchemyError as error:
        raise _EvaluationError(database_problem(error)) from error
    except OSError as error:
        raise _EvaluationError(f"cannot reach the database ({type(error).__name__})") from None

    summaries = summarize_by_tag(results, ks)
    name = args.retriever
    if args.retriever in EMBEDDING_RETRIEVERS:
        name = f"{name} ({args.model})"
    output = f"{name} retrieval, {len(cases)} cases\n{_table(summaries, ks)}"
    if args.misses:
        output += f"\n{_misses(results, ks[-1])}"
    if args.report is not None:
        report = json.dumps(_report(args, ks, summaries, results), ensure_ascii=False, indent=2)
        try:
            args.report.write_text(report + "\n", encoding="utf-8")
        except OSError as error:
            raise _EvaluationError(f"cannot write the report ({type(error).__name__})") from None
    write(sys.stdout, output)
    return _EXIT_DONE


def main(argv: Sequence[str] | None = None, *, loader: EmbedderLoader = LocalEmbedder) -> int:
    """Run the evaluation and return the process exit code."""
    try:
        return _run(_build_parser().parse_args(argv), loader)
    except _EvaluationError as error:
        write(sys.stderr, f"error: {one_line(str(error))}\n")
        return _EXIT_FAILURE
    except SystemExit:  # Raised by argparse only after it has printed --help.
        return _EXIT_DONE


if __name__ == "__main__":
    raise SystemExit(main())
