"""Extract the text layer of a law published as a PDF.

The text is rebuilt from the positions of its lines, top to bottom, so that the reading order
follows the printed page. Printed page numbers, lines repeated at the edge of most pages, and
footnotes are removed, and so are the superscript numbers that refer to those footnotes. A glyph
that the PDF does not map to a character is replaced only by text that a person checked against
the print. Nothing else in the text is changed: there is no OCR, no hyphenation repair, and no
support for multi-column layouts.
"""

import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import median_low

from pdfminer.high_level import extract_pages
from pdfminer.layout import (
    LAParams,
    LTAnno,
    LTChar,
    LTComponent,
    LTContainer,
    LTCurve,
    LTPage,
    LTTextLine,
)
from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect

from lexbh.ingestion.models import (
    GlyphReplacement,
    PdfExtraction,
    PdfExtractionError,
    PdfFootnote,
    PdfReplacedGlyph,
    PdfRunningLine,
)

# A large character margin keeps justified lines whole. A text layout without box flow keeps
# lines apart, so that this module, not pdfminer, decides the reading order.
_LAYOUT = LAParams(
    char_margin=60.0, word_margin=0.1, line_margin=0.3, boxes_flow=None, all_texts=True
)

# Lines whose baselines differ by at most this many points form one visual line.
_SAME_BASELINE_TOLERANCE = 2.5
# A gap between baselines above this many line heights starts a new block.
_BLANK_LINE_GAP_RATIO = 3.0
# Page numbers and running lines are only looked for in this share of the page height, at the top
# and the bottom.
_EDGE_MARGIN = 0.12
_PAGE_NUMBER_RE = re.compile(r"[0-9]{1,4}")
# A non-zero difference between printed and real page numbers needs this many agreeing pages.
_MIN_PAGES_FOR_OFFSET = 2
# A running line has the same text on at least this many pages and on most pages of the file.
_MIN_PAGES_FOR_RUNNING_LINE = 3

# A digit is a superscript when it is smaller than this share of the largest character on its
# line and its bottom lies above the bottom of the other characters by this share of that size.
_SUPERSCRIPT_SIZE_RATIO = 0.8
_SUPERSCRIPT_RISE_RATIO = 0.15
# A footnote separator is a thin rule that starts at the left text margin and is at most this
# share of the page wide. Lines below it are footnotes when the first one opens with a
# superscript number.
_RULE_MAX_THICKNESS = 1.5
_RULE_MIN_WIDTH = 36.0
_RULE_MAX_WIDTH_RATIO = 0.5
_MARGIN_TOLERANCE = 3.0

_SPACE_RUN_RE = re.compile("[ \t\N{NO-BREAK SPACE}]+")
_DAMAGE_RE = re.compile(r"\(cid:\d+\)|" + chr(0xFFFD))
_PAGE_SEPARATOR = "\n\n"
_NOTHING: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _Piece:
    text: str
    superscript: bool


@dataclass(frozen=True)
class _VisualLine:
    """One printed line. ``segments`` holds the characters of each pdfminer line in it."""

    text: str
    baseline: float
    height: float
    top: float
    left: float
    segments: tuple[tuple[_Piece, ...], ...]


@dataclass(frozen=True)
class _Rule:
    x0: float
    x1: float
    y0: float
    y1: float


@dataclass(frozen=True)
class _Page:
    number: int
    bottom: float
    width: float
    height: float
    lines: tuple[_VisualLine, ...]
    rules: tuple[_Rule, ...]


@dataclass(frozen=True)
class _Candidate:
    page: int
    line: _VisualLine
    offset: int


def extract_pdf_text(path: Path, replacements: Sequence[GlyphReplacement] = ()) -> PdfExtraction:
    """Return the text of a PDF with a text layer.

    ``replacements`` give the text of unmapped glyphs. Raises PdfExtractionError when the file
    cannot be read, is not a usable PDF, needs a password, has no text layer, or would produce
    damaged text, and when a replacement has no unmapped glyph to replace.
    """
    pages = _read_pages(path)
    if not pages:
        raise PdfExtractionError(f"{path} has no pages")
    pages, replaced = _replace_glyphs(pages, replacements)
    for page in pages:
        _check_damage(page)

    pages, running_lines = _remove_running_lines(pages)
    removed = _choose_page_numbers(pages)
    page_texts: list[str] = []
    empty_pages: list[int] = []
    footnotes: list[PdfFootnote] = []
    for page in pages:
        kept = [line for line in page.lines if id(line) not in removed.removed_ids]
        kept, page_footnotes = _remove_footnotes(page, kept)
        footnotes.extend(page_footnotes)
        if kept:
            page_texts.append(_page_text(kept))
        else:
            empty_pages.append(page.number)

    if not page_texts:
        raise PdfExtractionError(
            f"{path} has no text layer; scanned PDFs are not supported and OCR is out of scope"
        )
    return PdfExtraction(
        text=_PAGE_SEPARATOR.join(page_texts) + "\n",
        page_count=len(pages),
        removed_page_numbers=len(removed.removed_ids),
        empty_pages=tuple(empty_pages),
        unmatched_page_number_candidates=removed.unmatched_pages,
        footnotes=tuple(footnotes),
        running_lines=running_lines,
        replaced_glyphs=replaced,
    )


