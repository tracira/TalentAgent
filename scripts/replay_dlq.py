"""Send dead-lettered messages back to their topic, after fixing what made them fail.

uv run python -I scripts/replay_dlq.py analytics talent.application.v1 --dry-run
uv run python -I scripts/replay_dlq.py notification talent.application.v1
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aiokafka import ConsumerRecord  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.events.kafka import SUBSCRIPTIONS  # noqa: E402
from app.events.replay import replay  # noqa: E402


def show(message: ConsumerRecord) -> None:
    headers = {name: value.decode(errors="replace") for name, value in message.headers}
    print(f"{headers.get('source')}  reason={headers.get('reason')}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("group", choices=sorted(SUBSCRIPTIONS))
    parser.add_argument("topic")
    parser.add_argument("--dry-run", action="store_true", help="list them; change nothing")
    args = parser.parse_args()
    if args.topic not in SUBSCRIPTIONS[args.group]:
        parser.error(f"{args.group} reads only {', '.join(SUBSCRIPTIONS[args.group])}")
    count = asyncio.run(
        replay(Settings(), args.topic, args.group, dry_run=args.dry_run, report=show)
    )
    print(f"{count} {'found' if args.dry_run else 'sent back'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
