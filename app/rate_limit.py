"""In-memory rate limiter for failed authentication attempts.

One limiter per server, keyed by client IP: after 10 failed authentications
in 5 minutes the IP gets 429 (with a Retry-After) for 5 minutes — even with
a valid key, so a blocked address cannot keep probing. Successful
authentications are never counted, and a successful login does not clear the
block (the window is short; waiting it out is the point).

Nothing is persisted: a restart clears the state, which is fine for a
local-network service. The clock is injectable so tests can move time.
"""
from __future__ import annotations

import threading
import time

MAX_FAILURES = 10
WINDOW_SECONDS = 300
BLOCK_SECONDS = 300


class AuthRateLimiter:
    """Count failed authentications per IP; block an IP that fails too often."""

    def __init__(self, max_failures: int = MAX_FAILURES, window_seconds: int = WINDOW_SECONDS,
                 block_seconds: int = BLOCK_SECONDS, clock=None):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.block_seconds = block_seconds
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}       # ip -> failure times (monotonic)
        self._blocked_until: dict[str, float] = {}        # ip -> monotonic time the block ends

    def retry_after(self, ip: str) -> int:
        """Seconds the IP must still wait, or 0 when it is not blocked."""
        now = self._clock()
        with self._lock:
            until = self._blocked_until.get(ip, 0.0)
            return int(until - now) + 1 if until > now else 0

    def record_failure(self, ip: str) -> None:
        now = self._clock()
        with self._lock:
            times = [t for t in self._failures.get(ip, []) if now - t < self.window_seconds]
            times.append(now)
            self._failures[ip] = times
            if len(times) >= self.max_failures:
                self._blocked_until[ip] = now + self.block_seconds

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._blocked_until.clear()