def _read_pages(path: Path) -> list[_Page]:
    try:
        handle = path.open("rb")
    except OSError as error:
        raise PdfExtractionError(f"cannot read {path}: {error}") from error
    with handle:
        try:
            return [
                _Page(
                    number=number,
                    bottom=page.y0,
                    width=page.width,
                    height=page.height,
                    lines=_visual_lines(page),
                    rules=tuple(_rules(page)),
                )
                for number, page in enumerate(extract_pages(handle, laparams=_LAYOUT), 1)
            ]
        except (PDFPasswordIncorrect, PDFEncryptionError) as error:
            raise PdfExtractionError(
                f"{path} is encrypted and cannot be read without a password"
            ) from error
        except Exception as error:  # pdfminer raises many unrelated types for damaged files.
            raise PdfExtractionError(
                f"{path} is not a valid PDF or is damaged: {type(error).__name__}: {error}"
            ) from error


def _text_lines(container: LTContainer[LTComponent]) -> Iterator[LTTextLine]:
    """Yield every text line, including lines inside figures."""
    for item in container:
        if isinstance(item, LTTextLine):
            yield item
        elif isinstance(item, LTContainer):
            yield from _text_lines(item)


def _rules(container: LTContainer[LTComponent]) -> Iterator[_Rule]:
    """Yield every thin horizontal rule, including rules inside figures."""
    for item in container:
        if isinstance(item, LTCurve):
            if item.height <= _RULE_MAX_THICKNESS and item.width >= _RULE_MIN_WIDTH:
                yield _Rule(item.x0, item.x1, item.y0, item.y1)
        elif isinstance(item, LTContainer):
            yield from _rules(item)


def _visual_lines(page: LTPage) -> tuple[_VisualLine, ...]:
    lines = sorted(_text_lines(page), key=lambda line: (-round(line.y1), line.x0))
    groups: list[list[LTTextLine]] = []
    for line in lines:
        if groups and abs(groups[-1][-1].y0 - line.y0) <= _SAME_BASELINE_TOLERANCE:
            groups[-1].append(line)
        else:
            groups.append([line])

    visual: list[_VisualLine] = []
    for group in groups:
        group.sort(key=lambda line: line.x0)
        segments = _segments(group)
        text = _render(segments, _NOTHING)
        if text:
            visual.append(
                _VisualLine(
                    text=text,
                    baseline=group[0].y0,
                    height=max(line.height for line in group),
                    top=max(line.y1 for line in group),
                    left=min(line.x0 for line in group),
                    segments=segments,
                )
            )
    return tuple(visual)


def _segments(group: list[LTTextLine]) -> tuple[tuple[_Piece, ...], ...]:
    """Split each pdfminer line of a visual line into characters, marking superscript digits."""
    characters = [item for line in group for item in line if isinstance(item, LTChar)]
    largest = max((character.size for character in characters), default=0.0)
    full_size = [
        character.y0
        for character in characters
        if character.size >= largest * _SUPERSCRIPT_SIZE_RATIO
    ]
    floor = median_low(full_size) if full_size else 0.0

    def is_superscript(character: LTChar) -> bool:
        return (
            character.get_text().isdigit()
            and character.size < largest * _SUPERSCRIPT_SIZE_RATIO
            and character.y0 > floor + largest * _SUPERSCRIPT_RISE_RATIO
        )

    return tuple(
        tuple(
            _Piece(item.get_text(), isinstance(item, LTChar) and is_superscript(item))
            for item in line
            if isinstance(item, LTChar | LTAnno)
        )
        for line in group
    )


