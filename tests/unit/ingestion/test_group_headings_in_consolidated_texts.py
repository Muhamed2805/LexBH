"""Tests for headings as unofficial consolidated texts print them. All legal text is fictional."""

import pytest

from lexbh.ingestion import DiagnosticCode, ParsedLaw, StructureKind
from tests.unit.ingestion.helpers import parse
from tests.unit.ingestion.test_adversarial import assert_covered_exactly_once
from tests.unit.ingestion.test_group_headings import lines, paths


def titles(law: ParsedLaw) -> list[str | None]:
    return [heading.title for heading in law.structure_headings]


def parsed(*rows: str) -> ParsedLaw:
    law = parse(lines(*rows)).law
    assert_covered_exactly_once(law)
    return law


# Articles


@pytest.mark.parametrize("mark", ["*", "**", " *", ".*"])
def test_asterisks_after_an_article_number_are_not_a_title(mark: str) -> None:
    law = parsed("Član 1.", "Prva odredba.", f"Član 2{mark}", "Druga odredba.")

    assert [(article.number, article.title) for article in law.articles] == [(1, None), (2, None)]


@pytest.mark.parametrize("citation", ["iz stava", "iz st. (1), (2) i", "iz stava (1) ili"])
def test_a_wrapped_paragraph_citation_is_not_a_paragraph(citation: str) -> None:
    law = parsed("Član 1.", "(1) Zvono zvoni.", f"(2) Zvono {citation}", "(3) ovog člana miruje.")

    assert [paragraph.number for paragraph in law.articles[0].paragraphs] == [1, 2]


def test_a_paragraph_after_a_finished_citation_is_a_paragraph() -> None:
    law = parsed("Član 1.", "(1) Zvono zvoni.", "(2) Kao u stavu (1)", "(3) Zvono miruje.")

    assert [paragraph.number for paragraph in law.articles[0].paragraphs] == [1, 2, 3]


# Divisions


@pytest.mark.parametrize("ending", ["Prvi tekst.", "(brisano)", "(prestao da važi)", "(брисано)"])
def test_a_division_follows_a_sentence_or_a_note_of_repeal(ending: str) -> None:
    law = parsed("Član 1.", ending, "II. PUTEVI ZVONA", "Član 2.", "Drugi tekst.")

    assert paths(law) == [[], ["II"]]
    assert law.articles[0].text == f"Član 1.\n{ending}"


@pytest.mark.parametrize(
    "citation",
    [
        '("Službeni glasnik Fiktivije", br. 1/01 i 2/02)',
        "(Službene novine Fiktivije, broj 3/03)",
        "(SLUŽBENI GLASNIK FIKTIVIJE, BROJ 5/05)",
        "(„Службени гласник Фиктивије“, број 4/04)",  # noqa: RUF001
    ],
)
def test_a_division_follows_a_gazette_citation_below_the_title(citation: str) -> None:
    law = parsed(
        "FIKTIVNI ZAKON O ZVONIMA", citation, "I - OPŠTE ODREDBE", "Član 1.", "Prvi tekst."
    )

    assert paths(law) == [["I"]]
    assert titles(law) == ["OPŠTE ODREDBE"]
    assert law.preamble == f"FIKTIVNI ZAKON O ZVONIMA\n{citation}"


@pytest.mark.parametrize(
    "note",
    [
        "(izmišljeno)",
        "(glasnik (1) zvoni)",
        "(1) Glasnik zvoni (dva puta)",
        "Kao u (Službenom glasniku 1/01) piše",
    ],
)
def test_other_words_in_parentheses_do_not_end_a_block(note: str) -> None:
    law = parsed("Član 1.", note, "II. PUTEVI ZVONA", "Član 2.", "Drugi tekst.")

    assert law.structure_headings == ()


