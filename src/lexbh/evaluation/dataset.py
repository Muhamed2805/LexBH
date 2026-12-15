"""Evaluation cases: questions with the articles that answer them.

A dataset is a UTF-8 text file with one JSON object per line. Blank lines and lines that start
with ``#`` are ignored, so a file can describe where its questions come from. Each case looks
like::

    {"id": "probni-rad", "question": "Koliko traje probni rad?",
     "relevant": ["zakon-o-radu-fbih:cl-21"], "tags": ["keyword"]}

``relevant`` lists every article that answers the question. ``place`` (FBIH, RS, or BD) limits
the search to the laws that apply there, as on the web page. ``tags`` group cases in reports,
and ``note`` can say why an article was chosen. A dataset of questions that no stored article
answers has the same format without ``relevant``.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from lexbh.ingestion.models import Jurisdiction

_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_ARTICLE_ID = rf"^{_SLUG}:cl-[0-9]+[a-z0-9]*(?:-dup-[0-9]+)?$"

CaseId = Annotated[str, StringConstraints(pattern=rf"^{_SLUG}$")]
ArticleId = Annotated[str, StringConstraints(pattern=_ARTICLE_ID)]
Tag = Annotated[str, StringConstraints(pattern=rf"^{_SLUG}$")]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _distinct(values: tuple[str, ...]) -> tuple[str, ...]:
    if len(set(values)) != len(values):
        raise ValueError("contains a repeated value")
    return values


class DatasetError(ValueError):
    """Raised when a dataset file cannot be read or contains an invalid case."""


class EvalCase(BaseModel):
    """One question and the articles that answer it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: CaseId
    question: Question
    relevant: Annotated[tuple[ArticleId, ...], Field(min_length=1), AfterValidator(_distinct)]
    place: Jurisdiction | None = None
    tags: Annotated[tuple[Tag, ...], AfterValidator(_distinct)] = ()
    note: str | None = None


class UnanswerableCase(BaseModel):
    """A question that no stored article answers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: CaseId
    question: Question
    place: Jurisdiction | None = None
    tags: Annotated[tuple[Tag, ...], AfterValidator(_distinct)] = ()
    note: str | None = None


def _parse[Case: (EvalCase, UnanswerableCase)](
    lines: Sequence[str], source: str, kind: type[Case]
) -> list[Case]:
    cases: list[Case] = []
    seen: set[str] = set()
    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        where = f"{source}, line {number}"
        try:
            case = kind.model_validate(json.loads(stripped))
        except json.JSONDecodeError as error:
            raise DatasetError(f"{where}: not valid JSON ({error.msg})") from None
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in item['loc']) or 'case'}: "
                f"{item['msg'].removeprefix('Value error, ')}"
                for item in error.errors()
            )
            raise DatasetError(f"{where}: {problems}") from None
        if case.id in seen:
            raise DatasetError(f"{where}: case id {case.id!r} is used more than once")
        seen.add(case.id)
        cases.append(case)
    if not cases:
        raise DatasetError(f"{source}: the dataset has no cases")
    return cases


def parse_cases(lines: Sequence[str], source: str) -> list[EvalCase]:
    """Parse dataset lines. Error messages name ``source`` and the line number."""
    return _parse(lines, source, EvalCase)


def parse_unanswerable(lines: Sequence[str], source: str) -> list[UnanswerableCase]:
    """Parse lines of a dataset of questions without an answer."""
    return _parse(lines, source, UnanswerableCase)


def _read_lines(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise DatasetError(f"{path}: not UTF-8 text") from None
    except OSError as error:
        raise DatasetError(f"{path}: cannot read the file ({type(error).__name__})") from None
    return text.splitlines()


def load_cases(path: Path) -> list[EvalCase]:
    """Read and validate a dataset file."""
    return parse_cases(_read_lines(path), str(path))


def load_unanswerable(path: Path) -> list[UnanswerableCase]:
    """Read and validate a file of questions without an answer."""
    return parse_unanswerable(_read_lines(path), str(path))
