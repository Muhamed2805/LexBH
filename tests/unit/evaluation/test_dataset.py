"""Unit tests for reading evaluation datasets. All cases are fictional."""

import json
from pathlib import Path

import pytest

from lexbh.evaluation import DatasetError, EvalCase, load_cases, parse_cases

REPO_ROOT = Path(__file__).resolve().parents[3]
FICTIONAL_DATASET = REPO_ROOT / "tests" / "fixtures" / "eval" / "fictional_retrieval.jsonl"
REPOSITORY_DATASET = REPO_ROOT / "data" / "eval" / "retrieval.jsonl"

VALID = {
    "id": "ko-vodi-registar",
    "question": "Ko vodi registar?",
    "relevant": ["fiktivni-zakon:cl-4"],
}


def line(**changes: object) -> str:
    case = {**VALID, **changes}
    return json.dumps({key: value for key, value in case.items() if value is not None})


def error_for(*lines: str) -> str:
    with pytest.raises(DatasetError) as caught:
        parse_cases(list(lines), "cases.jsonl")
    return str(caught.value)


def test_comments_and_blank_lines_are_skipped() -> None:
    cases = parse_cases(["# FIKTIVNO", "", "   ", line(), line(id="drugi", tags=["a", "b"])], "x")

    assert cases == [
        EvalCase(
            id="ko-vodi-registar", question="Ko vodi registar?", relevant=("fiktivni-zakon:cl-4",)
        ),
        EvalCase(
            id="drugi",
            question="Ko vodi registar?",
            relevant=("fiktivni-zakon:cl-4",),
            tags=("a", "b"),
        ),
    ]


def test_question_is_stripped_and_suffixed_articles_are_accepted() -> None:
    (case,) = parse_cases([line(question="  Ko?  ", relevant=["fiktivni-zakon:cl-12a"])], "x")

    assert case.question == "Ko?"
    assert case.relevant == ("fiktivni-zakon:cl-12a",)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"relevant": []}, "relevant: "),
        ({"relevant": None}, "relevant: Field required"),
        ({"relevant": ["fiktivni-zakon:4"]}, "relevant.0: "),
        ({"relevant": ["Fiktivni:cl-4"]}, "relevant.0: "),
        (
            {"relevant": ["fiktivni-zakon:cl-4", "fiktivni-zakon:cl-4"]},
            "relevant: contains a repeated value",
        ),
        ({"tags": ["a", "a"]}, "tags: contains a repeated value"),
        ({"tags": ["Paraphrase"]}, "tags.0: "),
        ({"id": "Ko vodi"}, "id: "),
        ({"question": "   "}, "question: "),
        ({"answer": "Ured."}, "answer: Extra inputs are not permitted"),
    ],
)
def test_invalid_case_names_the_line_and_field(changes: dict[str, object], message: str) -> None:
    assert error_for("# FIKTIVNO", line(**changes)).startswith(f"cases.jsonl, line 2: {message}")


def test_invalid_json_names_the_line() -> None:
    assert (
        error_for(line(), "{not json")
        == "cases.jsonl, line 2: not valid JSON (Expecting property name enclosed in double quotes)"
    )


def test_repeated_case_id_is_rejected() -> None:
    assert error_for(line(), line()) == (
        "cases.jsonl, line 2: case id 'ko-vodi-registar' is used more than once"
    )


def test_dataset_without_cases_is_rejected() -> None:
    assert error_for("# FIKTIVNO", "") == "cases.jsonl: the dataset has no cases"


def test_files_that_cannot_be_read_are_reported(tmp_path: Path) -> None:
    binary = tmp_path / "binary.jsonl"
    binary.write_bytes(b"\xff\xfe\x00")

    with pytest.raises(DatasetError, match=r"binary\.jsonl: not UTF-8 text$"):
        load_cases(binary)
    with pytest.raises(
        DatasetError, match=r"missing\.jsonl: cannot read the file \(FileNotFoundError\)$"
    ):
        load_cases(tmp_path / "missing.jsonl")


def test_fictional_fixture_loads() -> None:
    assert [case.id for case in load_cases(FICTIONAL_DATASET)] == [
        "ko-vodi-registar",
        "cijena-upisa",
        "cuvanje-evidencije",
        "pocetak-vazenja",
    ]


def test_repository_dataset_is_valid() -> None:
    cases = load_cases(REPOSITORY_DATASET)

    styles = {"keyword", "paraphrase", "cyrillic", "no-diacritics"}
    laws = {
        "rad": "zakon-o-radu-fbih:",
        "zup": "zakon-o-upravnom-postupku-bih:",
        "rad-rs": "zakon-o-radu-rs:",
        "porodica": "porodicni-zakon-fbih:",
        "nasljedstvo": "zakon-o-nasljedivanju-fbih:",
        "saobracaj": "zakon-o-saobracaju-bih:",
        "potrosaci": "zakon-o-zastiti-potrosaca-bih:",
    }
    for case in cases:
        assert len(styles.intersection(case.tags)) == 1, case.id
        (law,) = set(laws).intersection(case.tags)
        assert all(article.startswith(laws[law]) for article in case.relevant), case.id
