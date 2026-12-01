"""Tests for headings that group articles, appendices of consolidated texts, and quote styles.

All legal text and every gazette in these tests is fictional.
"""

# ruff: noqa: RUF001

import pytest

from lexbh.ingestion import DiagnosticCode, ParsedLaw, StructureKind
from tests.unit.ingestion.helpers import parse
from tests.unit.ingestion.test_adversarial import assert_covered_exactly_once


def paths(law: ParsedLaw) -> list[list[str]]:
    return [[heading.label for heading in article.structure_path] for article in law.articles]


def kinds(law: ParsedLaw) -> list[list[StructureKind]]:
    return [[heading.kind for heading in article.structure_path] for article in law.articles]


def lines(*rows: str) -> str:
    return "\n".join(rows)


# Numbered sections: "1. Title" directly above an article


def test_numbered_titles_above_articles_are_sections() -> None:
    result = parse(
        lines(
            "I - OPĆE ODREDBE",
            "1. Predmet zakona",
            "Član 1.",
            "Ovim zakonom uređuju se izmišljena zvona.",
            "2. Značenje izraza",
            "Član 2.",
            "Izrazi su izmišljeni.",
            "Član 3.",
            "Izrazi vrijede samo ovdje.",
            "II - POSEBNE ODREDBE",
            "1. Zvonjenje",
            "Član 4.",
            "Zvoni se u izmišljeno vrijeme.",
        )
    )
    law = result.law

    assert result.diagnostics == ()
    assert paths(law) == [["I", "1"], ["I", "2"], ["I", "2"], ["II", "1"]]
    assert {heading.kind for heading in law.structure_headings} == {
        StructureKind.DIVISION,
        StructureKind.SECTION,
    }
    assert law.articles[0].structure_path[-1].title == "Predmet zakona"
    assert law.articles[0].text == "Član 1.\nOvim zakonom uređuju se izmišljena zvona."
    assert_covered_exactly_once(law)


def test_section_numbering_never_goes_back() -> None:
    law = parse(
        lines(
            "1. Prvi odjeljak",
            "Član 1.",
            "Prva odredba.",
            "2. Drugi odjeljak",
            "Član 2.",
            "Druga odredba.",
            "2. Ponovljeni odjeljak",
            "Član 3.",
            "Treća odredba.",
        )
    ).law

    assert [heading.label for heading in law.structure_headings] == ["1", "2"]
    assert law.articles[1].text.endswith("2. Ponovljeni odjeljak")
    assert_covered_exactly_once(law)


@pytest.mark.parametrize(
    "text",
    [
        lines("Član 1.", "Zvona su:", "1. Gradska zvona", "Član 2.", "Druga."),
        lines("Član 1.", "Zvona su:", "1. gradska zvona;", "2. Seoska zvona", "Član 2.", "Druga."),
        lines("Član 1.", "Prva.", "1. Gradska zvona.", "Član 2.", "Druga."),
        lines("Član 1.", "Prva.", "1. gradska zvona", "Član 2.", "Druga."),
        lines("Član 1.", "Prva.", "1. Gradska zvona", "Tekst odredbe.", "Član 2.", "Druga."),
    ],
    ids=["after-colon", "after-semicolon", "sentence", "lowercase", "not-above-article"],
)
def test_numbered_lines_in_a_body_are_not_sections(text: str) -> None:
    law = parse(text).law

    assert law.structure_headings == ()
    assert [article.number for article in law.articles] == [1, 2]
    assert_covered_exactly_once(law)


# Lettered headings: "A. TITLE"


def test_lettered_heading_above_a_division_is_a_subpart() -> None:
    result = parse(
        lines(
            "PRVI DIO - PRAVNI LIJEKOVI",
            "A. REDOVNI LIJEKOVI",
            "I - ŽALBA",
            "Član 1.",
            "Prva.",
            "B. VANREDNI LIJEKOVI",
            "II - OBNOVA",
            "Član 2.",
            "Druga.",
        )
    )

    assert result.diagnostics == ()
    assert paths(result.law) == [["PRVI DIO", "A", "I"], ["PRVI DIO", "B", "II"]]
    assert kinds(result.law)[0] == [
        StructureKind.PART,
        StructureKind.SUBPART,
        StructureKind.DIVISION,
    ]
    assert result.law.articles[0].structure_path[1].title == "REDOVNI LIJEKOVI"


