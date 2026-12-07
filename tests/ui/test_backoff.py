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