def _render(segments: tuple[tuple[_Piece, ...], ...], dropped: frozenset[str]) -> str:
    """Join the segments of a line, leaving out superscript numbers that are in ``dropped``."""
    parts: list[str] = []
    for segment in segments:
        kept: list[str] = []
        run: list[str] = []
        for piece in (*segment, _Piece("", superscript=False)):
            if piece.superscript:
                run.append(piece.text)
                continue
            if run and "".join(run) not in dropped:
                kept.extend(run)
            run = []
            kept.append(piece.text)
        parts.append("".join(kept).strip())
    return _SPACE_RUN_RE.sub(" ", " ".join(parts)).strip()


def _leading_label(line: _VisualLine) -> str | None:
    """Return the superscript number that opens a line, as in a footnote."""
    digits: list[str] = []
    for piece in line.segments[0] if line.segments else ():
        if piece.superscript:
            digits.append(piece.text)
        elif digits or not piece.text.isspace():
            break
    return "".join(digits) or None


def _crosses_text(rule: _Rule, lines: tuple[_VisualLine, ...]) -> bool:
    """Report whether a rule lies within the height of a line, as an underline does."""
    return any(line.baseline <= rule.y1 and rule.y0 <= line.top for line in lines)


def _first_footnote_line(page: _Page) -> int | None:
    """Find the first line below a footnote separator, if the page has one."""
    if not page.lines:
        return None
    margin = min(line.left for line in page.lines)
    for rule in sorted(page.rules, key=lambda item: -item.y1):
        if (
            abs(rule.x0 - margin) > _MARGIN_TOLERANCE
            or rule.x1 - rule.x0 > page.width * _RULE_MAX_WIDTH_RATIO
            or _crosses_text(rule, page.lines)
        ):
            continue
        below = next((index for index, line in enumerate(page.lines) if line.top <= rule.y0), None)
        if below is not None and _leading_label(page.lines[below]) is not None:
            return below
    return None


def _remove_footnotes(
    page: _Page, kept: list[_VisualLine]
) -> tuple[list[_VisualLine], list[PdfFootnote]]:
    """Move footnotes out of the kept lines and drop the superscript numbers that cite them.

    Page number candidates stay where they are, so that the page number rule alone decides them.
    """
    first = _first_footnote_line(page)
    if first is None:
        return kept, []
    candidates = {id(candidate.line) for candidate in _candidates(page)}
    notes = {id(line) for line in page.lines[first:] if id(line) not in candidates}

    drafts: list[tuple[str, list[str]]] = []
    for line in page.lines[first:]:
        if id(line) not in notes:
            continue
        label = _leading_label(line)
        if label is not None:
            drafts.append((label, [_render(line.segments, frozenset({label}))]))
        elif drafts:
            drafts[-1][1].append(line.text)
    labels = frozenset(label for label, _ in drafts)

    body: list[_VisualLine] = []
    for line in kept:
        if id(line) in notes:
            continue
        text = _render(line.segments, labels)
        if text:
            body.append(replace(line, text=text))
    footnotes = [
        PdfFootnote(page=page.number, label=label, text="\n".join(texts)) for label, texts in drafts
    ]
    return body, footnotes


def _replace_glyphs(
    pages: list[_Page], replacements: Sequence[GlyphReplacement]
) -> tuple[list[_Page], tuple[PdfReplacedGlyph, ...]]:
    """Put the given text in place of unmapped glyphs, page by page in reading order."""
    pending: dict[int, list[str]] = {}
    for item in replacements:
        pending.setdefault(item.page, []).append(item.text)
    replaced: list[PdfReplacedGlyph] = []
    result = []
    for page in pages:
        texts = pending.pop(page.number, [])
        lines = []
        for line in page.lines:
            glyphs: list[tuple[str, str]] = []
            segments = tuple(
                tuple(_replaced_piece(piece, texts, glyphs) for piece in segment)
                for segment in line.segments
            )
            if glyphs:
                line = replace(line, segments=segments, text=_render(segments, _NOTHING))
                replaced.extend(
                    PdfReplacedGlyph(page=page.number, glyph=glyph, text=text, line=line.text)
                    for glyph, text in glyphs
                )
            lines.append(line)
        if texts:
            raise PdfExtractionError(
                f"page {page.number} has {len(texts)} replacement(s) more than unmapped glyphs"
            )
        result.append(replace(page, lines=tuple(lines)))
    if pending:
        raise PdfExtractionError(f"the PDF has no page {min(pending)} to replace a glyph on")
    return result, tuple(replaced)


