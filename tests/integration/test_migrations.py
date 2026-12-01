"""Integration tests for the Alembic migrations, run in a throwaway database."""

import asyncio

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from lexbh.storage import store_law
from tests.integration.conftest import alembic_config
from tests.unit.ingestion.helpers import parse

pytestmark = pytest.mark.integration


async def _scalar(database_url: str, statement: str) -> object:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return (await connection.execute(text(statement))).scalar_one_or_none()
    finally:
        await engine.dispose()


def vector_extension_exists(database_url: str) -> bool:
    statement = "SELECT count(*) FROM pg_extension WHERE extname = 'vector'"
    return asyncio.run(_scalar(database_url, statement)) == 1


def current_revision(database_url: str) -> object:
    return asyncio.run(_scalar(database_url, "SELECT version_num FROM alembic_version"))


def test_upgrade_creates_vector_extension(temporary_database_url: str) -> None:
    config = alembic_config(temporary_database_url)
    assert not vector_extension_exists(temporary_database_url)

    command.upgrade(config, "head")

    assert vector_extension_exists(temporary_database_url)
    assert current_revision(temporary_database_url) == (
        ScriptDirectory.from_config(config).get_current_head()
    )


def test_vector_type_is_usable_after_upgrade(temporary_database_url: str) -> None:
    command.upgrade(alembic_config(temporary_database_url), "head")

    distance = asyncio.run(
        _scalar(temporary_database_url, "SELECT '[1,2,3]'::vector <-> '[1,2,3]'::vector")
    )

    assert distance == 0


def test_downgrade_removes_vector_extension(temporary_database_url: str) -> None:
    config = alembic_config(temporary_database_url)
    command.upgrade(config, "head")

    command.downgrade(config, "base")

    assert not vector_extension_exists(temporary_database_url)
    assert current_revision(temporary_database_url) is None


def test_upgrade_works_again_after_downgrade(temporary_database_url: str) -> None:
    config = alembic_config(temporary_database_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")

    command.upgrade(config, "head")

    assert vector_extension_exists(temporary_database_url)


async def _store_fictional_law_with_title_after_open_text(database_url: str) -> None:
    source = (
        "Prvi naslov\nČlan 1.\nIzmišljena odredba u dugom redu\nbez tačke\n"
        "Drugi naslov\nČlan 2.\nDruga izmišljena odredba."
    )
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        await store_law(engine, parse(source))
    finally:
        await engine.dispose()


async def _execute(database_url: str, statement: str) -> None:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def test_downgrade_keeps_diagnostics_the_older_schema_cannot_hold(
    temporary_database_url: str,
) -> None:
    config = alembic_config(temporary_database_url)
    command.upgrade(config, "0004")
    asyncio.run(_store_fictional_law_with_title_after_open_text(temporary_database_url))

    with pytest.raises(RuntimeError, match=r"^1 stored diagnostics use TITLE_AFTER_OPEN_TEXT;"):
        command.downgrade(config, "0003")
    assert current_revision(temporary_database_url) == "0004"

    asyncio.run(_execute(temporary_database_url, "DELETE FROM laws"))
    command.downgrade(config, "0003")
    assert current_revision(temporary_database_url) == "0003"
