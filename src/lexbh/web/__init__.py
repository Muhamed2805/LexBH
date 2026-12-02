"""The web page where people ask questions."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

STATIC_DIRECTORY = Path(__file__).parent / "static"

router = APIRouter(include_in_schema=False)

# The page loads nothing from other sites, and law text is only ever inserted as plain text.
_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


@router.get("/")
async def page() -> FileResponse:
    return FileResponse(STATIC_DIRECTORY / "index.html", headers=_PAGE_HEADERS)