def _replaced_piece(piece: _Piece, texts: list[str], glyphs: list[tuple[str, str]]) -> _Piece:
    if not texts or not _DAMAGE_RE.fullmatch(piece.text):
        return piece
    text = texts.pop(0)
    glyphs.append((piece.text, text))
    return replace(piece, text=text)


def _check_damage(page: _Page) -> None:
    for line in page.lines:
        match = _DAMAGE_RE.search(line.text)
        if match:
            raise PdfExtractionError(
                f"page {page.number} contains an unmapped glyph {match.group()!r}; "
                "the extracted text would be damaged"
            )


@dataclass(frozen=True)
class _PageNumberChoice:
    removed_ids: frozenset[int]
    unmatched_pages: tuple[int, ...]


def _in_edge_margin(page: _Page, line: _VisualLine) -> bool:
    position = line.baseline - page.bottom
    return position <= page.height * _EDGE_MARGIN or position >= page.height * (1 - _EDGE_MARGIN)


def _edge_lines(page: _Page) -> list[_VisualLine]:
    """Return the first and the last line of a page that lie in its margin, past page numbers."""
    lines = [line for line in page.lines if not _PAGE_NUMBER_RE.fullmatch(line.text)]
    edges = lines[:1] if len(lines) == 1 else [*lines[:1], *lines[-1:]]
    return [line for line in edges if _in_edge_margin(page, line)]


def _without_trailing_running_text(line: _VisualLine, running: set[str]) -> _VisualLine:
    """Drop running text that shares its baseline with a line of the law."""
    body = next(
        (line.text.removesuffix(f" {text}") for text in running if line.text.endswith(f" {text}")),
        None,
    )
    if body is None:
        return line
    segments = line.segments
    while segments and _render(segments, _NOTHING) != body:
        segments = (*segments[:-1], segments[-1][:-1]) if segments[-1] else segments[:-1]
    return replace(line, segments=segments, text=body) if segments else line


def _remove_running_lines(
    pages: list[_Page],
) -> tuple[list[_Page], tuple[PdfRunningLine, ...]]:
    """Remove a header or footer, such as the address of the publisher, from every page edge."""
    counts = Counter(text for page in pages for text in {line.text for line in _edge_lines(page)})
    running = {
        text
        for text, count in counts.items()
        if count >= _MIN_PAGES_FOR_RUNNING_LINE and count * 2 > len(pages)
    }
    cleaned = []
    for page in pages:
        dropped = {id(line) for line in _edge_lines(page) if line.text in running}
        kept = tuple(
            _without_trailing_running_text(line, running) if _in_edge_margin(page, line) else line
            for line in page.lines
            if id(line) not in dropped
        )
        cleaned.append(replace(page, lines=kept))
    found = tuple(PdfRunningLine(text=text, pages=counts[text]) for text in sorted(running))
    return cleaned, found


def _candidates(page: _Page) -> list[_Candidate]:
    if not page.lines:
        return []
    edges = [page.lines[0]] if len(page.lines) == 1 else [page.lines[0], page.lines[-1]]
    found = []
    for line in edges:
        if _in_edge_margin(page, line) and _PAGE_NUMBER_RE.fullmatch(line.text):
            found.append(_Candidate(page.number, line, int(line.text) - page.number))
    return found


def _choose_page_numbers(pages: list[_Page]) -> _PageNumberChoice:
    """Remove the candidates that agree on one difference between printed and real numbers."""
    candidates = [candidate for page in pages for candidate in _candidates(page)]
    if not candidates:
        return _PageNumberChoice(frozenset(), ())

    counts = Counter(candidate.offset for candidate in candidates)
    offset = min(counts, key=lambda value: (-counts[value], abs(value), value))
    accepted = offset == 0 or counts[offset] >= _MIN_PAGES_FOR_OFFSET
    removed = frozenset(
        id(candidate.line) for candidate in candidates if accepted and candidate.offset == offset
    )
    unmatched = sorted(
        {candidate.page for candidate in candidates if id(candidate.line) not in removed}
    )
    return _PageNumberChoice(removed, tuple(unmatched))


def _page_text(lines: list[_VisualLine]) -> str:
    rows: list[str] = []
    previous: _VisualLine | None = None
    for line in lines:
        if previous is not None and previous.baseline - line.baseline > (
            line.height * _BLANK_LINE_GAP_RATIO
        ):
            rows.append("")
        rows.append(line.text)
        previous = line
    return "\n".join(rows)
