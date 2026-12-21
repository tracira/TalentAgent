"""Readers that turn a dataset file into RawJob records."""

import csv
from collections.abc import Iterator
from pathlib import Path

from app.ingest.clean import RawJob

KAGGLE_LINKEDIN_PREFIX = "kaggle-linkedin"
# Columns of arshkon/linkedin-job-postings (postings.csv). Checked against the file's
# header before anything is read, so a different layout fails with a clear message.
KAGGLE_REQUIRED_COLUMNS = ("job_id", "title", "company_name", "description")
_TRUE = frozenset({"1", "1.0", "true", "yes", "y"})


class SourceFormatError(ValueError):
    pass


def _clean_id(value: str | None) -> str:
    text = (value or "").strip()
    return text[:-2] if text.endswith(".0") else text  # "3884428798.0" -> "3884428798"


def read_kaggle_linkedin(path: Path) -> Iterator[RawJob]:
    csv.field_size_limit(2**31 - 1)  # descriptions can exceed the default 128 KB limit
    # errors="replace": one bad byte must not abort a 500 MB file.
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        missing = [name for name in KAGGLE_REQUIRED_COLUMNS if name not in header]
        if missing:
            raise SourceFormatError(f"{path.name}: missing columns {missing}; found {header}")
        for row in reader:
            job_id = _clean_id(row.get("job_id"))
            if not job_id:
                continue
            yield RawJob(
                external_id=f"{KAGGLE_LINKEDIN_PREFIX}:{job_id}",
                title=row.get("title") or "",
                company=row.get("company_name") or "",
                location=row.get("location") or "",
                description=row.get("description") or "",
                remote=(row.get("remote_allowed") or "").strip().lower() in _TRUE,
            )
