"""Read a local law file, as text or PDF, and parse it. Shared by the command line tools."""

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from lexbh.ingestion.models import (
    GlyphReplacement,
    Jurisdiction,
    LawMetadata,
    LawParseError,
    ParseResult,
    PdfExtraction,
    PdfExtractionError,
)
from lexbh.ingestion.normalize import normalize_text
from lexbh.ingestion.parser import parse_law
from lexbh.ingestion.pdf import extract_pdf_text

DEFAULT_ENCODING = "utf-8-sig"
PDF_SUFFIX = ".pdf"
PDF_ENCODING_LABEL = "not applicable"

_REPLACEMENT_CHARACTER = chr(0xFFFD)


class LawSourceError(Exception):
    """A law file that cannot be read, extracted, or parsed, or metadata that is invalid."""


@dataclass(frozen=True, slots=True)
class LawSource:
    """A parsed law file. ``extraction`` is set only for PDF files."""

    result: ParseResult
    encoding: str
    extraction: PdfExtraction | None

    @property
    def needs_review(self) -> bool:
        """Report PDF pages that must be checked by hand before the text can be trusted."""
        extraction = self.extraction
        return extraction is not None and bool(
            extraction.empty_pages or extraction.unmatched_page_number_candidates
        )


def build_metadata(
    law_id: str,
    title: str,
    jurisdiction: str,
    *,
    gazette_citation: str | None = None,
    published_on: date | None = None,
    effective_from: date | None = None,
    source_url: str | None = None,
    official: bool = False,
) -> LawMetadata:
    try:
        return LawMetadata(
            law_id=law_id,
            title=title,
            jurisdiction=Jurisdiction(jurisdiction),
            gazette_citation=gazette_citation,
            published_on=published_on,
            effective_from=effective_from,
            source_url=source_url,
            official=official,
        )
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors()
        ]
        raise LawSourceError(f"invalid metadata: {'; '.join(problems)}") from error


def glyph_replacement(value: str) -> GlyphReplacement:
    """Read ``PAGE=TEXT`` from the command line, as in ``44=a``."""
    page, separator, text = value.partition("=")
    try:
        if not separator:
            raise ValueError
        return GlyphReplacement(page=int(page), text=text)
    except (ValueError, ValidationError):
        raise argparse.ArgumentTypeError(
            "must be PAGE=TEXT, with a page number from 1 and 1 to 8 characters without spaces"
        ) from None


def read_text_file(path: Path, encoding: str) -> str:
    """Decode a text file and reject text that was already damaged by an earlier decode."""
    try:
        raw = path.read_bytes()
    except (OSError, ValueError) as error:
        raise LawSourceError(f"cannot read {path}: {error}") from error
    try:
        text = raw.decode(encoding)
    except UnicodeError as error:
        raise LawSourceError(
            f"cannot decode {path} as {encoding}: {error}; try --encoding cp1250"
        ) from error
    except (LookupError, ValueError) as error:
        raise LawSourceError(f"cannot read {path}: unknown encoding {encoding!r}") from error

    normalized = normalize_text(text)
    position = normalized.find(_REPLACEMENT_CHARACTER)
    if position >= 0:
        line = normalized.count("\n", 0, position) + 1
        raise LawSourceError(f"{path} contains U+FFFD at line {line}; the text is already damaged")
    return text


def read_law(
    path: Path,
    metadata: LawMetadata,
    encoding: str | None = None,
    replacements: Sequence[GlyphReplacement] = (),
) -> LawSource:
    """Read and parse a law file.

    ``encoding`` applies to text files only, and glyph ``replacements`` to PDF files only.
    """
    extraction: PdfExtraction | None = None
    if path.suffix.lower() == PDF_SUFFIX:
        if encoding is not None:
            raise LawSourceError("--encoding applies to text files only, not to PDF files")
        try:
            extraction = extract_pdf_text(path, replacements)
        except PdfExtractionError as error:
            raise LawSourceError(f"cannot extract text from {path}: {error}") from error
        text = extraction.text
        label = PDF_ENCODING_LABEL
    else:
        if replacements:
            raise LawSourceError("--replace-glyph applies to PDF files only, not to text files")
        label = encoding if encoding is not None else DEFAULT_ENCODING
        text = read_text_file(path, label)
    try:
        result = parse_law(text, metadata)
    except LawParseError as error:
        raise LawSourceError(f"cannot parse {path}: {error}") from error
    return LawSource(result=result, encoding=label, extraction=extraction)