def test_a_division_after_a_sentence_may_stand_above_a_numbered_section() -> None:
    law = parsed(
        "Član 1.",
        "Prvi tekst.",
        "V. DUŽNOSTI ZVONARA",
        "1. Opšte odredbe",
        "Član 2.",
        "Drugi tekst.",
    )

    assert paths(law) == [[], ["V", "1"]]
    assert law.structure_headings[0].kind is StructureKind.DIVISION


def test_a_numbered_section_does_not_continue_an_uppercase_title() -> None:
    law = parsed("A. ZVONA", "1. VRSTE ZVONA", "Član 1.", "Prvi tekst.")

    assert titles(law) == ["ZVONA", "VRSTE ZVONA"]


def test_section_numbers_start_again_under_another_heading() -> None:
    law = parsed(
        "I. ZVONA",
        "3. Velika zvona",
        "Član 1.",
        "Prvi tekst.",
        "II. SATOVI",
        "2. Mali satovi",
        "Član 2.",
        "Drugi tekst.",
    )

    assert paths(law) == [["I", "3"], ["II", "2"]]


# Chapters


def test_digraphs_of_transliterated_text_count_as_uppercase() -> None:
    law = parsed("GLAVA I", "ZASNIVANjE I ODžAČENjE", "Član 1.", "Prvi tekst.")

    assert titles(law) == ["ZASNIVANjE I ODžAČENjE"]


def test_other_lowercase_letters_do_not_count_as_uppercase() -> None:
    law = parsed("GLAVA I", "ZASNIVAnE", "Član 1.", "Prvi tekst.")

    assert titles(law) == [None]


def test_a_chapter_title_goes_on_after_a_connecting_word() -> None:
    law = parsed("GLAVA I", "ODGOVORNOST ZA", "IZGUBLJENA ZVONA", "Član 1.", "Prvi tekst.")

    assert titles(law) == ["ODGOVORNOST ZA IZGUBLJENA ZVONA"]
    assert law.articles[0].title is None


def test_an_uppercase_line_below_a_complete_chapter_title_is_the_article_title() -> None:
    law = parsed("GLAVA I", "ODGOVORNOST", "IZGUBLJENA ZVONA", "Član 1.", "Prvi tekst.")

    assert titles(law) == ["ODGOVORNOST"]
    assert law.articles[0].title == "IZGUBLJENA ZVONA"


# Numbered sections


def test_a_section_number_may_have_a_letter() -> None:
    law = parsed(
        "2. Zvona",
        "Član 1.",
        "Prvi tekst.",
        "2a. Dodatna zvona",
        "Član 2.",
        "Drugi tekst.",
        "3. Satovi",
        "Član 3.",
        "Treći tekst.",
    )

    assert paths(law) == [["2"], ["2a"], ["3"]]


def test_a_mixed_case_section_may_have_a_lowercase_second_line() -> None:
    law = parsed("1. Postupak za oduzimanje i", "vraćanje zvona", "Član 1.", "Prvi tekst.")

    assert titles(law) == ["Postupak za oduzimanje i vraćanje zvona"]


def test_an_uppercase_section_may_have_three_lines() -> None:
    law = parsed("1. IZRAČUNAVANJE", "VRIJEDNOSTI", "ZVONA", "Član 1.", "Prvi tekst.")

    assert titles(law) == ["IZRAČUNAVANJE VRIJEDNOSTI ZVONA"]


def test_a_section_may_stand_above_an_article_title_in_a_law_with_titles_above() -> None:
    law = parsed(
        "Naslov prvog člana",
        "Član 1.",
        "Prvi tekst.",
        "1. Popis zvona",
        "Ko popisuje zvona",
        "Član 2.",
        "Drugi tekst.",
    )

    assert paths(law) == [[], ["1"]]
    assert law.articles[1].title == "Ko popisuje zvona"


