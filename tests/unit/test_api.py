"""Unit tests for POST /api/ask and the web page. None of these need a running database."""

import logging
from collections.abc import Callable

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from lexbh.answering import Answer, Answerer, Citation, CitationError
from lexbh.config import Settings
from lexbh.embeddings import (
    EmbeddingError,
    EmbeddingModelMismatchError,
    EmbeddingsNotReadyError,
)
from lexbh.ingestion.models import Jurisdiction
from lexbh.main import create_app
from lexbh.web import STATIC_DIRECTORY
from tests.conftest import running_client
from tests.unit.embeddings.fakes import FakeEmbedder

FICTIONAL_SECRET = "fictional_secret"
UNAVAILABLE = {"detail": "answers_unavailable"}

CITATION = Citation(
    law_id="fiktivni-zakon",
    law_title="Fiktivni zakon",
    jurisdiction=Jurisdiction.FBIH,
    gazette_citation=None,
    source_url="https://primjer.test/zakon.pdf",
    official=False,
    article_id="fiktivni-zakon:cl-4",
    article_label="Član 4.",
    article_occurrence=1,
    article_title="Registar",
    quote="Registar\nČlan 4.\nRegistar vodi izmišljeni ured.",
    start=10,
    end=57,
    score=0.75,
)


class StubAnswerer(Answerer):
    """Returns a fixed answer or raises, and records the questions."""

    def __init__(self, result: Answer | Exception) -> None:
        super().__init__(FakeEmbedder(), 0.5)
        self._result = result
        self.questions: list[str] = []
        self.places: list[Jurisdiction | None] = []

    async def answer(
        self, engine: AsyncEngine, question: str, place: Jurisdiction | None = None
    ) -> Answer:
        self.questions.append(question)
        self.places.append(place)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


def settings(*, answers_enabled: bool = True) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        database_url=SecretStr(
            f"postgresql+asyncpg://fictional_user:{FICTIONAL_SECRET}@127.0.0.1:1/fictional_db"
        ),
        answers_enabled=answers_enabled,
    )


def app_with(answerer: Answerer) -> FastAPI:
    return create_app(settings(), answerer_loader=lambda: answerer)


async def test_returns_every_field_of_each_citation() -> None:
    answerer = StubAnswerer(Answer((CITATION,)))

    async with running_client(app_with(answerer)) as client:
        response = await client.post("/api/ask", json={"question": "  Ko vodi registar? "})

    assert response.status_code == 200
    assert response.json() == {
        "status": "answered",
        "citations": [
            {
                "law_id": "fiktivni-zakon",
                "law_title": "Fiktivni zakon",
                "jurisdiction": Jurisdiction.FBIH.value,
                "gazette_citation": None,
                "source_url": "https://primjer.test/zakon.pdf",
                "official": False,
                "article_id": "fiktivni-zakon:cl-4",
                "article_label": "Član 4.",
                "article_occurrence": 1,
                "article_title": "Registar",
                "quote": "Registar\nČlan 4.\nRegistar vodi izmišljeni ured.",
                "start": 10,
                "end": 57,
                "score": 0.75,
            }
        ],
    }
    assert answerer.questions == ["Ko vodi registar?"]


@pytest.mark.parametrize("place", [None, *(set(Jurisdiction) - {Jurisdiction.BIH})])
async def test_passes_the_place_on(place: Jurisdiction | None) -> None:
    answerer = StubAnswerer(Answer(()))

    async with running_client(app_with(answerer)) as client:
        response = await client.post(
            "/api/ask", json={"question": "Ko vodi registar?", "place": place}
        )

    assert response.status_code == 200
    assert answerer.places == [place]


async def test_says_when_there_is_no_answer() -> None:
    async with running_client(app_with(StubAnswerer(Answer(())))) as client:
        response = await client.post("/api/ask", json={"question": "Kako se pravi burek?"})

    assert response.status_code == 200
    assert response.json() == {"status": "no_answer", "citations": []}


