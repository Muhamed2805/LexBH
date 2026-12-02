"""Measure retrieval against questions whose answering articles are known."""

from lexbh.evaluation.dataset import DatasetError, EvalCase, load_cases, parse_cases
from lexbh.evaluation.metrics import CaseResult, Summary, summarize, summarize_by_tag
from lexbh.evaluation.run import (
    RETRIEVERS,
    Retriever,
    build_retriever,
    evaluate,
    missing_articles,
)

__all__ = [
    "RETRIEVERS",
    "CaseResult",
    "DatasetError",
    "EvalCase",
    "Retriever",
    "Summary",
    "build_retriever",
    "evaluate",
    "load_cases",
    "missing_articles",
    "parse_cases",
    "summarize",
    "summarize_by_tag",
]
