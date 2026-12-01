"""Integration tests for the evaluation command, run in throwaway databases.

All legal text and all cases are fictional.
"""

import json
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.evaluation.cli import main
from lexbh.evaluation.run import lexical_articles
from lexbh.ingestion import parse_law
from lexbh.storage import store_law
from tests.unit.evaluation.test_dataset import FICTIONAL_DATASET
from tests.unit.ingestion.helpers import LATIN_FIXTURE, METADATA

pytestmark = pytest.mark.integration


@pytest.fixture
async def stored_law_url(migrated_database_url: str) -> str:
    engine = create_async_engine(migrated_database_url, poolclass=NullPool)
    try:
        await store_law(engine, parse_law(LATIN_FIXTURE.read_text(encoding="utf-8"), METADATA))
    finally:
        await engine.dispose()
    return migrated_database_url


def run(url: str, monkeypatch: pytest.MonkeyPatch, *args: str) -> int:
    monkeypatch.setenv("LEXBH_DATABASE_URL", url)
    return main([str(FICTIONAL_DATASET), *args])


def test_report_lists_metrics_per_tag_and_the_misses(
    stored_law_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report_path = tmp_path / "report.json"

    assert (
        run(
            stored_law_url,
            monkeypatch,
            "--k",
            "5",
            "--k",
            "1",
            "--k",
            "5",
            "--misses",
            "--report",
            str(report_path),
        )
        == 0
    )

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "lexical retrieval, 4 cases"
    assert lines[1].split() == ["group", "cases", "hit@1", "hit@5", "recall@5", "MRR"]
    assert [line.split()[:2] for line in lines[2:5]] == [
        ["all", "4"],
        ["keyword", "2"],
        ["paraphrase", "2"],
    ]
    assert lines[3].split()[2:4] == ["1.000", "1.000"]
    assert lines[6] == "no relevant article in the top 5 for 1 of 4 cases"
    assert lines[7] == "  pocetak-vazenja: Od kada se primjenjuje?"
    assert lines[8] == "    expected fiktivni-zakon:cl-14"

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["retriever"] == "lexical"
    assert report["ks"] == [1, 5]
    assert report["summaries"][0]["group"] == "all"
    assert report["summaries"][0]["hit_at"]["5"] == 0.75
    cases = {case["id"]: case for case in report["cases"]}
    assert cases["ko-vodi-registar"]["first_relevant_rank"] == 1
    assert cases["ko-vodi-registar"]["ranking"][0] == "fiktivni-zakon:cl-4"
    assert cases["pocetak-vazenja"]["first_relevant_rank"] is None
    assert all(len(case["ranking"]) <= 5 for case in report["cases"])


def test_relevant_articles_must_be_stored(
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(migrated_database_url, monkeypatch) == 2

    error = capsys.readouterr().err
    assert error.startswith("error: 4 relevant articles are not stored: fiktivni-zakon:cl-14, ")
    assert "load the laws" in error


def test_missing_schema_asks_for_migrations(
    temporary_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(temporary_database_url, monkeypatch) == 2

    assert capsys.readouterr().err == (
        "error: the database schema is out of date; run alembic upgrade head first\n"
    )


def test_report_ranking_stops_at_the_largest_k(
    stored_law_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report_path = tmp_path / "report.json"

    assert run(stored_law_url, monkeypatch, "--k", "1", "--report", str(report_path)) == 0

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert [len(case["ranking"]) for case in report["cases"]] == [1, 1, 1, 1]


async def test_lexical_retriever_ranks_distinct_articles(stored_law_url: str) -> None:
    engine = create_async_engine(stored_law_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            ranking = await lexical_articles(connection, "izmišljena zvona")
    finally:
        await engine.dispose()

    assert len(ranking) > 5
    assert len(set(ranking)) == len(ranking)
    assert all(article_id.startswith("fiktivni-zakon:cl-") for article_id in ranking)
