from app.embeddings.text import (
    QUERY_INSTRUCTION,
    build_embedding_text,
    build_profile_text,
    prioritize_requirements,
    spell_out,
)

POSTING = """About us
We are a friendly company that makes things.

Requirements:
- 3 years of Python
- Experience with Docker

Benefits:
- Free lunch
"""


def test_requirements_section_moves_to_the_front() -> None:
    result = prioritize_requirements(POSTING)

    assert result.startswith("Requirements:\n- 3 years of Python")
    assert "Free lunch" in result  # nothing is dropped
    assert result.index("3 years of Python") < result.index("friendly company")
    assert "Requirements:" not in result.split("\n\n", 1)[1]


def test_posting_without_a_requirements_header_is_unchanged() -> None:
    text = "We make things.\nYou will help."

    assert prioritize_requirements(text) == text


def test_header_inside_a_sentence_is_not_a_header() -> None:
    text = "Our requirements are simple: be kind.\nThat is all."

    assert prioritize_requirements(text) == text


def test_embedding_text_layout() -> None:
    text = build_embedding_text("Backend Engineer", ["Python", "Docker"], "Build APIs.")

    assert text == "Backend Engineer\nSkills: Python, Docker\nBuild APIs."


def test_skills_line_is_omitted_when_there_are_none() -> None:
    assert build_embedding_text("Nurse", [], "Care for patients.") == "Nurse\nCare for patients."


def test_profile_text_is_a_query_with_an_optional_skills_line() -> None:
    text = build_profile_text("  Backend developer. ", ["Python", "SQL"])

    assert text == QUERY_INSTRUCTION + "Backend developer."
    assert build_profile_text("x", ["SQL"], instruction=False, skills_line=True) == "Skills: SQL\nx"
    assert build_profile_text("x", [], instruction=False, skills_line=True) == "x"


def test_job_title_shorthands_are_spelled_out_before_embedding() -> None:
    assert spell_out("SDE intern") == "SDE (software development engineer) intern"
    assert build_profile_text("swe", [], instruction=False) == "swe (software engineer)"
    for unchanged in ("Sweet shop manager", "my-sde-tool", "Python developer."):
        assert spell_out(unchanged) == unchanged
