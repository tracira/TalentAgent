"""Crash at a chosen point, so a failure can be reproduced exactly (tests/chaos).

FAULT_POINT=relay.after_publish      die the first time that line is reached
FAULT_POINT=consumer.received:500    die the 500th time

Ignored when TA_ENVIRONMENT=prod.
"""

import os
from collections import Counter

_hits: Counter[str] = Counter()


def fault(point: str) -> None:
    wanted = os.environ.get("FAULT_POINT")
    if wanted is None or os.environ.get("TA_ENVIRONMENT") == "prod":
        return
    name, _, nth = wanted.partition(":")
    if name != point:
        return
    _hits[point] += 1
    if _hits[point] >= int(nth or 1):
        os._exit(137)  # as SIGKILL would: no cleanup, no commit, no goodbye to the group
