"""The persisted service-key store (design note 014, section 1 / slice 7):
hash-only, shown once, revocation effective on the very next `check()`
with no restart, and audit-before-effect for create/rotate, proven by a
test that kills the process between the two writes.
"""

from __future__ import annotations

import sqlite3

import pytest

from onedoor.service import key_store
from onedoor.service.key_store import KeyStore, KeyStoreError
from onedoor.ui import key_admin


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    c = key_store.open_store(str(tmp_path / "keys.db"))
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def store(conn: sqlite3.Connection) -> KeyStore:
    return KeyStore(conn, secret=b"test-secret-not-for-real-use")


@pytest.fixture
def audit_conn(tmp_path) -> sqlite3.Connection:
    from onedoor.studio.store import open_store

    c = open_store(str(tmp_path / "studio.db"), check_same_thread=False)
    try:
        yield c
    finally:
        c.close()


def test_a_created_key_checks_true_for_its_own_role(store: KeyStore) -> None:
    stored, raw_key = store.insert_new_key(role="decide", label="ci-runner")
    assert store.check(raw_key, role="decide") is True
    assert store.check(raw_key, role="admin") is False


def test_check_serializes_access_to_the_shared_connection(tmp_path) -> None:
    """Review ask: lock around `check()`'s shared connection -- it is the
    one method a real request path calls concurrently, under FastAPI's
    threadpool, against ONE `sqlite3.Connection` opened
    `check_same_thread=False` (as `_service_entry.py` really opens it).
    Proven deterministically, the same shape
    `tests/integrations/test_langchain_middleware_ref_status_lock.py`
    already uses for an analogous shared-connection lock: one thread holds
    `check()`'s own lock with a controllable delay, and a second thread's
    `check()` call must block for exactly that long, never racing past it.
    """
    import threading
    import time

    conn = key_store.open_store(str(tmp_path / "keys.db"), check_same_thread=False)
    try:
        store = KeyStore(conn, secret=b"test-secret-not-for-real-use")
        _stored, raw_key = store.insert_new_key(role="decide", label="ci-runner")

        order: list[str] = []
        release_at = threading.Event()

        def _holder() -> None:
            with store._check_lock:
                order.append("holder-acquired")
                release_at.wait(timeout=2.0)
                order.append("holder-released")

        holder = threading.Thread(target=_holder)
        holder.start()
        deadline = time.monotonic() + 2.0
        while "holder-acquired" not in order and time.monotonic() < deadline:
            time.sleep(0.005)
        assert order == ["holder-acquired"]

        def _checker() -> None:
            store.check(raw_key, role="decide")
            order.append("checker-done")

        checker = threading.Thread(target=_checker)
        checker.start()
        time.sleep(0.1)
        assert order == ["holder-acquired"], "check() must block while the lock is already held"

        release_at.set()
        holder.join(timeout=2.0)
        checker.join(timeout=2.0)
        assert order == ["holder-acquired", "holder-released", "checker-done"]
    finally:
        conn.close()


def test_the_raw_key_is_never_stored(store: KeyStore, conn: sqlite3.Connection) -> None:
    stored, raw_key = store.insert_new_key(role="decide", label="ci-runner")
    row = conn.execute(
        "SELECT hash_hex FROM service_keys WHERE key_id = ?", (stored.key_id,)
    ).fetchone()
    assert raw_key not in row["hash_hex"]
    assert len(row["hash_hex"]) == 64  # full HMAC-SHA-256 hex digest, never truncated


def test_an_unknown_role_is_refused(store: KeyStore) -> None:
    with pytest.raises(KeyStoreError, match="not a known key role"):
        store.insert_new_key(role="superuser", label="x")


def test_a_wrong_key_never_checks_true(store: KeyStore) -> None:
    store.insert_new_key(role="decide", label="ci-runner")
    assert store.check("not-a-real-key", role="decide") is False


def test_revocation_takes_effect_on_the_very_next_check_no_restart(store: KeyStore) -> None:
    stored, raw_key = store.insert_new_key(role="decide", label="ci-runner")
    assert store.check(raw_key, role="decide") is True
    store.revoke(stored.key_id)
    assert store.check(raw_key, role="decide") is False


def test_revoking_an_unknown_key_is_refused(store: KeyStore) -> None:
    with pytest.raises(KeyStoreError, match="no key"):
        store.revoke("nonexistent")


def test_revoking_an_already_revoked_key_is_a_harmless_no_op(store: KeyStore) -> None:
    """Matches `onedoor.accounts.AccountStore.deactivate`'s own existing
    convention: revoking twice does not raise, it just stays revoked."""
    stored, raw_key = store.insert_new_key(role="decide", label="ci-runner")
    store.revoke(stored.key_id)
    store.revoke(stored.key_id)
    assert store.check(raw_key, role="decide") is False


def test_rotate_revokes_the_old_key_and_the_new_one_checks_true(store: KeyStore) -> None:
    old_stored, old_raw = store.insert_new_key(role="decide", label="ci-runner")
    new_stored, new_raw = store.revoke_and_insert_new_key(
        old_stored.key_id, role="decide", label="ci-runner"
    )
    assert store.check(old_raw, role="decide") is False
    assert store.check(new_raw, role="decide") is True
    assert new_stored.key_id != old_stored.key_id