def test_lettered_heading_inside_a_division_is_a_chapter() -> None:
    law = parse(
        lines(
            "I - POSTUPAK",
            "A. OPĆA NAČELA",
            "1. Zajedničke odredbe",
            "Član 1.",
            "Prva.",
            "B. DOKAZIVANJE",
            "Član 2.",
            "Druga.",
            "II - RJEŠENJE",
            "Član 3.",
            "Treća.",
        )
    ).law

    assert law.structure_headings[0].title == "POSTUPAK"
    assert kinds(law) == [
        [StructureKind.DIVISION, StructureKind.CHAPTER, StructureKind.SECTION],
        [StructureKind.DIVISION, StructureKind.CHAPTER],
        [StructureKind.DIVISION],
    ]
    assert_covered_exactly_once(law)


def test_lettered_line_that_ends_a_sentence_stays_in_the_body() -> None:
    law = parse(lines("Član 1.", "Prva.", "A. OPĆA NAČELA.", "Član 2.", "Druga.")).law

    assert law.structure_headings == ()
    assert "A. OPĆA NAČELA." in law.articles[0].text


def test_lettered_line_in_mixed_case_is_not_a_structure_heading() -> None:
    law = parse(lines("Član 1.", "Prva.", "A. Opća načela", "Član 2.", "Druga.")).law

    assert law.structure_headings == ()


def test_lettered_line_that_continues_a_sentence_stays_in_the_body() -> None:
    law = parse(lines("Član 1.", "Odredba važi za", "A. KATEGORIJU", "Član 2.", "Druga.")).law

    assert law.structure_headings == ()
    assert law.articles[0].text.endswith("A. KATEGORIJU")


def test_lettered_heading_needs_a_heading_or_article_below() -> None:
    law = parse(lines("Član 1.", "Prva.", "A. OPĆA NAČELA", "Tekst.", "Član 2.", "Druga.")).law

    assert law.structure_headings == ()
    assert "A. OPĆA NAČELA" in law.articles[0].text


# Lettered subsections: "a) Title" directly above an article


def test_lettered_titles_above_articles_are_subsections() -> None:
    result = parse(
        lines(
            "1. Dostava",
            "a) Dostava zastupniku",
            "Član 1.",
            "Prva.",
            "b) Dostava ustanovama i drugim",
            "pravnim osobama",
            "Član 2.",
            "Druga.",
            "c) Odbijanje prijema",
            "Član 3.",
            "Treća.",
            "2. Rokovi",
            "a) Računanje rokova",
            "Član 4.",
            "Četvrta.",
        )
    )
    law = result.law

    assert result.diagnostics == ()
    assert [
        (heading.label, heading.title)
        for heading in law.structure_headings
        if heading.kind is StructureKind.SUBSECTION
    ] == [
        ("a", "Dostava zastupniku"),
        ("b", "Dostava ustanovama i drugim pravnim osobama"),
        ("c", "Odbijanje prijema"),
        ("a", "Računanje rokova"),
    ]
    assert paths(law) == [["1", "a"], ["1", "b"], ["1", "c"], ["2", "a"]]
    assert law.articles[0].text == "Član 1.\nPrva."
    assert_covered_exactly_once(law)


def test_subsection_letters_restart_after_another_heading() -> None:
    law = parse(
        lines(
            "1. Dostava",
            "a) Dostava zastupniku",
            "Član 1.",
            "Prva.",
            "b) Dostava osobama",
            "Član 2.",
            "Druga.",
            "2. Rokovi",
            "c) Računanje rokova",
            "Član 3.",
            "Treća.",
        )
    ).law

    subsections = [
        heading.label
        for heading in law.structure_headings
        if heading.kind is StructureKind.SUBSECTION
    ]
    assert subsections == ["a", "b"]


def test_cyrillic_subsections_follow_the_cyrillic_alphabet() -> None:
    law = parse(
        lines(
            "а) Достава",
            "Члан 1.",
            "Прва.",
            "б) Пријем",
            "Члан 2.",
            "Друга.",
            "в) Одбијање",
            "Члан 3.",
            "Трећа.",
        )
    ).law

    assert paths(law) == [["а"], ["б"], ["в"]]


