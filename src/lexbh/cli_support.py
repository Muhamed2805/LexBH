"""Helpers shared by the command line tools."""

from collections.abc import Callable
from typing import TextIO

from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from lexbh.config import Settings
from lexbh.embeddings.embedder import Embedder, EmbeddingError
from lexbh.embeddings.models import EmbeddingModel

# PostgreSQL error codes for a missing table and a missing function.
_MISSING_SCHEMA_STATES = frozenset({"42P01", "42883"})


class DatabaseUrlError(ValueError):
    """Raised when LEXBH_DATABASE_URL is missing or invalid. The value is never included."""

    def __init__(self) -> None:
        super().__init__("LEXBH_DATABASE_URL is missing or invalid")


def write(stream: TextIO, text: str) -> None:
    """Write text, escaping every character that the stream cannot encode."""
    encoding = stream.encoding or "utf-8"
    stream.write(text.encode(encoding, "backslashreplace").decode(encoding))


def one_line(text: str) -> str:
    return " ".join(text.split())


def database_url() -> str:
    try:
        return Settings().database_url.get_secret_value()
    except ValidationError:
        raise DatabaseUrlError from None


def database_problem(error: SQLAlchemyError) -> str:
    """Name a database failure without echoing driver messages, which can hold credentials."""
    if isinstance(error, DBAPIError):
        if getattr(error.orig, "sqlstate", None) in _MISSING_SCHEMA_STATES:
            return "the database schema is out of date; run alembic upgrade head first"
        return f"database error ({type(error.orig).__name__})"
    return f"database error ({type(error).__name__})"


EmbedderLoader = Callable[[EmbeddingModel], Embedder]


class EmbedderLoadError(RuntimeError):
    """Raised when an embedding model cannot be loaded."""


def load_embedder(loader: EmbedderLoader, model: EmbeddingModel) -> Embedder:
    """Load a model, naming only the exception type of failures that are not LexBH's own."""
    try:
        return loader(model)
    except EmbeddingError as error:
        raise EmbedderLoadError(f"cannot load {model.name}: {error}") from None
    except Exception as error:
        raise EmbedderLoadError(
            f"cannot load {model.name} ({model.repository} at revision {model.revision}): "
            f"{type(error).__name__}"
        ) from error
