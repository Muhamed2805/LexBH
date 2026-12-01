"""Parsing of legal texts into structured articles with exact source offsets."""

from lexbh.ingestion.models import (
    Article,
    ArticleParagraph,
    ArticlePoint,
    DiagnosticCode,
    DiagnosticSeverity,
    Jurisdiction,
    LawMetadata,
    LawParseError,
    ParseDiagnostic,
    ParsedLaw,
    ParseResult,
    PdfExtraction,
    PdfExtractionError,
    PdfFootnote,
    PointKind,
    StructureHeading,
    StructureKind,
    UnassignedSpan,
)
from lexbh.ingestion.normalize import normalize_text
from lexbh.ingestion.parser import parse_law
from lexbh.ingestion.pdf import extract_pdf_text

__all__ = [
    "Article",
    "ArticleParagraph",
    "ArticlePoint",
    "DiagnosticCode",
    "DiagnosticSeverity",
    "Jurisdiction",
    "LawMetadata",
    "LawParseError",
    "ParseDiagnostic",
    "ParseResult",
    "ParsedLaw",
    "PdfExtraction",
    "PdfExtractionError",
    "PdfFootnote",
    "PointKind",
    "StructureHeading",
    "StructureKind",
    "UnassignedSpan",
    "extract_pdf_text",
    "normalize_text",
    "parse_law",
]