@pytest.mark.parametrize("length", [3, 500])
async def test_accepts_the_shortest_and_the_longest_question(length: int) -> None:
    async with running_client(app_with(StubAnswerer(Answer(())))) as client:
        response = await client.post("/api/ask", json={"question": "a" * length})

    assert response.status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        b'{"question": ""}',
        b'{"question": "ab"}',
        b'{"question": "  ab  "}',
        b'{"question": "' + b"a" * 501 + b'"}',
        b'{"question": 12345}',
        b'{"question": null}',
        b'{"question": "Ko vodi registar?", "extra": 1}',
        b'{"question": "Ko vodi registar?", "place": "BIH"}',
        b'{"question": "Ko vodi registar?", "place": "fbih"}',
        b'{"question": "Ko vodi registar?", "place": ""}',
        b'{"question": "lone surrogate \\ud800"}',
        b'{"question": "Ko vodi registar?", "\\ud800": 1}',
        b"{}",
        b"not json",
    ],
)
async def test_rejects_an_invalid_body(body: bytes) -> None:
    answerer = StubAnswerer(Answer((CITATION,)))

    async with running_client(app_with(answerer)) as client:
        response = await client.post(
            "/api/ask", content=body, headers={"Content-Type": "application/json"}
        )

    assert response.status_code == 422
    assert answerer.questions == []
    assert all(set(item) == {"type", "loc", "msg"} for item in response.json()["detail"])


@pytest.mark.parametrize(
    "error",
    [
        CitationError("fictional problem"),
        EmbeddingError("fictional problem"),
        EmbeddingModelMismatchError("fictional problem"),
        EmbeddingsNotReadyError("fictional problem"),
    ],
)
async def test_gives_no_answer_after_a_failure(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    async with running_client(app_with(StubAnswerer(error))) as client:
        logging.getLogger().addHandler(caplog.handler)
        response = await client.post("/api/ask", json={"question": "Ko vodi registar?"})

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE
    assert "fictional problem" in caplog.text
    assert "Ko vodi registar?" not in caplog.text


@pytest.mark.parametrize(
    "make_error",
    [
        lambda: OperationalError("SELECT 1", {}, Exception(FICTIONAL_SECRET)),
        lambda: ConnectionRefusedError(FICTIONAL_SECRET),
    ],
)
async def test_database_failures_leak_nothing(
    make_error: Callable[[], Exception], caplog: pytest.LogCaptureFixture
) -> None:
    async with running_client(app_with(StubAnswerer(make_error()))) as client:
        logging.getLogger().addHandler(caplog.handler)
        response = await client.post("/api/ask", json={"question": "Ko vodi registar?"})

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE
    assert "database failure" in caplog.text
    assert FICTIONAL_SECRET not in caplog.text


async def test_is_unavailable_and_loads_no_model_when_answers_are_disabled() -> None:
    def loader() -> Answerer:
        raise AssertionError("the model must not be loaded")

    app = create_app(settings(answers_enabled=False), answerer_loader=loader)

    async with running_client(app) as client:
        response = await client.post("/api/ask", json={"question": "Ko vodi registar?"})

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE


def test_answers_are_disabled_by_default() -> None:
    assert Settings.model_fields["answers_enabled"].default is False


async def test_the_page_may_load_only_its_own_files() -> None:
    async with running_client(create_app(settings(answers_enabled=False))) as client:
        page = await client.get("/")
        style = await client.get("/static/style.css")
        script = await client.get("/static/app.js")

    assert page.status_code == style.status_code == script.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "unsafe" not in policy
    assert page.headers["x-content-type-options"] == "nosniff"
    for path in ("/static/style.css", "/static/app.js"):
        assert path in page.text


def test_the_page_names_every_jurisdiction() -> None:
    script = (STATIC_DIRECTORY / "app.js").read_text(encoding="utf-8")

    for jurisdiction in Jurisdiction:
        assert f'  {jurisdiction.value}: "' in script


def test_the_page_offers_every_place_and_shows_unofficial_texts() -> None:
    page = (STATIC_DIRECTORY / "index.html").read_text(encoding="utf-8")
    script = (STATIC_DIRECTORY / "app.js").read_text(encoding="utf-8")

    for place in set(Jurisdiction) - {Jurisdiction.BIH}:
        assert f'<option value="{place.value}">' in page
    assert "Neslužbeni tekst" in script
    assert 'link.rel = "noopener noreferrer";' in script


def test_the_page_never_inserts_text_as_html() -> None:
    script = (STATIC_DIRECTORY / "app.js").read_text(encoding="utf-8")

    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert unsafe not in script
