import pytest

from app.ingest.clean import (
    CleanJob,
    RawJob,
    Rejection,
    clean_record,
    clean_text,
    content_hash,
    duplicate_key,
    looks_english,
    source_of,
)

ENGLISH = (
    "We are looking for a developer to join our team. You will work with the rest of the "
    "engineers to build and run services that are used by customers, and you will have the "
    "chance to improve the way we work."
)


def raw(**overrides: object) -> RawJob:
    fields: dict[str, object] = {
        "external_id": "1",
        "title": "Software Engineer",
        "company": "Acme",
        "location": "Austin, TX",
        "description": ENGLISH,
        "remote": False,
    }
    return RawJob(**(fields | overrides))  # type: ignore[arg-type]


def test_markup_is_removed_and_structure_kept() -> None:
    text = clean_text("<p>Duties</p><ul><li>Build <b>APIs</b></li><li>Fix bugs</li></ul>")

    assert text == "Duties\n\n• Build APIs\n• Fix bugs"


def test_escaped_markup_and_entities_are_decoded() -> None:
    assert clean_text("&lt;p&gt;R&amp;D &amp; QA&lt;/p&gt;") == "R&D & QA"


def test_text_that_only_looks_like_a_tag_survives() -> None:
    assert clean_text("Salary <$50k and >$30k") == "Salary <$50k and >$30k"


def test_rules_and_quotes_break_lines_like_other_blocks() -> None:
    assert clean_text("one<hr>two<blockquote>three</blockquote>four") == "one\ntwo\nthree\nfour"
    assert clean_text("one<header></header>two<footer>three") == "one\n\ntwo\nthree"


def test_source_of_is_everything_before_the_last_colon() -> None:
    assert source_of("kaggle-linkedin:123") == "kaggle-linkedin"
    assert source_of("greenhouse:anthropic:456") == "greenhouse:anthropic"
    assert source_of("no-colon") == ""


def test_nul_and_invisible_characters_are_dropped() -> None:
    assert clean_text("a\x00b\u200bc\ufeffd") == "abcd"


def test_whitespace_is_normalised() -> None:
    assert clean_text("  a \t b  \r\n\r\n\r\n\r\n c\u00a0d ") == "a b\n\nc d"


def test_markdown_bold_is_removed() -> None:
    assert clean_text("**Requirements:**") == "Requirements:"


@pytest.mark.parametrize(
    "text",
    [
        "Wir suchen einen erfahrenen Entwickler für unser Team in München. Sie arbeiten mit "
        "den Kollegen zusammen und entwickeln Software für unsere Kunden in ganz Europa.",
        "Buscamos un desarrollador con experiencia para unirse a nuestro equipo en Madrid. "
        "Trabajarás con los demás ingenieros para construir servicios para nuestros clientes.",
        "我们正在寻找一名有经验的软件工程师加入我们的团队，负责设计和维护为客户提供服务的系统。"
        * 3,
    ],
)
def test_other_languages_are_not_english(text: str) -> None:
    assert not looks_english(text)


def test_english_is_english() -> None:
    assert looks_english(ENGLISH)


def test_a_good_record_is_cleaned_and_kept() -> None:
    result = clean_record(raw(title="  Software \n Engineer ", location="  "))

    assert isinstance(result, CleanJob)
    assert result.title == "Software Engineer"
    assert result.location is None


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"title": ""}, Rejection.MISSING_FIELD),
        ({"company": "  "}, Rejection.MISSING_FIELD),
        ({"external_id": ""}, Rejection.MISSING_FIELD),
        ({"description": "Short."}, Rejection.TOO_SHORT),
        ({"description": "Wir suchen einen Entwickler. " * 20}, Rejection.NOT_ENGLISH),
    ],
)
def test_bad_records_are_rejected_with_a_reason(overrides: dict[str, object], reason: str) -> None:
    assert clean_record(raw(**overrides)) == reason


def test_description_is_capped() -> None:
    result = clean_record(raw(description=(ENGLISH + " ") * 200))

    assert isinstance(result, CleanJob)
    assert len(result.description) <= 20_000


def cleaned(**overrides: object) -> CleanJob:
    result = clean_record(raw(**overrides))
    assert isinstance(result, CleanJob)
    return result


def test_duplicate_key_ignores_case_and_punctuation_but_not_content() -> None:
    original = cleaned()
    reformatted = cleaned(title="software  ENGINEER!", company="ACME,", external_id="2")
    different = cleaned(description=ENGLISH + " More.")

    assert duplicate_key(original) == duplicate_key(reformatted)
    assert duplicate_key(original) != duplicate_key(different)


def test_content_hash_covers_every_stored_field() -> None:
    variants: list[dict[str, object]] = [
        {},
        {"title": "Other"},
        {"company": "Other"},
        {"location": "Elsewhere"},
        {"remote": True},
        {"description": ENGLISH + " Changed."},
    ]

    hashes = {content_hash(cleaned(**override)) for override in variants}

    assert len(hashes) == len(variants)