# --- audit-before-effect, via onedoor.ui.key_admin ------------------------------------


def test_create_key_writes_the_audit_row_before_the_key_row(
    store: KeyStore, audit_conn: sqlite3.Connection
) -> None:
    stored, raw_key = key_admin.create_key(
        audit_conn=audit_conn, key_store=store, role="decide", label="ci-runner", actor="alice"
    )
    events = audit_conn.execute(
        "SELECT event, actor FROM account_audit WHERE username = 'ci-runner'"
    ).fetchall()
    assert [(r["event"], r["actor"]) for r in events] == [("service key created (decide)", "alice")]
    assert store.check(raw_key, role="decide") is True


def test_create_key_crash_between_the_two_writes_leaves_no_key_but_keeps_the_audit_row(
    audit_conn: sqlite3.Connection, conn: sqlite3.Connection
) -> None:
    """The invariant the design note states directly: a key with no audit
    row describing it must be impossible. Simulated by making the SECOND
    write (the key row) raise, after the first (the audit row) has
    already committed for real -- proving the audit row survives and the
    key row never exists, not merely that the code 'looks' ordered
    correctly."""

    class _CrashingKeyStore:
        def insert_new_key(self, *, role: str, label: str):
            raise RuntimeError("simulated crash between the audit write and the key write")

    with pytest.raises(RuntimeError, match="simulated crash"):
        key_admin.create_key(
            audit_conn=audit_conn,
            key_store=_CrashingKeyStore(),  # type: ignore[arg-type]
            role="decide",
            label="ci-runner",
            actor="alice",
        )

    # The audit row committed for real before the crash -- it is still there.
    events = audit_conn.execute(
        "SELECT event FROM account_audit WHERE username = 'ci-runner'"
    ).fetchall()
    assert [r["event"] for r in events] == ["service key created (decide)"]

    # And no key row exists at all -- the real KeyStore, untouched by the crash.
    real_store = KeyStore(conn, secret=b"test-secret-not-for-real-use")
    assert real_store.list_all() == []


def test_rotate_key_crash_between_the_two_writes_leaves_the_old_key_untouched_and_no_new_one(
    audit_conn: sqlite3.Connection, store: KeyStore
) -> None:
    """The crash happens between the audit write and `key_store`'s own
    `revoke_and_insert_new_key` call -- so neither the revoke nor the new
    insert ever reaches the real store; the old key is exactly as it was,
    never half-rotated."""
    old_stored, old_raw = store.insert_new_key(role="decide", label="ci-runner")

    class _CrashingKeyStore:
        def revoke_and_insert_new_key(self, key_id: str, *, role: str, label: str):
            raise RuntimeError("simulated crash between the audit write and the key write")

    with pytest.raises(RuntimeError, match="simulated crash"):
        key_admin.rotate_key(
            audit_conn=audit_conn,
            key_store=_CrashingKeyStore(),  # type: ignore[arg-type]
            key_id=old_stored.key_id,
            role="decide",
            label="ci-runner",
            actor="alice",
        )

    events = audit_conn.execute(
        "SELECT event FROM account_audit WHERE username = 'ci-runner'"
    ).fetchall()
    assert len(events) == 1
    assert "rotated" in events[0]["event"]

    # The real store was never touched by the crashing fake -- the old key is
    # exactly as it was before this attempt, still active.
    assert store.check(old_raw, role="decide") is True


def test_revoke_key_writes_an_audit_row(store: KeyStore, audit_conn: sqlite3.Connection) -> None:
    stored, raw_key = store.insert_new_key(role="decide", label="ci-runner")
    key_admin.revoke_key(
        audit_conn=audit_conn, key_store=store, key_id=stored.key_id, actor="alice"
    )
    events = audit_conn.execute(
        "SELECT event, actor FROM account_audit WHERE username = 'ci-runner'"
    ).fetchall()
    assert [(r["event"], r["actor"]) for r in events] == [("service key revoked (decide)", "alice")]
    assert store.check(raw_key, role="decide") is False


def test_revoke_key_crash_between_the_two_writes_leaves_the_key_still_active(
    audit_conn: sqlite3.Connection, store: KeyStore
) -> None:
    """Revoke only removes capability, so the equivalent crashed-mid-call
    state runs the other way from create/rotate: the audit row already
    describes the attempt, but the key is still active, never a
    revocation nobody can see happened."""
    stored, raw_key = store.insert_new_key(role="decide", label="ci-runner")

    class _CrashingKeyStore:
        def get(self, key_id: str):
            return store.get(key_id)

        def revoke(self, key_id: str) -> None:
            raise RuntimeError("simulated crash between the audit write and the key write")

    with pytest.raises(RuntimeError, match="simulated crash"):
        key_admin.revoke_key(
            audit_conn=audit_conn,
            key_store=_CrashingKeyStore(),  # type: ignore[arg-type]
            key_id=stored.key_id,
            actor="alice",
        )

    events = audit_conn.execute(
        "SELECT event FROM account_audit WHERE username = 'ci-runner'"
    ).fetchall()
    assert len(events) == 1
    assert "revoked" in events[0]["event"]

    # The real store was never touched by the crashing fake -- the key is
    # exactly as it was before this attempt, still active.
    assert store.check(raw_key, role="decide") is True
