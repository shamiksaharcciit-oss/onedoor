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

MAX_TRACKED_KEYS = 10_000
"""Found on review: both per-key dicts grew by one entry for every
DISTINCT key ever presented, including a username that does not exist,
and nothing ever shrank them except a key's own eventual `record_success`
-- a caller spraying many distinct usernames once each (exactly the
spray this class's own module docstring already says it does nothing
against) grows this process's memory without bound. `record_failure`
prunes every already-expired entry once the tracked count reaches this
cap before adding a new one; if that alone does not free a slot (every
tracked key is still actively backed off), the entry closest to
expiring is evicted instead -- bounded memory, at the cost of letting
the single longest-away entry go slightly early under sustained,
adversarial pressure from more than `MAX_TRACKED_KEYS` distinct keys at
once, which is the strictly better failure mode for a local desktop
tool."""


class Backoff:
    def __init__(
        self, *, cap_seconds: float = DEFAULT_CAP_SECONDS, max_tracked_keys: int = MAX_TRACKED_KEYS
    ) -> None:
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._next_allowed_at: dict[str, float] = {}
        self.cap_seconds = cap_seconds
        self.max_tracked_keys = max_tracked_keys

    def ready(self, key: str, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            return now >= self._next_allowed_at.get(key, 0.0)

    def retry_after(self, key: str, *, now: float | None = None) -> float:
        """Seconds until `ready(key)` would be `True`. `0.0` if already ready."""
        now = time.monotonic() if now is None else now
        with self._lock:
            return max(0.0, self._next_allowed_at.get(key, 0.0) - now)

    def _make_room_locked(self, key: str, *, now: float) -> None:
        if key in self._failures or len(self._failures) < self.max_tracked_keys:
            return
        expired = [k for k, until in self._next_allowed_at.items() if until <= now]
        for k in expired:
            self._failures.pop(k, None)
            self._next_allowed_at.pop(k, None)
        if len(self._failures) >= self.max_tracked_keys:
            soonest = min(self._next_allowed_at, key=self._next_allowed_at.__getitem__)
            self._failures.pop(soonest, None)
            self._next_allowed_at.pop(soonest, None)

    def record_failure(self, key: str, *, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            self._make_room_locked(key, now=now)
            failures = self._failures.get(key, 0) + 1
            self._failures[key] = failures
            delay = min(float(2**failures), self.cap_seconds)
            self._next_allowed_at[key] = now + delay

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._next_allowed_at.pop(key, None)
