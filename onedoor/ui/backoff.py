"""Per-key sign-in backoff (design note 014, section 3): exponential delay
after consecutive failures against ONE key (a username, or the fixed key
`"setup"` for setup-code redemption), in-memory, reset on success, capped
at `DEFAULT_CAP_SECONDS` -- never a hard lockout. A hard lockout would
itself be a denial-of-service path against a local admin, from anything
else that can reach the loopback port, which matters more for a
single-operator desktop tool than it does for a server deployment.

This is deliberately a DIFFERENT defense from `onedoor.accounts`'s global
hashing `ConcurrencyGate`/`RateLimiter`: a per-key backoff throttles
repeated guesses against ONE account, but does nothing against a caller
who tries many DISTINCT keys once each -- the two are complementary, not
redundant, and the routes in `onedoor.ui.auth` use both.
"""

from __future__ import annotations

import threading
import time

DEFAULT_CAP_SECONDS = 60.0


class Backoff:
    def __init__(self, *, cap_seconds: float = DEFAULT_CAP_SECONDS) -> None:
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._next_allowed_at: dict[str, float] = {}
        self.cap_seconds = cap_seconds

    def ready(self, key: str, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            return now >= self._next_allowed_at.get(key, 0.0)

    def retry_after(self, key: str, *, now: float | None = None) -> float:
        """Seconds until `ready(key)` would be `True`. `0.0` if already ready."""
        now = time.monotonic() if now is None else now
        with self._lock:
            return max(0.0, self._next_allowed_at.get(key, 0.0) - now)

    def record_failure(self, key: str, *, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            failures = self._failures.get(key, 0) + 1
            self._failures[key] = failures
            delay = min(float(2**failures), self.cap_seconds)
            self._next_allowed_at[key] = now + delay

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._next_allowed_at.pop(key, None)
