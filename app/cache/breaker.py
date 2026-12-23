"""Stop asking Redis for a while after it has failed several times in a row.

A hung Redis costs every request its socket timeout. While the breaker is open, requests skip
the cache and go straight to Postgres; one request every `reset_s` tries Redis again.
"""

import time
from collections.abc import Callable


class CircuitBreaker:
    def __init__(
        self,
        *,
        failures: int = 5,
        reset_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failures = failures
        self.reset_s = reset_s
        self._clock = clock
        self._count = 0
        self._retry_at: float | None = None  # None while closed

    @property
    def is_open(self) -> bool:
        return self._retry_at is not None

    def allow(self) -> bool:
        if self._retry_at is None:
            return True
        now = self._clock()
        if now < self._retry_at:
            return False
        self._retry_at = now + self.reset_s  # this caller probes; the others keep skipping
        return True

    def success(self) -> None:
        self._count = 0
        self._retry_at = None

    def failure(self) -> None:
        self._count += 1
        if self._count >= self.failures:
            self._retry_at = self._clock() + self.reset_s
