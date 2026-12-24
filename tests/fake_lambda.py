"""The notify function running for real, against DynamoDB and SES faked by moto.

`serve()` also offers Lambda's own Invoke API over HTTP, so that a consumer in another
process calls it with an ordinary boto3 client (AWS_ENDPOINT_URL_LAMBDA).
"""

import contextlib
import importlib.util
import json
import os
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from moto import mock_aws

HANDLER_FILE = Path(__file__).resolve().parents[1] / "lambdas" / "notify" / "handler.py"
TABLE = "notify-idempotency"
SENDER, RECIPIENT = "no-reply@example.com", "inbox@example.com"
# Made-up credentials: moto checks none, and no request leaves this machine.
AWS_ENV = {
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",  # noqa: S105
    "AWS_DEFAULT_REGION": "us-east-1",
}


@dataclass
class _Context:
    function_name: str = "notify"
    memory_limit_in_mb: int = 128
    invoked_function_arn: str = "arn:aws:lambda:us-east-1:123456789012:function:notify"
    aws_request_id: str = "test"

    def get_remaining_time_in_millis(self) -> int:
        return 5_000


class FakeLambda:
    def __init__(self) -> None:
        import boto3

        dynamodb = boto3.client("dynamodb")
        dynamodb.create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        self.ses = boto3.client("ses")
        self.verify_sender()
        spec = importlib.util.spec_from_file_location(f"notify_{uuid.uuid4().hex}", HANDLER_FILE)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self._handler = module.handler
        self.invocations: list[dict[str, Any]] = []
        self.failing = False  # make every invocation raise
        self._server: ThreadingHTTPServer | None = None

    def verify_sender(self, *, verified: bool = True) -> None:
        """SES refuses a sender it has not verified: a send that fails for real."""
        if verified:
            self.ses.verify_email_identity(EmailAddress=SENDER)
        else:
            self.ses.delete_identity(Identity=SENDER)

    def invoke(self, event: dict[str, Any]) -> dict[str, Any]:
        self.invocations.append(event)
        if self.failing:
            raise RuntimeError("the function is broken")
        result: dict[str, Any] = self._handler(event, _Context())
        return result

    def emails_sent(self) -> int:
        return int(self.ses.get_send_quota()["SentLast24Hours"])

    def serve(self) -> str:
        fake = self

        class Invoke(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                headers = {"Content-Type": "application/json"}
                try:
                    body: dict[str, Any] = fake.invoke(event)
                except Exception as error:
                    # As Lambda does: status 200, and only this header says it failed.
                    headers["X-Amz-Function-Error"] = "Unhandled"
                    body = {"errorType": type(error).__name__, "errorMessage": str(error)}
                data = json.dumps(body).encode()
                self.send_response(200)
                for name, value in (headers | {"Content-Length": str(len(data))}).items():
                    self.send_header(name, value)
                self.end_headers()
                # The caller may be gone: the chaos tests kill it in mid-call.
                with contextlib.suppress(OSError):
                    self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Invoke)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


@contextlib.contextmanager
def fake_lambda() -> Iterator[FakeLambda]:
    env = AWS_ENV | {"IDEMPOTENCY_TABLE": TABLE, "NOTIFY_FROM": SENDER, "NOTIFY_TO": RECIPIENT}
    before = {name: os.environ.get(name) for name in env}
    os.environ.update(env)
    try:
        with mock_aws():
            fake = FakeLambda()
            try:
                yield fake
            finally:
                fake.close()
    finally:
        for name, value in before.items():
            if value is None:
                del os.environ[name]
            else:
                os.environ[name] = value
