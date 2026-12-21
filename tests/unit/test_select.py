import csv
import random
from pathlib import Path

import pytest

from app.ingest.select import select_jobs
from app.ingest.sources import SourceFormatError, read_kaggle_linkedin

HEADER = ["job_id", "company_name", "title", "description", "location", "remote_allowed"]


def description(i: int) -> str:
    return (
        f"Opening {i}. We are looking for a person to join our team and work with the rest of "
        "the staff on projects that are important to our customers and to the community we serve."
    )


def write_csv(path: Path, rows: list[list[str]], header: list[str] = HEADER) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def good_rows(count: int) -> list[list[str]]:
    return [
        [
            f"{1000 + i}.0",
            f"Company {i}",
            f"Role {i}",
            description(i),
            "Austin, TX",
            "1.0" if i % 2 else "",
        ]
        for i in range(count)
    ]


def select(path: Path, limit: int = 100, seed: int = 1):  # type: ignore[no-untyped-def]
    return select_jobs(lambda: read_kaggle_linkedin(path), limit=limit, seed=seed)


def test_reader_normalises_ids_and_remote(tmp_path: Path) -> None:
    jobs = list(read_kaggle_linkedin(write_csv(tmp_path / "p.csv", good_rows(2))))

    assert [j.external_id for j in jobs] == ["kaggle-linkedin:1000", "kaggle-linkedin:1001"]
    assert [j.remote for j in jobs] == [False, True]


def test_missing_columns_fail_with_the_columns_found(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "p.csv", [], header=["id", "name"])

    with pytest.raises(
        SourceFormatError, match=r"missing columns .*job_id.*found \['id', 'name'\]"
    ):
        list(read_kaggle_linkedin(path))


def test_multiline_quoted_descriptions_are_read(tmp_path: Path) -> None:
    rows = [["1", "Acme", "Role", "Line one.\nLine two, with a comma.\n" + description(1), "", ""]]

    (job,) = read_kaggle_linkedin(write_csv(tmp_path / "p.csv", rows))

    assert job.description.startswith("Line one.\nLine two, with a comma.")


def test_rejections_are_counted_by_reason(tmp_path: Path) -> None:
    rows = good_rows(5) + [
        ["2000", "Acme", "", description(9), "", ""],  # missing title
        ["2001", "Acme", "Role", "Too short.", "", ""],
        ["2002", "Acme", "Role", "Wir suchen einen Entwickler für unser Team. " * 10, "", ""],
        ["1000", "Other", "Other", description(77), "", ""],  # id already seen
    ]

    jobs, stats = select(write_csv(tmp_path / "p.csv", rows))

    assert len(jobs) == 5
    assert dict(stats.rejected) == {
        "missing_field": 1,
        "too_short": 1,
        "not_english": 1,
        "duplicate_id": 1,
    }
    assert stats.rows_read == 9


def test_same_posting_under_two_ids_is_kept_once(tmp_path: Path) -> None:
    rows = good_rows(3) + [["9999", "COMPANY 0", "role 0!", description(0), "Elsewhere", ""]]

    jobs, stats = select(write_csv(tmp_path / "p.csv", rows))

    assert len(jobs) == 3
    assert stats.rejected["duplicate_content"] == 1


def test_selection_does_not_depend_on_file_order(tmp_path: Path) -> None:
    rows = good_rows(60) + [["9999", "COMPANY 0", "role 0!", description(0), "", ""]]
    shuffled = rows[:]
    random.Random(7).shuffle(shuffled)  # noqa: S311 - deterministic test data

    first, _ = select(write_csv(tmp_path / "a.csv", rows), limit=20)
    second, _ = select(write_csv(tmp_path / "b.csv", shuffled), limit=20)

    assert [j.external_id for j in first] == [j.external_id for j in second]


def test_limit_and_seed(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "p.csv", good_rows(60))

    a, stats = select(path, limit=20, seed=1)
    again, _ = select(path, limit=20, seed=1)
    other, _ = select(path, limit=20, seed=2)

    assert len(a) == 20 and stats.unique == 60 and stats.selected == 20
    assert [j.external_id for j in a] == [j.external_id for j in again]
    assert {j.external_id for j in a} != {j.external_id for j in other}
