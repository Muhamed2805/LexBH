"""Unit tests for the load command that never reach a database. All legal text is fictional."""

from pathlib import Path

import pytest

from lexbh.ingestion.load import main
from tests.unit.ingestion.helpers import LATIN_FIXTURE
from tests.unit.ingestion.pdf_builder import UNMAPPED_GLYPH, Text
from tests.unit.ingestion.test_cli import fictional_pdf_pages, write_pdf
from tests.unit.storage.test_rows import DUPLICATE_ARTICLE_LAW

METADATA_ARGS = ["--law-id", "fiktivni-zakon", "--title", "Fiktivni zakon", "--jurisdiction", "BIH"]
SECRET = "do-not-print-this-password"
# Port 1 refuses connections, so a run that reaches this URL cannot store anything.
UNREACHABLE_URL = f"postgresql+asyncpg://nobody:{SECRET}@127.0.0.1:1/none"


@pytest.fixture(autouse=True)
def unreachable_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", UNREACHABLE_URL)


def run(path: Path, *extra: str) -> int:
    return main([str(path), *METADATA_ARGS, *extra])


def failure(capsys: pytest.CaptureFixture[str]) -> str:
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert len(lines) == 1
    return lines[0]


def test_law_with_error_diagnostics_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "law.txt"
    path.write_text(DUPLICATE_ARTICLE_LAW, encoding="utf-8")

    assert run(path) == 1

    message = failure(capsys)
    assert message.startswith("refused fiktivni-zakon: ")
    assert "DUPLICATE_ARTICLE" in message


def test_an_accepted_repeated_article_reaches_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "law.txt"
    path.write_text(DUPLICATE_ARTICLE_LAW, encoding="utf-8")

    assert run(path, "--accept-repeated-article", "1") == 2

    assert failure(capsys).startswith("error: nothing stored: cannot reach the database")


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "primjer.test", "https://", "https://a b", "https://[x/y"]
)
def test_a_source_that_is_not_a_web_address_is_refused(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(LATIN_FIXTURE, "--source-url", url) == 2

    assert "source_url" in failure(capsys)


def test_a_pdf_with_a_replaced_glyph_reaches_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second = fictional_pdf_pages()
    first[2] = Text(50, 726, f"Izmišljena odredba o zv{UNMAPPED_GLYPH}nima.")
    path = write_pdf(tmp_path, [first, second])

    assert run(path) == 2
    assert "unmapped glyph" in failure(capsys)
    assert run(path, "--replace-glyph", "1=o") == 2
    assert failure(capsys).startswith("error: nothing stored: cannot reach the database")


def test_pdf_with_pages_to_review_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second = fictional_pdf_pages()

    assert run(write_pdf(tmp_path, [first, [], second])) == 1

    message = failure(capsys)
    assert message.startswith("refused fiktivni-zakon: PDF pages need review")


def test_unreachable_database_stores_nothing_and_hides_the_url(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(LATIN_FIXTURE) == 2

    message = failure(capsys)
    assert message.startswith("error: nothing stored: ")
    assert SECRET not in message
    assert "nobody" not in message


def test_missing_database_url_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LEXBH_DATABASE_URL", "postgresql+psycopg://nobody@localhost/none")

    assert run(LATIN_FIXTURE) == 2

    assert failure(capsys) == "error: LEXBH_DATABASE_URL is missing or invalid"


@pytest.mark.parametrize(
    "extra",
    [
        ["--published-on", "2026-13-01"],
        ["--effective-from", "1.1.2026"],
        ["--encoding", "no-such-codec"],
    ],
)
def test_bad_options_exit_2(extra: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert run(LATIN_FIXTURE, *extra) == 2

    assert failure(capsys).startswith("error: ")


def test_invalid_law_id_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main([str(LATIN_FIXTURE), *METADATA_ARGS, "--law-id", "Not A Slug"])

    assert exit_code == 2
    assert failure(capsys).startswith("error: invalid metadata: law_id")


def test_missing_file_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(tmp_path / "missing.txt") == 2

    assert failure(capsys).startswith("error: cannot read ")
