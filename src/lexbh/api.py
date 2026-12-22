"""Endpoint that answers questions about the stored laws."""

import dataclasses
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.exc import SQLAlchemyError

from lexbh.answering import Answerer, CitationError
from lexbh.db import Database
from lexbh.embeddings import (
    EmbeddingError,
    EmbeddingModelMismatchError,
    EmbeddingsNotReadyError,
)
from lexbh.ingestion.models import Jurisdiction

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["questions"])

MIN_QUESTION_CHARACTERS = 3
MAX_QUESTION_CHARACTERS = 500
UNAVAILABLE = "answers_unavailable"


async def invalid_request(request: Request, error: Exception) -> JSONResponse:
    """Describe an invalid request without repeating its input.

    FastAPI repeats the input, and then fails with 500 on text that is not valid Unicode.
    """
    assert isinstance(error, RequestValidationError)
    detail = [{key: item[key] for key in ("type", "loc", "msg")} for item in error.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=MIN_QUESTION_CHARACTERS,
            max_length=MAX_QUESTION_CHARACTERS,
        ),
    ]
    place: Literal[Jurisdiction.FBIH, Jurisdiction.RS, Jurisdiction.BD] | None = Field(
        default=None,
        description="Search only the laws that apply in this part of the country.",
    )


class CitationResponse(BaseModel):
    law_id: str
    law_title: str
    jurisdiction: Jurisdiction
    gazette_citation: str | None
    source_url: str | None
    official: bool = Field(description="Whether the text comes from an official gazette.")
    article_id: str
    article_label: str
    article_occurrence: int = Field(
        description="Above 1 for a later article of the law with the same number."
    )
    article_title: str | None
    quote: str = Field(description="The full text of the article, exactly as stored.")
    start: int
    end: int
    score: float


class AskResponse(BaseModel):
    """``no_answer`` means that no stored article is close enough to the question."""

    status: Literal["answered", "no_answer"]
    citations: list[CitationResponse]


class ErrorResponse(BaseModel):
    detail: Literal["answers_unavailable"]


@router.post("/ask", responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse}})
async def ask(body: AskRequest, request: Request) -> AskResponse:
    """Quote the stored articles that are closest to the question."""
    answerer: Answerer | None = request.app.state.answerer
    database: Database = request.app.state.database
    if answerer is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE)
    try:
        answer = await answerer.answer(database.engine, body.question, body.place)
    except (
        CitationError,
        EmbeddingError,
        EmbeddingModelMismatchError,
        EmbeddingsNotReadyError,
    ) as error:
        # These messages are LexBH's own and contain neither the question nor credentials.
        logger.error("cannot answer: %s", error)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE) from None
    except (SQLAlchemyError, OSError) as error:
        logger.error("cannot answer: database failure", extra={"error": type(error).__name__})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE) from None
    return AskResponse(
        status="answered" if answer.citations else "no_answer",
        citations=[
            CitationResponse(**dataclasses.asdict(citation)) for citation in answer.citations
        ],
    )