def test_a_section_above_dotted_subsections_may_repeat_a_number() -> None:
    law = parsed(
        "3. Otkaz zvonara",
        "Član 1.",
        "Prvi tekst.",
        "2. Otkaz upravitelja",
        "2.1. Razlozi za otkaz",
        "Član 2.",
        "Drugi tekst.",
        "2.2. Postupak",
        "Član 3.",
        "Treći tekst.",
    )

    assert paths(law) == [["3"], ["2", "2.1"], ["2", "2.2"]]


def test_a_dotted_subsection_belongs_to_the_section_with_its_number() -> None:
    law = parsed("1. Zvona", "Član 1.", "Prvi tekst.", "3.1. Satovi", "Član 2.", "Drugi tekst.")

    assert paths(law) == [["1"], ["1"]]
    assert law.articles[0].text.endswith("3.1. Satovi")


# Subsections with numbers in parentheses


def test_numbers_with_a_parenthesis_above_articles_are_subsections() -> None:
    law = parsed(
        "4. Osnovna prava",
        "1) Prava zvonara",
        "Član 1.",
        "Prvi tekst.",
        "2) Obaveze zvonara",
        "Član 2.",
        "Drugi tekst.",
    )

    assert paths(law) == [["4", "1"], ["4", "2"]]


@pytest.mark.parametrize("label", ["3)", "b)"])
def test_a_subsection_label_must_follow_the_one_before_it(label: str) -> None:
    law = parsed(
        "4. Osnovna prava",
        "1) Prava zvonara",
        "Član 1.",
        "Prvi tekst.",
        f"{label} Obaveze zvonara",
        "Član 2.",
        "Drugi tekst.",
    )

    assert paths(law) == [["4", "1"], ["4", "1"]]


def test_the_last_point_of_an_article_is_not_a_subsection() -> None:
    law = parsed("Član 1.", "Zvona su:", "1) veliko zvono,", "2) Malo zvono", "Član 2.", "Tekst.")

    assert law.structure_headings == ()
    assert len(law.articles[0].paragraphs[0].points) == 2


def test_a_subsection_may_stand_above_an_article_title_in_a_law_with_titles_above() -> None:
    law = parsed(
        "Naslov prvog člana",
        "Član 1.",
        "Prvi tekst.",
        "2. IMOVINA",
        "a) Imovina zvonara",
        "Povreda imovine",
        "Član 2.",
        "Drugi tekst.",
    )

    assert paths(law) == [[], ["2", "a"]]
    assert law.articles[1].title == "Povreda imovine"


def test_an_article_title_under_a_heading_may_have_three_lines() -> None:
    law = parsed("GLAVA I", "ZVONA", "Prvi red", "Drugi red", "Treći red", "Član 1.", "Tekst.")
    longer = parsed(
        "GLAVA I", "ZVONA", "Prvi red", "Drugi red", "Treći red", "Četvrti", "Član 1.", "Tekst."
    )

    assert law.articles[0].title == "Prvi red Drugi red Treći red"
    assert longer.articles[0].title is None


# Provisions of amending laws at the end of a consolidated text


def test_separate_articles_of_an_amending_law_are_closing_text() -> None:
    result = parse(
        lines(
            "Član 1.",
            "Prvi tekst.",
            "Samostalni član Zakona o izmjenama",
            "Fiktivnog zakona o zvonima",
            "(„Sl. glasnik Izmišljene zemlje”, br. 3/20)",
            "Član 1.",
            "Izmijenjeni tekst.",
        )
    )

    assert [article.number for article in result.law.articles] == [1]
    assert result.law.closing_text.startswith("Samostalni član")
    assert DiagnosticCode.DUPLICATE_ARTICLE not in {item.code for item in result.diagnostics}
    assert_covered_exactly_once(result.law)


def test_separate_articles_need_a_gazette_citation() -> None:
    law = parsed("Član 1.", "Prvi tekst.", "Samostalni član Zakona o zvonima", "Član 2.", "Tekst.")

    assert [article.number for article in law.articles] == [1, 2]
