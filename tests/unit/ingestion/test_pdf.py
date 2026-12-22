"""Tests for PDF text extraction. Every PDF here is synthetic and all legal text is fictional."""

from collections.abc import Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError

from lexbh.ingestion import (
    GlyphReplacement,
    PdfExtraction,
    PdfExtractionError,
    PdfFootnote,
    PdfReplacedGlyph,
    PdfRunningLine,
    extract_pdf_text,
)
from tests.unit.ingestion.helpers import parse
from tests.unit.ingestion.pdf_builder import (
    CHARACTER_WIDTH,
    UNMAPPED_GLYPH,
    Item,
    Rule,
    Text,
    build_pdf,
)

BOTTOM = 40  # Baseline of a page number at the foot of the page.
TOP = 810  # Baseline of a page number at the head of the page.


def write_pdf(tmp_path: Path, pages: Sequence[Sequence[Item]], *, encrypted: bool = False) -> Path:
    path = tmp_path / "fiktivni_zakon.pdf"
    path.write_bytes(build_pdf(pages, encrypted=encrypted))
    return path


def extract(tmp_path: Path, pages: Sequence[Sequence[Item]]) -> PdfExtraction:
    return extract_pdf_text(write_pdf(tmp_path, pages))


def body(*lines: str, top: float = 700) -> list[Text]:
    """Lines with ordinary line spacing, so that no blank line appears between them."""
    return [Text(50, top - 14 * index, line) for index, line in enumerate(lines)]


def numbered_pages(printed: Sequence[str], *, y: float = BOTTOM) -> list[list[Text]]:
    return [
        [*body(f"Izmišljeni tekst stranice {index}."), Text(300, y, number)]
        for index, number in enumerate(printed, 1)
    ]


# Reading order and line building


def test_lines_drawn_out_of_order_come_out_top_to_bottom(tmp_path: Path) -> None:
    first, second, third = body("Prvi izmišljeni red.", "Drugi red.", "Treći red.")

    result = extract(tmp_path, [[third, first, second]])

    assert result.text == "Prvi izmišljeni red.\nDrugi red.\nTreći red.\n"


def test_fragments_on_one_baseline_join_left_to_right(tmp_path: Path) -> None:
    # The fragments lie too far apart for pdfminer to join them into one line, and the right
    # one sits slightly higher, so only the baseline tolerance and the left-to-right order join
    # them correctly.
    page = [Text(400, 701.5, "desno"), Text(20, 700, "lijevo")]

    assert extract(tmp_path, [page]).text == "lijevo desno\n"


def test_fragments_beyond_the_baseline_tolerance_stay_apart(tmp_path: Path) -> None:
    page = [Text(450, 700, "desno"), Text(50, 697, "lijevo")]

    assert extract(tmp_path, [page]).text == "desno\nlijevo\n"


def test_justified_spacing_collapses_to_one_space(tmp_path: Path) -> None:
    page = [Text(50, 700, "Izmišljena   odredba \N{NO-BREAK SPACE} o  zvonima.  ")]

    assert extract(tmp_path, [page]).text == "Izmišljena odredba o zvonima.\n"


def test_blank_line_appears_only_above_three_line_heights(tmp_path: Path) -> None:
    page = [
        Text(50, 700, "Prvi."),
        Text(50, 677, "Drugi, razmak 2,3 visine reda."),
        Text(50, 646, "Treći, razmak 3,1 visine reda."),
        Text(50, 616, "Četvrti, razmak tačno 3 visine reda."),
    ]

    assert extract(tmp_path, [page]).text == (
        "Prvi.\nDrugi, razmak 2,3 visine reda.\n\n"
        "Treći, razmak 3,1 visine reda.\nČetvrti, razmak tačno 3 visine reda.\n"
    )


def test_pages_are_separated_by_one_blank_line(tmp_path: Path) -> None:
    result = extract(tmp_path, [body("Prva stranica."), body("Druga stranica.")])

    assert result.text == "Prva stranica.\n\nDruga stranica.\n"
    assert result.page_count == 2


def test_text_inside_a_figure_is_kept_in_reading_order(tmp_path: Path) -> None:
    page = [
        Text(50, 700, "Iznad slike."),
        Text(50, 686, "Tekst u izmišljenoj slici.", in_figure=True),
        Text(50, 672, "Ispod slike."),
    ]

    assert extract(tmp_path, [page]).text == (
        "Iznad slike.\nTekst u izmišljenoj slici.\nIspod slike.\n"
    )


