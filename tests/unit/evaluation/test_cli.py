"""Unit tests for the evaluation command that never reach a database."""

from pathlib import Path

import pytest

from lexbh.evaluation.cli import main
from tests.unit.evaluation.test_dataset import FICTIONAL_DATASET

SECRET = "do-not-print-this-password"
# Port 1 refuses connections, so an evaluation that reaches this URL cannot run.
UNREACHABLE_URL = f"postgresql+asyncpg://nobody:{SECRET}@127.0.0.1:1/none"


@pytest.fixture(autouse=True)
def unreachable_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", UNREACHABLE_URL)


def failure(capsys: pytest.CaptureFixture[str]) -> str:
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert len(lines) == 1
    return lines[0]


@pytest.mark.parametrize("k", ["0", "101", "five"])
def test_k_must_be_a_whole_number_in_range(k: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(FICTIONAL_DATASET), "--k", k]) == 2

    assert "--k" in failure(capsys)


def test_unknown_retriever_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(FICTIONAL_DATASET), "--retriever", "guess"]) == 2

    assert "--retriever" in failure(capsys)


def test_invalid_dataset_is_reported_before_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dataset = tmp_path / "cases.jsonl"
    dataset.write_text("{}\n", encoding="utf-8")

    assert main([str(dataset)]) == 2

    assert failure(capsys).startswith(f"error: {dataset}, line 1: id: Field required")


def test_unreachable_database_hides_the_url(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(FICTIONAL_DATASET)]) == 2

    message = failure(capsys)
    assert message.startswith("error: ")
    assert SECRET not in message
    assert "nobody" not in message
