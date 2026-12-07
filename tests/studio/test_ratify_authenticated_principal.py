"""The authenticated ratifier (design note 014, section 5): a new,
independently-nullable `ratified_by_user` column and dataclass field,
`ratified_by_session` kept untouched on every existing record, and
exactly one of the two on any receipt this build makes.
"""

from __future__ import annotations

import glob
import os
import sqlite3
from datetime import UTC, datetime

import pytest

from onedoor.guardrail.models import Policy, Tier
from onedoor.store.clock import to_iso
from onedoor.store.db import _MIGRATIONS_DIR, Database, connect
from onedoor.studio import ratify

FROZEN_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _policy(action_type: str = "demo.spend") -> Policy:
    return Policy(action_type=action_type, tier=Tier.CONFIRM)


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    db = Database(str(tmp_path / "onedoor.db"))
    db.init()
    c = db.connect()
    try:
        yield c
    finally:
        c.close()


def test_schema_is_version_2() -> None:
    assert ratify.SCHEMA == "onedoor/ratification/2"


def test_ratify_refuses_both_session_and_user(conn: sqlite3.Connection) -> None:
    with pytest.raises(TypeError, match="exactly one"):
        ratify.ratify(
            conn,
            [_policy()],
            expected_version=None,
            ratified_by_session="desk-1",
            ratified_by_user="alice",
            now=FROZEN_NOW,
        )


def test_ratify_refuses_neither_session_nor_user(conn: sqlite3.Connection) -> None:
    with pytest.raises(TypeError, match="exactly one"):
        ratify.ratify(conn, [_policy()], expected_version=None, now=FROZEN_NOW)


def test_ratify_with_an_authenticated_user_records_it_and_no_session(
    conn: sqlite3.Connection,
) -> None:
    receipt = ratify.ratify(
        conn, [_policy()], expected_version=None, ratified_by_user="alice", now=FROZEN_NOW
    )
    assert receipt.ratified_by_user == "alice"
    assert receipt.ratified_by_session is None
    sealed = receipt.sealed()
    assert sealed["ratified_by_user"] == "alice"
    assert sealed["ratified_by_session"] is None


def test_ratify_with_a_declared_session_records_it_and_no_user(conn: sqlite3.Connection) -> None:
    receipt = ratify.ratify(
        conn, [_policy()], expected_version=None, ratified_by_session="desk-1", now=FROZEN_NOW
    )
    assert receipt.ratified_by_session == "desk-1"
    assert receipt.ratified_by_user is None


def test_the_stored_row_carries_both_columns(conn: sqlite3.Connection) -> None:
    receipt = ratify.ratify(
        conn, [_policy()], expected_version=None, ratified_by_user="alice", now=FROZEN_NOW
    )
    row = conn.execute(
        "SELECT ratified_by_session, ratified_by_user FROM ratifications WHERE "
        "ratification_digest = ?",
        (receipt.sealed()["ratification_digest"],),
    ).fetchone()
    assert row["ratified_by_session"] is None
    assert row["ratified_by_user"] == "alice"


# --- ratifier_label ---------------------------------------------------------------


def test_ratifier_label_shapes() -> None:
    assert ratify.ratifier_label("desk-1", None) == "declared: desk-1"
    assert ratify.ratifier_label(None, "alice") == "signed in as alice"
    assert ratify.ratifier_label(None, None) == "no ratifier recorded"


# --- the 0059 migration itself: old rows survive untouched -----------------------


def test_migration_0059_preserves_existing_rows_and_adds_a_nullable_column(tmp_path) -> None:
    """A v1-shaped store (ratified_by_session NOT NULL, no ratified_by_user
    column at all), with a real row already in it, upgraded by the normal
    migration runner -- the row's own stored values must not change, and
    the new column must accept NULL for every NEW row, which the v1
    schema's own NOT NULL constraint could never have allowed.
    """
    db_path = str(tmp_path / "pre_0059.db")
    # Build a v1-shaped ratifications table directly (bypassing the ratify
    # module entirely) so this test exercises the migration against the real
    # OLD shape, not a shape this build's own code already changed.
    seed = sqlite3.connect(db_path)
    seed.executescript(
        "CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL);"
    )
    pre_0059 = sorted(
        os.path.basename(p)
        for p in glob.glob(str(_MIGRATIONS_DIR / "*.sql"))
        if os.path.basename(p) < "0059"
    )
    for name in pre_0059:
        seed.executescript((_MIGRATIONS_DIR / name).read_text(encoding="utf-8"))
        seed.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
            (name,),
        )
    seed.execute(
        "INSERT INTO ratifications (ratification_digest, from_version, to_version, "
        "candidate_digest, backtest_digest, kill_switch_engaged, ratified_by_session, "
        "body_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            "digest-1",
            None,
            "version-1",
            "candidate-1",
            None,
            0,
            "desk-1",
            '{"schema":"onedoor/ratification/1"}',
            to_iso(FROZEN_NOW),
        ),
    )
    seed.commit()
    seed.close()

    # Now run the real migration runner forward, the normal way.
    Database(db_path).init()

    reopened = connect(db_path)
    try:
        row = reopened.execute(
            "SELECT * FROM ratifications WHERE ratification_digest = 'digest-1'"
        ).fetchone()
        assert row["ratified_by_session"] == "desk-1", "an existing row's value must not change"
        assert row["ratified_by_user"] is None
        assert row["to_version"] == "version-1"

        # The new column is independently nullable -- a NEW row with no
        # declared session at all is now representable, which the v1 schema's
        # NOT NULL constraint on ratified_by_session could never allow.
        reopened.execute(
            "INSERT INTO ratifications (ratification_digest, from_version, to_version, "
            "candidate_digest, backtest_digest, kill_switch_engaged, ratified_by_session, "
            "ratified_by_user, body_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "digest-2",
                "version-1",
                "version-2",
                "candidate-2",
                None,
                0,
                None,
                "alice",
                '{"schema":"onedoor/ratification/2"}',
                to_iso(FROZEN_NOW),
            ),
        )
        new_row = reopened.execute(
            "SELECT * FROM ratifications WHERE ratification_digest = 'digest-2'"
        ).fetchone()
        assert new_row["ratified_by_session"] is None
        assert new_row["ratified_by_user"] == "alice"

        # The append-only triggers survived the rebuild.
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            reopened.execute(
                "UPDATE ratifications SET to_version = 'x' WHERE ratification_digest = 'digest-1'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            reopened.execute("DELETE FROM ratifications WHERE ratification_digest = 'digest-1'")
    finally:
        reopened.close()