def test_bosnian_latin_and_cyrillic_letters_survive(tmp_path: Path) -> None:
    latin = "Član 1. čćžšđ ČĆŽŠĐ"
    cyrillic = "Члан 2. Ђурђевдан љњџ ЉЊЏ"

    assert extract(tmp_path, [body(latin, cyrillic)]).text == f"{latin}\n{cyrillic}\n"


# Page numbers


def test_page_numbers_at_the_bottom_are_removed(tmp_path: Path) -> None:
    result = extract(tmp_path, numbered_pages(["1", "2"]))

    assert result.text == "Izmišljeni tekst stranice 1.\n\nIzmišljeni tekst stranice 2.\n"
    assert result.removed_page_numbers == 2
    assert result.unmatched_page_number_candidates == ()


def test_page_numbers_at_the_top_are_removed(tmp_path: Path) -> None:
    result = extract(tmp_path, numbered_pages(["1", "2"], y=TOP))

    assert result.text == "Izmišljeni tekst stranice 1.\n\nIzmišljeni tekst stranice 2.\n"
    assert result.removed_page_numbers == 2


def test_printed_numbers_with_a_constant_offset_are_removed(tmp_path: Path) -> None:
    result = extract(tmp_path, numbered_pages(["11", "12", "13"]))

    assert "1" not in result.text.replace("stranice 1.", "")
    assert result.removed_page_numbers == 3
    assert result.unmatched_page_number_candidates == ()


def test_a_single_candidate_with_an_offset_stays_and_is_reported(tmp_path: Path) -> None:
    result = extract(tmp_path, numbered_pages(["5"]))

    assert result.text == "Izmišljeni tekst stranice 1.\n\n5\n"
    assert result.removed_page_numbers == 0
    assert result.unmatched_page_number_candidates == (1,)


def test_a_candidate_that_breaks_the_sequence_stays_and_is_reported(tmp_path: Path) -> None:
    result = extract(tmp_path, numbered_pages(["1", "2", "9"]))

    assert result.text.endswith("Izmišljeni tekst stranice 3.\n\n9\n")
    assert result.removed_page_numbers == 2
    assert result.unmatched_page_number_candidates == (3,)


def test_tied_offsets_prefer_the_smallest_difference(tmp_path: Path) -> None:
    result = extract(tmp_path, numbered_pages(["11", "12", "3", "4"]))

    assert result.removed_page_numbers == 2
    assert result.unmatched_page_number_candidates == (1, 2)


def test_a_bare_number_in_the_middle_of_a_page_stays(tmp_path: Path) -> None:
    page = [
        *body("Izmišljeni tekst."),
        Text(300, 400, "5"),
        Text(50, 300, "Kraj."),
        Text(300, 40, "1"),
    ]

    result = extract(tmp_path, [page])

    assert result.text == "Izmišljeni tekst.\n\n5\n\nKraj.\n"
    assert result.removed_page_numbers == 1


def test_a_number_in_the_margin_that_is_not_an_edge_line_stays(tmp_path: Path) -> None:
    page = [
        Text(50, TOP, "FIKTIVNI ZAKON"),
        Text(300, 795, "7"),
        *body("Izmišljeni tekst."),
        Text(300, BOTTOM, "1"),
    ]

    result = extract(tmp_path, [page])

    assert result.text == "FIKTIVNI ZAKON\n7\n\nIzmišljeni tekst.\n"
    assert result.removed_page_numbers == 1
    assert result.unmatched_page_number_candidates == ()


def test_a_number_outside_the_margins_is_not_a_candidate(tmp_path: Path) -> None:
    page = [*body("Izmišljeni tekst."), Text(300, 120, "1")]

    result = extract(tmp_path, [page])

    assert result.text == "Izmišljeni tekst.\n\n1\n"
    assert result.unmatched_page_number_candidates == ()


def test_a_number_with_five_digits_is_not_a_candidate(tmp_path: Path) -> None:
    result = extract(tmp_path, numbered_pages(["10001"]))

    assert result.text.endswith("\n10001\n")
    assert result.unmatched_page_number_candidates == ()


