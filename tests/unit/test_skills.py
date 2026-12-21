from pathlib import Path

import pytest

from app.matching.skills import Vocabulary

VOCAB = Vocabulary.load()


def found(text: str) -> set[str]:
    return set(VOCAB.names(VOCAB.extract(text)))


def test_shipped_vocabulary_is_valid_and_sized() -> None:
    assert len(VOCAB.skills) > 250
    assert len({skill.id for skill in VOCAB.skills}) == len(VOCAB.skills)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Experience with Python, Go and Rust required", {"Python", "Go", "Rust"}),
        ("Experience in Go.", {"Go"}),
        ("C, C++, C#", {"C", "C++", "C#"}),
        ("Strong Excel skills", {"Microsoft Excel"}),
        ("Proficient with MS Excel and Microsoft Word", {"Microsoft Excel", "Microsoft Word"}),
        ("We run k8s with postgres", {"Kubernetes", "PostgreSQL"}),
        ("Built with Node.js and Express.js", {"Node.js", "Express"}),
        ("NoSQL and SQL", {"NoSQL", "SQL"}),
        ("ASP.NET and .NET Core", {".NET"}),
        (
            "Hiring an RN, LPN or CNA",
            {"Registered Nurse", "Licensed Practical Nurse", "Certified Nursing Assistant"},
        ),
        ("Python\nGo\nRust", {"Python", "Go", "Rust"}),
        ("PYTHON and Docker", {"Python", "Docker"}),
    ],
)
def test_skills_that_should_match(text: str, expected: set[str]) -> None:
    assert found(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "We expect you to go the extra mile",
        "Go to market strategy for new products",
        "Join the Go-to-market team",
        "Work in R&D",
        "C-level executives and C suite",
        "Candidates who excel at teamwork",
        "Ability to excel in a fast-paced environment",
        "Rust-resistant coating for steel",
        "The sap flows in spring",
        "Return of investment",
        "Javelin throwing",
    ],
)
def test_ordinary_prose_matches_nothing(text: str) -> None:
    assert found(text) == set()


def test_longest_match_wins_over_its_parts() -> None:
    assert found("React Native developer") == {"React Native"}
    assert found("JavaScript developer") == {"JavaScript"}
    assert found("PostgreSQL") == {"PostgreSQL"}
    assert found("GitHub Actions") == {"GitHub Actions"}
    assert found("Java and JavaScript") == {"Java", "JavaScript"}


def test_case_sensitive_terms_need_the_exact_case() -> None:
    assert found("SAP experience") == {"SAP"}
    assert found("sap experience") == set()


def test_text_whose_lowercase_changes_length_still_works() -> None:
    # "İ".lower() is two characters; offsets must still index the original text.
    assert found("İstanbul office. Skills: Python, Docker") == {"Python", "Docker"}


def test_extract_is_sorted_and_unique() -> None:
    ids = VOCAB.extract("Python Python Docker python docker")

    assert ids == sorted(set(ids))


def write_vocab(path: Path, *rows: str) -> Path:
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_version_follows_the_file(tmp_path: Path) -> None:
    a = Vocabulary.load(write_vocab(tmp_path / "a.tsv", "1\tPython\tlanguage\t\t"))
    b = Vocabulary.load(
        write_vocab(tmp_path / "b.tsv", "1\tPython\tlanguage\t\t", "2\tGo\tlanguage\t\tcs")
    )

    assert a.version != b.version
    assert a.version == Vocabulary.load(tmp_path / "a.tsv").version


@pytest.mark.parametrize(
    "rows",
    [
        ["1\tPython\tlanguage\t\t", "1\tJava\tlanguage\t\t"],  # duplicate id
        ["1\tPython\tlanguage\t\t", "2\tpython\tlanguage\t\t"],  # same term, different case
        ["1\tPython\tlanguage\tpy3\t", "2\tJava\tlanguage\tpy3\t"],  # alias reused
        ["1\tPython\tlanguage\t\tbogus"],  # unknown flag
        ["1\tPython\tlanguage"],  # too few columns
    ],
)
def test_invalid_vocabulary_is_rejected(tmp_path: Path, rows: list[str]) -> None:
    with pytest.raises(ValueError):
        Vocabulary.load(write_vocab(tmp_path / "bad.tsv", *rows))
