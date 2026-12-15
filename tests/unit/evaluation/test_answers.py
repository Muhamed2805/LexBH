"""Unit tests for measuring answers. All cases are fictional."""

import json
from pathlib import Path

import pytest

from lexbh.evaluation.answers import Outcome, errors, main, summary
from lexbh.evaluation.dataset import (
    DatasetError,
    EvalCase,
    UnanswerableCase,
    load_cases,
    load_unanswerable,
    parse_unanswerable,
)
from tests.unit.evaluation.test_dataset import FICTIONAL_DATASET, REPO_ROOT, REPOSITORY_DATASET

FICTIONAL_UNANSWERABLE = REPO_ROOT / "tests" / "fixtures" / "eval" / "fictional_unanswerable.jsonl"
REPOSITORY_UNANSWERABLE = REPO_ROOT / "data" / "eval" / "unanswerable.jsonl"

ANSWERABLE = EvalCase(id="ima", question="Ko vodi registar?", relevant=("zakon:cl-4", "zakon:cl-5"))
UNANSWERABLE = UnanswerableCase(id="nema", question="Kako se pravi burek?", tags=("not-legal",))


def test_reads_questions_without_an_answer() -> None:
    cases = load_unanswerable(FICTIONAL_UNANSWERABLE)

    assert [case.id for case in cases] == ["recept", "kazna"]
    assert cases[0].tags == ("not-legal",)


def test_a_question_without_an_answer_names_no_article() -> None:
    line = json.dumps({"id": "nema", "question": "Pitanje?", "relevant": ["zakon:cl-1"]})

    with pytest.raises(DatasetError, match=r"cases\.jsonl, line 1: relevant"):
        parse_unanswerable([line], "cases.jsonl")


def test_the_repository_datasets_share_no_id_or_question() -> None:
    answerable = load_cases(REPOSITORY_DATASET)
    unanswerable = load_unanswerable(REPOSITORY_UNANSWERABLE)

    assert not {case.id for case in answerable} & {case.id for case in unanswerable}
    asked = {(case.question, case.place) for case in answerable}
    assert not asked & {(case.question, case.place) for case in unanswerable}
    assert {tag for case in unanswerable for tag in case.tags} == {
        "near-miss",
        "not-legal",
        "other-law",
        "other-place",
    }
    assert all(len(case.tags) == 1 for case in unanswerable)


def test_a_question_for_another_place_is_answered_for_its_own_place() -> None:
    answerable = load_cases(REPOSITORY_DATASET)
    other_place = [
        case for case in load_unanswerable(REPOSITORY_UNANSWERABLE) if "other-place" in case.tags
    ]

    assert other_place
    for case in other_place:
        assert case.place is not None, case.id
        places = {item.place for item in answerable if item.question == case.question}
        assert places, case.id
        assert case.place not in places, case.id


@pytest.mark.parametrize(
    ("case", "cited", "correct"),
    [
        (ANSWERABLE, ("zakon:cl-9", "zakon:cl-5"), True),
        (ANSWERABLE, ("zakon:cl-9",), False),
        (ANSWERABLE, (), False),
        (UNANSWERABLE, (), True),
        (UNANSWERABLE, ("zakon:cl-4",), False),
    ],
)
def test_decides_whether_an_outcome_is_correct(
    case: EvalCase | UnanswerableCase, cited: tuple[str, ...], correct: bool
) -> None:
    assert Outcome(case, cited, 0.6 if cited else None).correct is correct


def test_summarizes_and_lists_errors() -> None:
    outcomes = [
        Outcome(ANSWERABLE, ("zakon:cl-4",), 0.7),
        Outcome(ANSWERABLE, ("zakon:cl-9",), 0.61234),
        Outcome(ANSWERABLE, ("zakon:cl-8",), 0.6),
        Outcome(ANSWERABLE, (), None),
        Outcome(UNANSWERABLE, (), None),
        Outcome(UNANSWERABLE, ("zakon:cl-4",), 0.56),
    ]

    assert summary(outcomes).splitlines() == [
        "questions with an answer: 4",
        "  right article quoted   1",
        "  only wrong articles    2",
        "  refused                1",
        "questions without an answer: 2",
        "  refused                1",
        "    not-legal            1 of 2",
    ]
    assert errors(outcomes).splitlines() == [
        "ima: zakon:cl-9 (0.612)",
        "ima: zakon:cl-8 (0.600)",
        "ima: refused",
        "nema: zakon:cl-4 (0.560)",
    ]


@pytest.mark.parametrize("score", ["nan", "inf", "1.5", "-2", "abc"])
def test_rejects_an_impossible_minimum_score(
    score: str, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = [str(FICTIONAL_DATASET), str(FICTIONAL_UNANSWERABLE)]

    assert main([*paths, f"--min-score={score}"]) == 2
    assert "must be a number from -1 to 1" in capsys.readouterr().err


def test_names_an_unreadable_dataset(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(FICTIONAL_DATASET), str(tmp_path / "missing.jsonl")]) == 2
    assert "cannot read the file" in capsys.readouterr().err