# Empty pages


def test_an_empty_page_in_the_middle_is_reported(tmp_path: Path) -> None:
    first, _, third = numbered_pages(["1", "2", "3"])

    result = extract(tmp_path, [first, [], third])

    assert result.text == "Izmišljeni tekst stranice 1.\n\nIzmišljeni tekst stranice 3.\n"
    assert result.empty_pages == (2,)
    assert result.page_count == 3


def test_a_page_with_only_its_number_counts_as_empty(tmp_path: Path) -> None:
    first, _ = numbered_pages(["1", "2"])

    result = extract(tmp_path, [first, [Text(300, BOTTOM, "2")]])

    assert result.text == "Izmišljeni tekst stranice 1.\n"
    assert result.empty_pages == (2,)
    assert result.removed_page_numbers == 2


# Failures


def test_pdf_without_any_text_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PdfExtractionError, match=r"no text layer.*OCR"):
        extract(tmp_path, [[], []])


def test_pdf_without_pages_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PdfExtractionError, match="has no pages"):
        extract(tmp_path, [])


@pytest.mark.parametrize(
    "data",
    [b"%PDF-1.4\n" + b"\x00\xff" * 50, "Ovo nije PDF, nego izmišljeni tekst.".encode()],
)
def test_damaged_or_foreign_file_is_rejected(data: bytes, tmp_path: Path) -> None:
    path = tmp_path / "fiktivni_zakon.pdf"
    path.write_bytes(data)

    with pytest.raises(PdfExtractionError, match="not a valid PDF") as caught:
        extract_pdf_text(path)
    assert caught.value.__cause__ is not None


