"""Inspect how the parser reads a local law file, as text or PDF. This tool only reads its input."""

import argparse
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import pairwise
from pathlib import Path
from typing import NoReturn

from lexbh.cli_support import one_line, write
from lexbh.ingestion.models import (
    Article,
    DiagnosticCode,
    DiagnosticSeverity,
    Jurisdiction,
    ParsedLaw,
    ParseResult,
    PdfExtraction,
    PointKind,
    StructureKind,
)
from lexbh.ingestion.source import (
    DEFAULT_ENCODING,
    LawSourceError,
    build_metadata,
    glyph_replacement,
    read_law,
)

_EXIT_CLEAN = 0
_EXIT_FINDINGS = 1
_EXIT_FAILURE = 2

_MAX_EXCERPT_LENGTH = 100
_LONGEST_ARTICLE_COUNT = 5
_MAX_LISTED_GAPS = 20
_NO_VALUE = "-"


class _CliError(Exception):
    """A failure that ends the run with exit code 2."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _CliError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="python -m lexbh.ingestion.cli",
        description=(
            "Show how the LexBH parser reads a law file. A .pdf file is read from its text "
            "layer; scanned PDFs and multi-column layouts are not supported."
        ),
        allow_abbrev=False,
    )
    parser.add_argument("path", type=Path, help="text or .pdf file to inspect")
    parser.add_argument("--law-id", required=True, help="lowercase slug of the law")
    parser.add_argument("--title", required=True, help="official title of the law")
    parser.add_argument(
        "--jurisdiction",
        required=True,
        choices=[jurisdiction.value for jurisdiction in Jurisdiction],
        help="jurisdiction of the law",
    )
    parser.add_argument(
        "--encoding",
        help=f"Python codec name for text files (default: {DEFAULT_ENCODING}); not for PDFs",
    )
    parser.add_argument(
        "--replace-glyph",
        action="append",
        default=[],
        type=glyph_replacement,
        metavar="PAGE=TEXT",
        help=(
            "text of a glyph that a PDF page does not map to a character, read from the print; "
            "repeatable, in reading order for one page"
        ),
    )
    parser.add_argument("--articles", action="store_true", help="add a document outline")
    return parser


def _count_lines(source: str) -> int:
    return source.count("\n") + (1 if source and not source.endswith("\n") else 0)


def _count_non_whitespace(text: str) -> int:
    return sum(not character.isspace() for character in text)


def _count_points(article: Article) -> int:
    return sum(len(paragraph.points) for paragraph in article.paragraphs)


def _count_assigned(law: ParsedLaw) -> int:
    """Measure the spans themselves, so that a coverage gap in the parser stays visible."""
    source = law.source_text
    spans = [(0, law.preamble_end), (law.closing_start, len(source))]
    spans.extend((heading.start, heading.end) for heading in law.structure_headings)
    spans.extend((article.start, article.end) for article in law.articles)
    assigned = bytearray(len(source))
    for start, end in spans:
        assigned[start:end] = b"\x01" * (end - start)
    return sum(
        bool(flag) and not character.isspace()
        for flag, character in zip(assigned, source, strict=True)
    )


def _percentage(part: int, whole: int) -> str:
    """Round down, so that 100.00% always means complete coverage."""
    hundredths = part * 10_000 // whole
    return f"{hundredths // 100}.{hundredths % 100:02d}%"


def _excerpt(source: str, offset: int) -> str:
    return one_line(source[offset : offset + _MAX_EXCERPT_LENGTH])


def _section(title: str, rows: Iterable[str]) -> list[str]:
    return [title, *(f"  {row}" for row in rows), ""]


def _joined_or_none(values: Iterable[object]) -> str:
    return ", ".join(str(value) for value in values) or "none"


def _file_section(path: Path, encoding: str, source: str) -> list[str]:
    return _section(
        "File",
        [
            f"path: {path}",
            f"encoding: {encoding}",
            f"characters: {len(source)}",
            f"lines: {_count_lines(source)}",
        ],
    )


def _pdf_section(extraction: PdfExtraction) -> list[str]:
    return _section(
        "PDF extraction",
        [
            f"pages: {extraction.page_count}",
            f"page numbers removed: {extraction.removed_page_numbers}",
            f"empty pages: {_joined_or_none(extraction.empty_pages)}",
            "unmatched page number candidates: "
            f"{_joined_or_none(extraction.unmatched_page_number_candidates)}",
            "running lines removed: "
            + _joined_or_none(
                f"{one_line(line.text)} ({line.pages} pages)" for line in extraction.running_lines
            ),
            "glyphs replaced: "
            + _joined_or_none(
                f"page {item.page} {item.glyph!r} as {item.text!r} in {one_line(item.line)!r}"
                for item in extraction.replaced_glyphs
            ),
            f"footnotes removed: {len(extraction.footnotes)}",
            "footnote pages: "
            f"{_joined_or_none(sorted({note.page for note in extraction.footnotes}))}",
        ],
    )


def _format_missing_numbers(numbers: set[int]) -> str:
    """Describe the gaps between article numbers without expanding them."""
    gaps = [(low + 1, high - 1) for low, high in pairwise(sorted(numbers)) if high - low > 1]
    if not gaps:
        return "none"
    total = sum(last - first + 1 for first, last in gaps)
    listed = [
        str(first) if first == last else f"{first}-{last}"
        for first, last in gaps[:_MAX_LISTED_GAPS]
    ]
    hidden = len(gaps) - len(listed)
    if hidden:
        listed.append(f"+{hidden} more gaps")
    return f"{', '.join(listed)} ({total} total)"


def _articles_section(law: ParsedLaw) -> list[str]:
    articles = law.articles
    missing = _format_missing_numbers({article.number for article in articles})
    suffixed = [article.label for article in articles if article.suffix is not None]
    titled = sum(article.title is not None for article in articles)
    return _section(
        "Articles",
        [
            f"count: {len(articles)}",
            f"first: {articles[0].label}",
            f"last: {articles[-1].label}",
            f"missing numbers: {missing}",
            f"suffixed: {_joined_or_none(suffixed)}",
            f"with title: {titled}",
        ],
    )


def _paragraphs_section(law: ParsedLaw) -> list[str]:
    paragraphs = [item for article in law.articles for item in article.paragraphs]
    numbered = sum(paragraph.number is not None for paragraph in paragraphs)
    return _section(
        "Paragraphs",
        [f"numbered: {numbered}", f"unnumbered: {len(paragraphs) - numbered}"],
    )


def _points_section(law: ParsedLaw) -> list[str]:
    counts = Counter(
        point.kind
        for article in law.articles
        for paragraph in article.paragraphs
        for point in paragraph.points
    )
    return _section("Points", [f"{kind.value}: {counts[kind]}" for kind in PointKind])


def _structure_section(law: ParsedLaw) -> list[str]:
    counts = Counter(heading.kind for heading in law.structure_headings)
    return _section(
        "Structure headings", [f"{kind.value}: {counts[kind]}" for kind in StructureKind]
    )


def _coverage_section(law: ParsedLaw) -> list[str]:
    unassigned = sum(_count_non_whitespace(span.text) for span in law.unassigned)
    total = _count_non_whitespace(law.source_text)
    return _section(
        "Coverage",
        [
            f"preamble characters: {len(law.preamble)}",
            f"closing characters: {len(law.closing_text)}",
            f"unassigned spans: {len(law.unassigned)}",
            f"unassigned non-whitespace characters: {unassigned}",
            f"assigned non-whitespace characters: {_percentage(_count_assigned(law), total)}",
        ],
    )


def _diagnostics_section(result: ParseResult) -> list[str]:
    counts = Counter(item.code for item in result.diagnostics)
    rows = [f"{code.value}: {counts[code]}" for code in DiagnosticCode]
    source = result.law.source_text
    rows.extend(
        f"{item.severity.value} {item.code.value} line {item.line}: {item.message}"
        f" | {_excerpt(source, item.offset)}"
        for item in result.diagnostics
    )
    return _section("Diagnostics", rows)


def _article_measures(article: Article) -> str:
    return (
        f"paragraphs: {len(article.paragraphs)}, points: {_count_points(article)}, "
        f"characters: {len(article.text)}"
    )


def _longest_section(law: ParsedLaw) -> list[str]:
    longest = sorted(law.articles, key=lambda article: len(article.text), reverse=True)
    return _section(
        "Longest articles",
        [
            f"{article.label} | {_article_measures(article)}"
            for article in longest[:_LONGEST_ARTICLE_COUNT]
        ],
    )


def _outline_section(law: ParsedLaw) -> list[str]:
    rows = [
        (
            heading.start,
            f"[{heading.kind.value}] {heading.label or _NO_VALUE} | {heading.title or _NO_VALUE}",
        )
        for heading in law.structure_headings
    ]
    rows.extend(
        (
            article.start,
            f"{article.label} | {article.title or _NO_VALUE} | {_article_measures(article)}",
        )
        for article in law.articles
    )
    return _section("Outline", [row for _, row in sorted(rows, key=lambda item: item[0])])


def _render_report(
    result: ParseResult,
    path: Path,
    encoding: str,
    *,
    outline: bool,
    extraction: PdfExtraction | None = None,
) -> str:
    law = result.law
    lines = [
        *_file_section(path, encoding, law.source_text),
        *(_pdf_section(extraction) if extraction is not None else []),
        *_articles_section(law),
        *_paragraphs_section(law),
        *_points_section(law),
        *_structure_section(law),
        *_coverage_section(law),
        *_diagnostics_section(result),
        *_longest_section(law),
    ]
    if outline:
        lines.extend(_outline_section(law))
    return "\n".join(lines).rstrip("\n") + "\n"


def _inspect(args: argparse.Namespace) -> int:
    try:
        metadata = build_metadata(args.law_id, args.title, args.jurisdiction)
        source = read_law(args.path, metadata, args.encoding, args.replace_glyph)
    except LawSourceError as error:
        raise _CliError(str(error)) from error

    result = source.result
    report = _render_report(
        result, args.path, source.encoding, outline=args.articles, extraction=source.extraction
    )
    write(sys.stdout, report)
    has_error = any(item.severity is DiagnosticSeverity.ERROR for item in result.diagnostics)
    if has_error or result.law.unassigned or source.needs_review:
        return _EXIT_FINDINGS
    return _EXIT_CLEAN


def main(argv: Sequence[str] | None = None) -> int:
    """Run the inspection and return the process exit code."""
    try:
        return _inspect(_build_parser().parse_args(argv))
    except _CliError as error:
        write(sys.stderr, f"error: {one_line(str(error))}\n")
        return _EXIT_FAILURE
    except SystemExit:  # Raised by argparse only after it has printed --help.
        return _EXIT_CLEAN


if __name__ == "__main__":
    raise SystemExit(main())
