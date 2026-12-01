"""Helpers shared by the command line tools."""

from typing import TextIO

from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from lexbh.config import Settings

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
