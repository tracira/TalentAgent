import json
import logging

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.logging import JsonFormatter, request_id_var


def test_log_line_is_json_and_drops_unlisted_fields() -> None:
    record = logging.makeLogRecord(
        {"name": "app", "levelname": "INFO", "msg": "hello", "status": 200, "resume": "secret"}
    )
    token = request_id_var.set("req-1")
    try:
        line = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)

    assert line["message"] == "hello"
    assert line["request_id"] == "req-1"
    assert line["status"] == 200
    assert "resume" not in line


def test_prod_refuses_local_database_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TA_DATABASE_URL", raising=False)

    with pytest.raises(ValidationError):
        Settings(environment="prod", _env_file=None)
