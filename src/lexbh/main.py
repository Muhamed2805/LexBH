"""FastAPI application factory.

Run with ``uvicorn lexbh.main:create_app --factory``. Migrations are never run from here.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles

from lexbh.answering import Answerer, load_answerer
from lexbh.api import invalid_request
from lexbh.api import router as api_router
from lexbh.config import Settings, get_settings
from lexbh.db import create_database
from lexbh.health import router as health_router
from lexbh.logging import configure_logging
from lexbh.web import STATIC_DIRECTORY
from lexbh.web import router as web_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create the database resources and load the model once. Clean up on shutdown."""
    database = create_database(app.state.settings)
    app.state.database = database
    app.state.answerer = None
    try:
        if app.state.settings.answers_enabled:
            app.state.answerer = await asyncio.to_thread(app.state.answerer_loader)
        yield
    finally:
        await database.dispose()


def create_app(
    settings: Settings | None = None,
    *,
    answerer_loader: Callable[[], Answerer] = load_answerer,
) -> FastAPI:
    """Build a configured application instance."""
    resolved_settings = settings if settings is not None else get_settings()
    configure_logging(resolved_settings)

    app = FastAPI(title="LexBH", version="0.1.0", lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.answerer_loader = answerer_loader
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.include_router(health_router)
    app.include_router(api_router)
    app.include_router(web_router)
    app.mount("/static", StaticFiles(directory=STATIC_DIRECTORY), name="static")
    return app
