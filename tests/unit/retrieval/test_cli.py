"""Unit tests for the search command that never reach a database."""

import pytest

from lexbh.retrieval.cli import main

SECRET = "do-not-print-this-password"
# Port 1 refuses connections, so a search that reaches this URL cannot run.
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


@pytest.mark.parametrize("limit", ["0", "101", "ten", "1.5"])
def test_limit_must_be_a_whole_number_in_range(
    limit: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["registar", "--limit", limit]) == 2

    assert "--limit" in failure(capsys)


def test_unreachable_database_hides_the_url(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["registar"]) == 2

    message = failure(capsys)
    assert message.startswith("error: ")
    assert SECRET not in message
    assert "nobody" not in message


def test_missing_database_url_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", "postgresql+psycopg://nobody@localhost/none")

    assert main(["registar"]) == 2

    assert failure(capsys) == "error: LEXBH_DATABASE_URL is missing or invalid"
