"""Extract the text layer of a law published as a PDF.

The text is rebuilt from the positions of its lines, top to bottom, so that the reading order
follows the printed page. Printed page numbers are removed. Nothing else in the text is changed:
there is no OCR, no hyphenation repair, and no support for multi-column layouts.
"""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTComponent, LTContainer, LTPage, LTTextLine
from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect

from lexbh.ingestion.models import PdfExtraction, PdfExtractionError

# A large character margin keeps justified lines whole. A text layout without box flow keeps
# lines apart, so that this module, not pdfminer, decides the reading order.
_LAYOUT = LAParams(
    char_margin=60.0, word_margin=0.1, line_margin=0.3, boxes_flow=None, all_texts=True
)

# Lines whose baselines differ by at most this many points form one visual line.
_SAME_BASELINE_TOLERANCE = 2.5
# A gap between baselines above this many line heights starts a new block.
_BLANK_LINE_GAP_RATIO = 3.0
# Page numbers are only looked for in this share of the page height, at the top and the bottom.
_PAGE_NUMBER_MARGIN = 0.12
_PAGE_NUMBER_RE = re.compile(r"[0-9]{1,4}")
# A non-zero difference between printed and real page numbers needs this many agreeing pages.
_MIN_PAGES_FOR_OFFSET = 2

_SPACE_RUN_RE = re.compile("[ \t\N{NO-BREAK SPACE}]+")
_DAMAGE_RE = re.compile(r"\(cid:\d+\)|" + chr(0xFFFD))
_PAGE_SEPARATOR = "\n\n"


@dataclass(frozen=True)
class _VisualLine:
    text: str
    baseline: float
    height: float


@dataclass(frozen=True)
class _Page:
    number: int
    bottom: float
    height: float
    lines: tuple[_VisualLine, ...]


@dataclass(frozen=True)
class _Candidate:
    page: int
    line: _VisualLine
    offset: int


def extract_pdf_text(path: Path) -> PdfExtraction:
    """Return the text of a PDF with a text layer.

    Raises PdfExtractionError when the file cannot be read, is not a usable PDF, needs a
    password, has no text layer, or would produce damaged text.
    """
    pages = _read_pages(path)
    if not pages:
        raise PdfExtractionError(f"{path} has no pages")
    for page in pages:
        _check_damage(page)

    removed = _choose_page_numbers(pages)
    page_texts: list[str] = []
    empty_pages: list[int] = []
    for page in pages:
        kept = [line for line in page.lines if id(line) not in removed.removed_ids]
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
                    height=page.height,
                    lines=_visual_lines(page),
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
        joined = " ".join(line.get_text().strip() for line in group)
        text = _SPACE_RUN_RE.sub(" ", joined).strip()
        if text:
            height = max(line.height for line in group)
            visual.append(_VisualLine(text=text, baseline=group[0].y0, height=height))
    return tuple(visual)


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


def _candidates(page: _Page) -> list[_Candidate]:
    if not page.lines:
        return []
    edges = [page.lines[0]] if len(page.lines) == 1 else [page.lines[0], page.lines[-1]]
    found = []
    for line in edges:
        position = line.baseline - page.bottom
        in_margin = position <= page.height * _PAGE_NUMBER_MARGIN or position >= page.height * (
            1 - _PAGE_NUMBER_MARGIN
        )
        if in_margin and _PAGE_NUMBER_RE.fullmatch(line.text):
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
