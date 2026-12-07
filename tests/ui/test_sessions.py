"""In-memory sessions (design note 014, section 3): fresh ids, idle and
absolute timeouts, and eviction on expiry.
"""

from __future__ import annotations

from onedoor.ui.sessions import ABSOLUTE_TIMEOUT_SECONDS, IDLE_TIMEOUT_SECONDS, SessionStore


def test_create_mints_a_fresh_unique_id_each_time() -> None:
    store = SessionStore()
    a = store.create(username="alice", role="admin")
    b = store.create(username="alice", role="admin")
    assert a.session_id != b.session_id
    assert a.csrf_token != b.csrf_token


def test_get_returns_the_session_for_a_known_id() -> None:
    store = SessionStore()
    session = store.create(username="alice", role="admin")
    found = store.get(session.session_id)
    assert found is not None
    assert found.username == "alice"
    assert found.role == "admin"


def test_get_returns_none_for_an_unknown_id() -> None:
    store = SessionStore()
    assert store.get("nonexistent") is None


def test_idle_timeout_expires_a_session_that_was_never_touched() -> None:
    """A separate, untouched session for the expiry check: `get` itself
    touches `last_seen` on a hit, so checking "still alive just before the
    deadline" first would reset the very clock this test means to let run
    out."""
    store = SessionStore()
    control = store.create(username="alice", role="admin", now=0.0)
    assert store.get(control.session_id, now=IDLE_TIMEOUT_SECONDS - 1) is not None

    session = store.create(username="bob", role="admin", now=0.0)
    assert store.get(session.session_id, now=IDLE_TIMEOUT_SECONDS + 1) is None


def test_a_hit_slides_the_idle_window_forward() -> None:
    store = SessionStore()
    session = store.create(username="alice", role="admin", now=0.0)
    # Touched just before it would have idled out...
    assert store.get(session.session_id, now=IDLE_TIMEOUT_SECONDS - 1) is not None
    # ...so it is still alive a further almost-full window later.
    assert (
        store.get(session.session_id, now=IDLE_TIMEOUT_SECONDS - 1 + IDLE_TIMEOUT_SECONDS - 1)
        is not None
    )


def test_absolute_timeout_expires_a_session_even_if_it_was_touched_regularly() -> None:
    store = SessionStore()
    session = store.create(username="alice", role="admin", now=0.0)
    # Touched often enough to never idle out...
    step = IDLE_TIMEOUT_SECONDS / 2
    t = 0.0
    while t < ABSOLUTE_TIMEOUT_SECONDS - step:
        assert store.get(session.session_id, now=t) is not None
        t += step
    # ...but the absolute ceiling still ends it.
    assert store.get(session.session_id, now=ABSOLUTE_TIMEOUT_SECONDS + 1) is None


def test_an_expired_session_is_evicted_not_merely_hidden() -> None:
    store = SessionStore()
    session = store.create(username="alice", role="admin", now=0.0)
    assert store.get(session.session_id, now=ABSOLUTE_TIMEOUT_SECONDS + 1) is None
    assert len(store._sessions) == 0


def test_remove_signs_out_immediately() -> None:
    store = SessionStore()
    session = store.create(username="alice", role="admin")
    store.remove(session.session_id)
    assert store.get(session.session_id) is None


def test_remove_of_an_unknown_id_does_not_raise() -> None:
    store = SessionStore()
    store.remove("nonexistent")  # must not raise
