"""Per-key sign-in backoff (design note 014, section 3): exponential,
reset on success, capped -- never a hard lockout.
"""

from __future__ import annotations

from onedoor.ui.backoff import Backoff


def test_a_fresh_key_is_ready_immediately() -> None:
    backoff = Backoff()
    assert backoff.ready("alice") is True
    assert backoff.retry_after("alice") == 0.0


def test_a_failure_makes_the_key_not_ready_until_the_delay_passes() -> None:
    backoff = Backoff(cap_seconds=60.0)
    backoff.record_failure("alice", now=0.0)
    assert backoff.ready("alice", now=0.5) is False
    delay = backoff.retry_after("alice", now=0.0)
    assert 0 < delay <= 60.0
    assert backoff.ready("alice", now=delay + 0.01) is True


def test_the_delay_grows_with_consecutive_failures_but_never_past_the_cap() -> None:
    backoff = Backoff(cap_seconds=10.0)
    delays = []
    now = 0.0
    for _ in range(10):
        backoff.record_failure("alice", now=now)
        delays.append(backoff.retry_after("alice", now=now))
        now += 0.001  # negligible compared to the delays themselves
    assert delays == sorted(delays), "each consecutive failure must not shrink the delay"
    assert all(d <= 10.0 for d in delays), "no delay may exceed the cap"
    assert delays[-1] == 10.0, "enough consecutive failures must saturate at the cap"


def test_a_success_resets_the_key_to_immediately_ready() -> None:
    backoff = Backoff(cap_seconds=60.0)
    backoff.record_failure("alice", now=0.0)
    assert backoff.ready("alice", now=0.0) is False
    backoff.record_success("alice")
    assert backoff.ready("alice", now=0.0) is True
    assert backoff.retry_after("alice", now=0.0) == 0.0


def test_different_keys_are_independent() -> None:
    backoff = Backoff(cap_seconds=60.0)
    backoff.record_failure("alice", now=0.0)
    assert backoff.ready("alice", now=0.0) is False
    assert backoff.ready("bob", now=0.0) is True


# --- cap/prune (review ask) ------------------------------------------------------


def test_tracked_keys_never_exceed_the_cap() -> None:
    """Review ask: cap/prune the per-key dicts -- found unbounded before
    this fix, growing by one entry for every DISTINCT key ever presented
    (including a username that does not exist), with nothing ever
    shrinking either dict except a key's own eventual `record_success`."""
    backoff = Backoff(cap_seconds=60.0, max_tracked_keys=10)
    for i in range(50):
        backoff.record_failure(f"key-{i}", now=0.0)
    assert len(backoff._failures) <= 10
    assert len(backoff._next_allowed_at) <= 10


def test_an_expired_entry_is_pruned_before_a_still_active_one_is_evicted() -> None:
    backoff = Backoff(cap_seconds=1.0, max_tracked_keys=3)
    backoff.record_failure("expires-soon", now=0.0)  # ready again at t=1.0
    backoff.record_failure("stays-active", now=100.0)  # ready again at t=101.0
    backoff.record_failure("second-key", now=2.0)  # ready again at t=3.0
    assert len(backoff._failures) == 3

    # At the cap: "expires-soon" is already past its own ready time (t=1.0 <
    # "now"=2.0) -- pruning it, not evicting "stays-active" (still active),
    # must be enough to make room.
    backoff.record_failure("fourth-key", now=2.0)
    assert "expires-soon" not in backoff._failures
    assert "stays-active" in backoff._failures
    assert len(backoff._failures) <= 3
    assert len(backoff._next_allowed_at) <= 3