def test_truncated_pdf_is_rejected(tmp_path: Path) -> None:
    data = build_pdf([body("Izmišljeni tekst.")])
    path = tmp_path / "fiktivni_zakon.pdf"
    path.write_bytes(data[: len(data) // 3])

    with pytest.raises(PdfExtractionError):
        extract_pdf_text(path)


@pytest.mark.parametrize("name", ["nepostojeci.pdf", ""])
def test_missing_file_or_directory_is_rejected(name: str, tmp_path: Path) -> None:
    with pytest.raises(PdfExtractionError, match="cannot read") as caught:
        extract_pdf_text(tmp_path / name)
    assert isinstance(caught.value.__cause__, OSError)


def test_encrypted_pdf_is_rejected(tmp_path: Path) -> None:
    path = write_pdf(tmp_path, [body("Izmišljeni tajni tekst.")], encrypted=True)

    with pytest.raises(PdfExtractionError, match="encrypted") as caught:
        extract_pdf_text(path)
    assert caught.value.__cause__ is not None


def test_unmapped_glyph_is_rejected_with_its_page(tmp_path: Path) -> None:
    pages = [body("Izmišljeni tekst."), body(f"Oštećen {UNMAPPED_GLYPH} znak.")]

    with pytest.raises(PdfExtractionError, match=r"page 2 .*\(cid:\d+\)"):
        extract(tmp_path, pages)


def test_replacement_character_is_rejected_with_its_page(tmp_path: Path) -> None:
    pages = [body("Izmišljeni tekst."), body(f"Oštećen {chr(0xFFFD)} znak.")]

    with pytest.raises(PdfExtractionError, match="page 2 contains an unmapped glyph"):
        extract(tmp_path, pages)


# Unmapped glyphs replaced by checked text


def fix(page: int, text: str) -> GlyphReplacement:
    return GlyphReplacement(page=page, text=text)


def test_replacements_fill_unmapped_glyphs_in_reading_order(tmp_path: Path) -> None:
    pages = [
        body("Izmišljeni tekst."),
        body(f"Prvo zv{UNMAPPED_GLYPH}no.", f"Drugo {chr(0xFFFD)}vono."),
    ]
    path = write_pdf(tmp_path, pages)

    extraction = extract_pdf_text(path, [fix(2, "o"), fix(2, "z")])

    assert extraction.text == "Izmišljeni tekst.\n\nPrvo zvono.\nDrugo zvono.\n"
    assert [(item.page, item.text, item.line) for item in extraction.replaced_glyphs] == [
        (2, "o", "Prvo zvono."),
        (2, "z", "Drugo zvono."),
    ]
    assert extraction.replaced_glyphs[0].glyph.startswith("(cid:")
    assert extraction.replaced_glyphs[1] == PdfReplacedGlyph(
        page=2, glyph=chr(0xFFFD), text="z", line="Drugo zvono."
    )


def test_a_replacement_applies_only_to_its_own_page(tmp_path: Path) -> None:
    pages = [body(f"Prvo zv{UNMAPPED_GLYPH}no."), body(f"Drugo zv{UNMAPPED_GLYPH}no.")]

    with pytest.raises(PdfExtractionError, match="page 2 contains an unmapped glyph"):
        extract_pdf_text(write_pdf(tmp_path, pages), [fix(1, "o")])


def test_a_glyph_without_replacement_is_still_rejected(tmp_path: Path) -> None:
    pages = [body(f"Prvo zv{UNMAPPED_GLYPH}no {UNMAPPED_GLYPH}.")]

    with pytest.raises(PdfExtractionError, match="page 1 contains an unmapped glyph"):
        extract_pdf_text(write_pdf(tmp_path, pages), [fix(1, "o")])


def test_a_replacement_without_a_glyph_is_rejected(tmp_path: Path) -> None:
    pages = [body(f"Prvo zv{UNMAPPED_GLYPH}no."), body("Drugo zvono.")]
    path = write_pdf(tmp_path, pages)

    with pytest.raises(PdfExtractionError, match="page 1 has 1 replacement"):
        extract_pdf_text(path, [fix(1, "o"), fix(1, "a")])
    with pytest.raises(PdfExtractionError, match="page 2 has 1 replacement"):
        extract_pdf_text(path, [fix(1, "o"), fix(2, "a")])
    with pytest.raises(PdfExtractionError, match="no page 3"):
        extract_pdf_text(path, [fix(1, "o"), fix(3, "a")])


def test_a_replacement_that_is_itself_damaged_is_rejected(tmp_path: Path) -> None:
    pages = [body(f"Prvo zv{UNMAPPED_GLYPH}no.")]

    with pytest.raises(PdfExtractionError, match="page 1 contains an unmapped glyph"):
        extract_pdf_text(write_pdf(tmp_path, pages), [fix(1, chr(0xFFFD))])


@pytest.mark.parametrize(
    ("page", "text"), [(0, "a"), (1, ""), (1, "a b"), (1, "a\n"), (1, "abcdefghi")]
)
def test_a_replacement_needs_a_page_and_short_text(page: int, text: str) -> None:
    with pytest.raises(ValidationError):
        GlyphReplacement(page=page, text=text)


# Whole documents


def test_extraction_is_deterministic(tmp_path: Path) -> None:
    path = write_pdf(tmp_path, numbered_pages(["1", "2", "3"]))

    assert extract_pdf_text(path) == extract_pdf_text(path)


def test_fictional_law_across_two_pages_parses_into_articles(tmp_path: Path) -> None:
    pages = [
        [
            Text(50, 780, "FIKTIVNI ZAKON O PROBI"),
            *body("Član 1.", "(1) Prva izmišljena odredba.", "(2) Druga izmišljena odredba"),
            Text(300, BOTTOM, "1"),
        ],
        [
            Text(50, 780, "koja se nastavlja na drugoj stranici."),
            *body("Član 2.", "Izmišljena završna odredba.", top=740),
            Text(300, BOTTOM, "2"),
        ],
    ]

    result = parse(extract(tmp_path, pages).text)

    first, second = result.law.articles
    assert [paragraph.number for paragraph in first.paragraphs] == [1, 2]
    assert first.paragraphs[1].text.endswith("nastavlja na drugoj stranici.")
    assert second.text == "Član 2.\nIzmišljena završna odredba."
    assert result.law.unassigned == ()
    assert result.diagnostics == ()


# Footnotes

SEPARATOR = Rule(50, 194, 150)  # Starts at the left margin of body(), like a printed separator.


def superscript(x: float, baseline: float, digits: str) -> Text:
    """A small raised number, as printed for a footnote reference."""
    return Text(x, baseline + 4, digits, size=6)


def after(x: float, text: str, size: float = 10) -> float:
    """Return where a run of text drawn at ``x`` ends."""
    return x + len(text) * CHARACTER_WIDTH / 1000 * size


def note(baseline: float, label: str, text: str) -> list[Text]:
    """A footnote line that opens with its superscript number."""
    return [superscript(50, baseline, label), Text(after(50, label, 6), baseline, text)]


TITLE = "Izmišljeni zakon o zvonima"
FOOTNOTE_PAGE: list[Item] = [
    Text(50, 700, TITLE),
    superscript(after(50, TITLE), 700, "1"),
    *body("Član 1.", "Izmišljena odredba.", top=686),
    SEPARATOR,
    *note(130, "1", "Izmišljena napomena o izvoru"),
    Text(50, 116, "koja ima dva reda."),
]


def test_footnote_below_a_separator_is_removed_and_reported(tmp_path: Path) -> None:
    result = extract(tmp_path, [FOOTNOTE_PAGE])

    assert result.text == f"{TITLE}\nČlan 1.\nIzmišljena odredba.\n"
    assert result.footnotes == (
        PdfFootnote(page=1, label="1", text="Izmišljena napomena o izvoru\nkoja ima dva reda."),
    )


@pytest.mark.parametrize(
    "digit",
    [
        Text(after(50, TITLE), 700, "1", size=6),
        Text(after(50, TITLE), 704, "1"),
    ],
    ids=["small-on-the-baseline", "raised-full-size"],
)
def test_digit_must_be_small_and_raised_to_cite_a_footnote(tmp_path: Path, digit: Text) -> None:
    page = [digit if item == FOOTNOTE_PAGE[1] else item for item in FOOTNOTE_PAGE]

    result = extract(tmp_path, [page])

    assert result.text.startswith(f"{TITLE}1\nČlan 1.\n")
    assert [footnote.label for footnote in result.footnotes] == ["1"]


def test_superscript_that_cites_no_footnote_stays(tmp_path: Path) -> None:
    text = "Površina je 20 m"
    page: list[Item] = [
        Text(50, 700, text),
        superscript(after(50, text), 700, "2"),
        *[item for item in FOOTNOTE_PAGE if not (isinstance(item, Text) and item.y >= 700)],
    ]

    result = extract(tmp_path, [page])

    assert result.text.startswith("Površina je 20 m2\nČlan 1.\n")
    assert [footnote.label for footnote in result.footnotes] == ["1"]


def test_several_footnotes_on_one_page_are_split_by_their_numbers(tmp_path: Path) -> None:
    page: list[Item] = [
        *body("Prva izmišljena odredba.", "Druga izmišljena odredba."),
        SEPARATOR,
        *note(130, "1", "Prva napomena"),
        Text(50, 116, "u dva reda."),
        *note(102, "2", "Druga napomena."),
    ]

    result = extract(tmp_path, [page])

    assert result.text == "Prva izmišljena odredba.\nDruga izmišljena odredba.\n"
    assert [(item.label, item.text) for item in result.footnotes] == [
        ("1", "Prva napomena\nu dva reda."),
        ("2", "Druga napomena."),
    ]


def test_underline_is_not_a_footnote_separator(tmp_path: Path) -> None:
    page: list[Item] = [
        Text(50, 700, "Podvučena izmišljena odredba."),
        Rule(50, 194, 699),
        *note(686, "1", "Red koji počinje malim brojem."),
    ]

    result = extract(tmp_path, [page])

    assert result.footnotes == ()
    assert result.text == "Podvučena izmišljena odredba.\n1Red koji počinje malim brojem.\n"


def test_separator_needs_a_footnote_number_below_it(tmp_path: Path) -> None:
    page: list[Item] = [*body("Izmišljena odredba."), SEPARATOR, Text(50, 130, "Obična napomena.")]

    result = extract(tmp_path, [page])

    assert result.footnotes == ()
    assert result.text.endswith("Izmišljena odredba.\n\nObična napomena.\n")


@pytest.mark.parametrize(
    "rule",
    [
        Rule(200, 344, 150),  # Not at the left margin.
        Rule(50, 400, 150),  # Wider than half of the page.
        Rule(50, 194, 150, thickness=2),  # Too thick for a separator.
        Rule(50, 80, 150),  # Too short for a separator.
    ],
)
def test_other_rules_are_not_footnote_separators(rule: Rule, tmp_path: Path) -> None:
    page: list[Item] = [*body("Izmišljena odredba."), rule, *note(130, "1", "Napomena.")]

    result = extract(tmp_path, [page])

    assert result.footnotes == ()
    assert result.text.endswith("\n1Napomena.\n")


def test_separator_close_to_the_left_margin_is_accepted(tmp_path: Path) -> None:
    page: list[Item] = [
        *body("Izmišljena odredba."),
        Rule(52, 196, 150),
        *note(130, "1", "Napomena."),
    ]

    result = extract(tmp_path, [page])

    assert [item.text for item in result.footnotes] == ["Napomena."]


def test_page_number_below_a_footnote_is_still_a_page_number(tmp_path: Path) -> None:
    pages = [[*FOOTNOTE_PAGE, Text(300, BOTTOM, str(number))] for number in (1, 2)]

    result = extract(tmp_path, pages)

    assert result.removed_page_numbers == 2
    assert [(item.page, item.text) for item in result.footnotes] == [
        (1, "Izmišljena napomena o izvoru\nkoja ima dva reda."),
        (2, "Izmišljena napomena o izvoru\nkoja ima dva reda."),
    ]
    assert result.text.count(TITLE) == 2
    assert "napomena" not in result.text


# Running lines


ADDRESS = "https://izmisljeni-izdavac.test"


def test_a_line_at_the_edge_of_most_pages_is_removed_and_reported(tmp_path: Path) -> None:
    pages = [[*body(f"Tekst stranice {page}."), Text(50, BOTTOM, ADDRESS)] for page in (1, 2, 3)]

    result = extract(tmp_path, pages)

    assert result.text == "Tekst stranice 1.\n\nTekst stranice 2.\n\nTekst stranice 3.\n"
    assert result.running_lines == (PdfRunningLine(text=ADDRESS, pages=3),)


def test_a_header_is_removed(tmp_path: Path) -> None:
    pages = [[Text(50, TOP, ADDRESS), *body(f"Tekst stranice {page}.")] for page in (1, 2, 3)]

    assert ADDRESS not in extract(tmp_path, pages).text


def test_a_running_line_may_stand_above_or_below_a_page_number(tmp_path: Path) -> None:
    pages = [
        [*body("Tekst."), Text(50, BOTTOM + 14, ADDRESS), Text(300, BOTTOM, str(page))]
        for page in (1, 2, 3)
    ]

    result = extract(tmp_path, pages)

    assert result.text == "Tekst.\n\nTekst.\n\nTekst.\n"
    assert result.removed_page_numbers == 3


@pytest.mark.parametrize(
    ("with_line", "without_line"),
    [(2, 0), (3, 3)],
    ids=["fewer than three pages", "not more than half of the pages"],
)
def test_a_line_on_too_few_pages_stays(with_line: int, without_line: int, tmp_path: Path) -> None:
    pages: list[list[Text]] = [
        [*body(f"Tekst {page}."), Text(50, BOTTOM, ADDRESS)] for page in range(with_line)
    ]
    pages += [body(f"Drugi tekst {page}.") for page in range(without_line)]

    result = extract(tmp_path, pages)

    assert result.text.count(ADDRESS) == with_line
    assert result.running_lines == ()


def test_the_same_line_outside_the_margins_stays(tmp_path: Path) -> None:
    pages = [body("Isti izmišljeni red.", f"Tekst stranice {page}.") for page in (1, 2, 3)]

    result = extract(tmp_path, pages)

    assert result.text.count("Isti izmišljeni red.") == 3
    assert result.running_lines == ()


def test_a_running_line_inside_the_page_stays(tmp_path: Path) -> None:
    pages = [[*body("Tekst."), Text(50, BOTTOM, ADDRESS)] for _ in range(3)]
    pages[1].insert(0, Text(50, 400, ADDRESS))

    assert extract(tmp_path, pages).text.count(ADDRESS) == 1


def test_a_running_line_beside_text_is_removed_from_that_line(tmp_path: Path) -> None:
    pages = [[*body("Tekst."), Text(50, BOTTOM, ADDRESS)] for _ in range(3)]
    pages[1].extend([Text(50, 800, "Zadnja riječ."), Text(300, 800, ADDRESS)])
    pages[1].append(Text(50, 785, "Sljedeći red."))

    result = extract(tmp_path, pages)

    assert "Zadnja riječ.\nSljedeći red." in result.text
    assert ADDRESS not in result.text