@pytest.mark.parametrize(
    "text",
    [
        lines("Član 1.", "Prva.", "c) Odbijanje prijema", "Član 2.", "Druga."),
        lines("Član 1.", "Zvona su:", "a) Gradska zvona", "Član 2.", "Druga."),
        lines("Član 1.", "Prva.", "a) Dostava", "prvi red", "drugi red", "Član 2.", "Druga."),
        lines("Član 1.", "Prva.", "a) Dostava.", "Član 2.", "Druga."),
        lines("Član 1.", "Prva.", "a) Dostava", "ide poštom.", "Član 2.", "Druga."),
    ],
    ids=["skipped-letter", "after-colon", "three-lines", "sentence", "second-line-sentence"],
)
def test_lettered_lines_in_a_body_are_not_subsections(text: str) -> None:
    law = parse(text).law

    assert law.structure_headings == ()
    assert [article.number for article in law.articles] == [1, 2]


# Roman divisions


def test_roman_division_directly_below_a_part_is_found() -> None:
    law = parse(lines("PRVI DIO", "I - OPĆE ODREDBE", "Član 1.", "Prva.")).law

    assert kinds(law) == [[StructureKind.PART, StructureKind.DIVISION]]
    assert law.structure_headings[0].title is None


def test_letter_spaced_division_title_is_one_word() -> None:
    law = parse(lines("XIV - Ž A L B A", "Član 1.", "Prva.")).law

    assert law.structure_headings[0].title == "ŽALBA"


# Appendix of amending-law provisions after a consolidated text


@pytest.mark.parametrize(
    ("separator", "citation"),
    [
        ("***", "“Službeni glasnik Izmišljene države“, broj 1/30"),
        ("* * *", '"Službeni list Izmišljene države", br. 1/30'),
        ("***", "„Službene novine Izmišljene države“, broj 1/30"),
        ("***", "Службени гласник Измишљене државе, број 1/30"),
    ],
)
def test_appendix_after_asterisks_and_a_gazette_citation_is_closing_text(
    separator: str, citation: str
) -> None:
    result = parse(
        lines(
            "Član 1.",
            "Prva.",
            "Član 2.",
            "Ovaj zakon stupa na snagu osmog dana.",
            separator,
            citation,
            "Član 3.",
            "Ovaj zakon stupa na snagu odmah.",
            separator,
            citation.replace("1/30", "2/31"),
            "Član 2.",
            "Ovaj zakon stupa na snagu odmah.",
        )
    )
    law = result.law

    assert [article.label for article in law.articles] == ["Član 1", "Član 2"]
    assert law.articles[-1].text == "Član 2.\nOvaj zakon stupa na snagu osmog dana."
    assert law.closing_text.startswith(f"{separator}\n{citation}\nČlan 3.")
    assert DiagnosticCode.DUPLICATE_ARTICLE not in {item.code for item in result.diagnostics}
    assert_covered_exactly_once(law)


def test_asterisks_without_a_gazette_citation_stay_in_the_article() -> None:
    law = parse(lines("Član 1.", "Prva.", "***", "Nastavak.", "", "Član 2.", "Druga.")).law

    assert [article.number for article in law.articles] == [1, 2]
    assert "***" in law.articles[0].text
    assert law.closing_text == ""


# Quotations that open and close with the same mark “


def test_gazette_citation_quoted_with_one_mark_is_closed() -> None:
    result = parse(
        lines(
            "Član 1.",
            "Zakon je objavljen u",
            "“Službeni glasnik Izmišljene države“, broj 1/30, i važi odmah.",
        )
    )

    assert result.diagnostics == ()


def test_quotation_that_closes_with_the_opening_mark_protects_its_lines() -> None:
    result = parse(
        lines(
            "Član 1.",
            "U članu 5. dodaje se novi član koji glasi:",
            "“Član 5a.",
            "Izmišljena nova odredba.“",
            "Član 2.",
            "Druga.",
        )
    )

    assert [article.label for article in result.law.articles] == ["Član 1", "Član 2"]
    assert [item.code for item in result.diagnostics] == [DiagnosticCode.QUOTED_HEADING]
