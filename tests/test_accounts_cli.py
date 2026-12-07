"""`python -m onedoor.accounts reset-password <username>` (design note
014, section 3): the one CLI-only recovery path for a lost password --
"possession of the box" is the recovery credential, and the audit trail
says so (actor `"cli"`), never a step-up through the UX itself.
"""

from __future__ import annotations

import pytest

from onedoor import accounts
from onedoor.accounts import AccountStore


@pytest.fixture
def studio_db_path(tmp_path) -> str:
    return str(tmp_path / "studio.db")


@pytest.fixture
def seeded_account(studio_db_path: str) -> str:
    """A real account, created through the Studio store's own schema, not
    a hand-rolled table -- the CLI has to open the same store the UX
    does."""
    from onedoor.studio.store import open_store

    conn = open_store(studio_db_path, check_same_thread=False)
    try:
        AccountStore(conn).create("alice", b"original password 12", role="admin", actor="setup")
    finally:
        conn.close()
    return studio_db_path


def _patched_getpass(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
    """`accounts.main` does `import getpass` inside its own function body,
    not at module scope -- but that still returns the one shared `getpass`
    module object, so patching its `getpass` attribute here reaches it."""
    it = iter(answers)
    import getpass as real_getpass

    monkeypatch.setattr(real_getpass, "getpass", lambda prompt="": next(it))


def test_reset_password_replaces_the_hash_and_old_password_stops_working(
    seeded_account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patched_getpass(monkeypatch, ["a brand new password12", "a brand new password12"])

    result = accounts.main(["reset-password", "alice", "--studio-db", seeded_account])
    assert result == 0

    from onedoor.studio.store import open_store

    conn = open_store(seeded_account, check_same_thread=False)
    try:
        store = AccountStore(conn)
        assert store.verify_password("alice", b"original password 12") is None
        assert store.verify_password("alice", b"a brand new password12") is not None
    finally:
        conn.close()


def test_reset_password_writes_an_audit_row_with_the_cli_actor(
    seeded_account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patched_getpass(monkeypatch, ["a brand new password12", "a brand new password12"])
    accounts.main(["reset-password", "alice", "--studio-db", seeded_account])

    from onedoor.studio.store import open_store

    conn = open_store(seeded_account, check_same_thread=False)
    try:
        rows = conn.execute(
            "SELECT event, actor FROM account_audit WHERE username = 'alice' ORDER BY id"
        ).fetchall()
        assert [(r["event"], r["actor"]) for r in rows] == [
            ("created", "setup"),
            ("password reset", "cli"),
        ]
    finally:
        conn.close()


def test_mismatched_confirmation_changes_nothing(
    seeded_account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patched_getpass(monkeypatch, ["a brand new password12", "a different password12"])

    result = accounts.main(["reset-password", "alice", "--studio-db", seeded_account])
    assert result != 0

    from onedoor.studio.store import open_store

    conn = open_store(seeded_account, check_same_thread=False)
    try:
        assert AccountStore(conn).verify_password("alice", b"original password 12") is not None
    finally:
        conn.close()


def test_an_unknown_username_is_refused_cleanly(
    seeded_account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = accounts.main(["reset-password", "nobody", "--studio-db", seeded_account])
    assert result != 0


def test_too_short_a_new_password_is_refused_and_changes_nothing(
    seeded_account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patched_getpass(monkeypatch, ["short11chr", "short11chr"])

    result = accounts.main(["reset-password", "alice", "--studio-db", seeded_account])
    assert result != 0

    from onedoor.studio.store import open_store

    conn = open_store(seeded_account, check_same_thread=False)
    try:
        assert AccountStore(conn).verify_password("alice", b"original password 12") is not None
    finally:
        conn.close()
