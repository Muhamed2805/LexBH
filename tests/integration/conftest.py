"""Fixtures for tests that need a real PostgreSQL server with pgvector."""

import asyncio
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def server_url() -> URL:
    """URL of the configured server, from the environment or .env."""
    return make_url(Settings().database_url.get_secret_value())


async def _execute_autocommit(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


@pytest.fixture
def make_temporary_database(server_url: URL) -> Iterator[Callable[[], str]]:
    """Create throwaway databases on demand, so tests never touch development data."""
    names: list[str] = []

    def make() -> str:
        name = f"lexbh_test_{uuid4().hex}"
        asyncio.run(_execute_autocommit(server_url, f'CREATE DATABASE "{name}"'))
        names.append(name)
        return server_url.set(database=name).render_as_string(hide_password=False)

    try:
        yield make
    finally:
        for name in names:
            asyncio.run(_execute_autocommit(server_url, f'DROP DATABASE "{name}" WITH (FORCE)'))


@pytest.fixture
def temporary_database_url(make_temporary_database: Callable[[], str]) -> str:
    """An empty throwaway database."""
    return make_temporary_database()


def alembic_config(database_url: str) -> Config:
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def migrated_database_url(temporary_database_url: str) -> str:
    """A throwaway database with every migration applied."""
    command.upgrade(alembic_config(temporary_database_url), "head")
    return temporary_database_url
