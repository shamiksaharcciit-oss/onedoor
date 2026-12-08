"""The authenticated ratifier (design note 014, section 5): a new,
independently-nullable `ratified_by_user` column and dataclass field,
`ratified_by_session` kept untouched on every existing record, and
exactly one of the two on any receipt this build makes.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from onedoor._vendor.canonical import digest_obj
from onedoor.guardrail import policy_loader
from onedoor.guardrail.models import Policy, Tier
from onedoor.store.clock import to_iso
from onedoor.store.db import _MIGRATIONS_DIR, Database, connect
from onedoor.studio import ratify

FROZEN_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _v1_body(
    *,
    to_version: str,
    candidate_digest: str,
    ratified_by_session: str,
    from_version: str | None = None,
    backtest_digest: str | None = None,
    kill_switch_engaged: bool = False,
    ratified_at: str,
) -> dict:
    """Exactly onedoor/ratification/1's own `to_object()` shape -- no
    `ratified_by_user` key at all, not even null, matching a real pre-0059
    stored receipt byte for byte."""
    return {
        "schema": "onedoor/ratification/1",
        "from_version": from_version,
        "to_version": to_version,
        "snapshot_schema": policy_loader.SNAPSHOT_SCHEMA,
        "candidate_digest": candidate_digest,
        "backtest_digest": backtest_digest,
        "changes": {"added": [], "modified": []},
        "effect_changes": {"added": [], "modified": []},
        "kill_switch_engaged": kill_switch_engaged,
        "ratified_by_session": ratified_by_session,
        "ratified_at": ratified_at,
    }


def _sealed_v1(**kwargs) -> dict:
    body = _v1_body(**kwargs)
    return {**body, "ratification_digest": digest_obj(body)}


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


def _seed_pre_0059_store(db_path: str, sealed_receipts: list[dict]) -> None:
    """A v1-shaped `ratifications` table (`ratified_by_session NOT NULL`, no
    `ratified_by_user` column at all), built directly from the real
    pre-0059 migration files -- bypassing the `ratify` module entirely, so
    the migration under test runs against the actual old shape, never one
    this build's own code already changed."""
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
    for sealed in sealed_receipts:
        seed.execute(
            "INSERT INTO ratifications (ratification_digest, from_version, to_version, "
            "candidate_digest, backtest_digest, kill_switch_engaged, ratified_by_session, "
            "body_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                sealed["ratification_digest"],
                sealed["from_version"],
                sealed["to_version"],
                sealed["candidate_digest"],
                sealed["backtest_digest"],
                int(sealed["kill_switch_engaged"]),
                sealed["ratified_by_session"],
                json.dumps(sealed, sort_keys=True, separators=(",", ":")),
                sealed["ratified_at"],
            ),
        )
    seed.commit()
    seed.close()


def _all_rows_by_rowid(conn: sqlite3.Connection, columns: list[str]) -> list[tuple]:
    cols = ", ".join(columns)
    return [
        tuple(row)
        for row in conn.execute(f"SELECT rowid, {cols} FROM ratifications ORDER BY rowid")
    ]


def test_migration_0059_preserves_every_row_id_and_every_pre_existing_column_exactly(
    tmp_path,
) -> None:
    """Two-part ask on review: row ids survive the rebuild exactly (history
    links use them), and every pre-existing column's own stored value is
    unchanged -- compared directly, before against after, on a real
    pre-0059 store with three real, properly-digested rows in it, never
    assumed from reading the migration's SQL."""
    db_path = str(tmp_path / "pre_0059.db")
    sealed_receipts = [
        _sealed_v1(
            to_version=f"version-{i}",
            candidate_digest=f"candidate-{i}",
            ratified_by_session=f"desk-{i}",
            from_version=f"version-{i - 1}" if i > 1 else None,
            ratified_at=to_iso(FROZEN_NOW),
        )
        for i in range(1, 4)
    ]
    _seed_pre_0059_store(db_path, sealed_receipts)

    pre_existing_columns = [
        "ratification_digest",
        "from_version",
        "to_version",
        "candidate_digest",
        "backtest_digest",
        "kill_switch_engaged",
        "ratified_by_session",
        "body_json",
        "created_at",
    ]
    before = sqlite3.connect(db_path)
    try:
        before_rows = _all_rows_by_rowid(before, pre_existing_columns)
    finally:
        before.close()
    assert len(before_rows) == 3, "the seed itself did not land three rows"

    # The real migration runner, forward, the normal way.
    Database(db_path).init()

    after = connect(db_path)
    try:
        after_rows = _all_rows_by_rowid(after, pre_existing_columns)
        assert after_rows == before_rows, (
            "every pre-existing column's own value, under its own rowid, must be "
            "byte-identical after the rebuild"
        )

        # The new column exists, independently nullable, and is NULL for every
        # row the rebuild carried forward -- an old row never had an
        # authenticated principal to record.
        new_user_values = [
            row["ratified_by_user"]
            for row in after.execute("SELECT ratified_by_user FROM ratifications ORDER BY rowid")
        ]
        assert new_user_values == [None, None, None]

        # And it is independently nullable for a brand-new row too -- the v1
        # schema's own NOT NULL on ratified_by_session could never allow this.
        after.execute(
            "INSERT INTO ratifications (ratification_digest, from_version, to_version, "
            "candidate_digest, backtest_digest, kill_switch_engaged, ratified_by_session, "
            "ratified_by_user, body_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "digest-new",
                "version-3",
                "version-new",
                "candidate-new",
                None,
                0,
                None,
                "alice",
                '{"schema":"onedoor/ratification/2"}',
                to_iso(FROZEN_NOW),
            ),
        )
        new_row = after.execute(
            "SELECT * FROM ratifications WHERE ratification_digest = 'digest-new'"
        ).fetchone()
        assert new_row["ratified_by_session"] is None
        assert new_row["ratified_by_user"] == "alice"

        # The append-only triggers survived the rebuild.
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            after.execute(
                "UPDATE ratifications SET to_version = 'x' WHERE ratification_digest = 'digest-new'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            after.execute("DELETE FROM ratifications WHERE ratification_digest = 'digest-new'")
    finally:
        after.close()


def test_a_v1_receipt_still_verifies_after_the_0059_rebuild(tmp_path) -> None:
    """The single verifier (`ratify.verify_files`), run against a real
    pre-0059 receipt's exported files, after the rebuild -- its digest
    must still check out exactly as it did before, since the rebuild never
    touches `body_json` at all, only the columns beside it."""
    snapshot_bytes = b"a frozen policy snapshot, byte for byte"
    to_version = hashlib.sha256(snapshot_bytes).hexdigest()
    sealed = _sealed_v1(
        to_version=to_version,
        candidate_digest="candidate-1",
        ratified_by_session="desk-1",
        ratified_at=to_iso(FROZEN_NOW),
    )
    db_path = str(tmp_path / "pre_0059.db")
    _seed_pre_0059_store(db_path, [sealed])

    Database(db_path).init()  # the real 0059 rebuild, among whatever else is pending

    out = Path(tempfile.mkdtemp())
    receipt_path = out / "receipt.json"
    snapshot_path = out / "snapshot.bin"
    receipt_path.write_text(json.dumps(sealed), encoding="utf-8")
    snapshot_path.write_bytes(snapshot_bytes)

    status, message = ratify.verify_files(str(receipt_path), str(snapshot_path))
    assert status == "verified", message


def _sqlite_master_entries(conn: sqlite3.Connection, *, tbl_name: str) -> list[tuple]:
    """`(type, name, sql)` for every index and trigger attached to
    `tbl_name`, in a stable order -- never the table's own row (its `sql`
    is EXPECTED to change, the CHECK constraint is the whole point of this
    migration's amendment), and never `sqlite_autoindex_*` rows a PRIMARY
    KEY declares implicitly, which carry no `sql` at all and are not what
    this migration's own explicit `CREATE INDEX`/`CREATE TRIGGER`
    statements are being checked against."""
    return sorted(
        conn.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE tbl_name = ? AND type IN ('index', 'trigger') AND sql IS NOT NULL",
            (tbl_name,),
        ).fetchall()
    )


def test_migration_0059_preserves_the_ratifications_indexes_and_triggers_unchanged(
    tmp_path,
) -> None:
    """Review ask: confirm the table-rebuild migration carries the index
    and both triggers forward byte-for-byte, by `sqlite_master`, never
    assumed from reading the migration's own SQL."""
    db_path = str(tmp_path / "pre_0059.db")
    _seed_pre_0059_store(db_path, [])

    before = sqlite3.connect(db_path)
    try:
        before_entries = _sqlite_master_entries(before, tbl_name="ratifications")
    finally:
        before.close()
    assert before_entries, "the seed itself carried no index/trigger to compare"

    migration_sql = (_MIGRATIONS_DIR / "0059_ratification_authenticated_principal.sql").read_text(
        encoding="utf-8"
    )
    after = sqlite3.connect(db_path)
    try:
        after.executescript(migration_sql)
        after_entries = _sqlite_master_entries(after, tbl_name="ratifications")
    finally:
        after.close()

    assert after_entries == before_entries


def test_migration_0059_check_constraint_refuses_both_and_neither_set(tmp_path) -> None:
    """Review ask: the XOR CHECK belongs to the table itself, not only to
    `ratify.ratify()`'s own Python-side guard -- proven here by writing
    straight through `sqlite3`, bypassing that module entirely."""
    db_path = str(tmp_path / "pre_0059.db")
    _seed_pre_0059_store(db_path, [])
    Database(db_path).init()
    conn = connect(db_path)
    try:
        insert = (
            "INSERT INTO ratifications (ratification_digest, from_version, to_version, "
            "candidate_digest, backtest_digest, kill_switch_engaged, ratified_by_session, "
            "ratified_by_user, body_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)"
        )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute(
                insert,
                (
                    "digest-both",
                    None,
                    "version-both",
                    "candidate-both",
                    None,
                    0,
                    "desk-1",
                    "alice",
                    "{}",
                    to_iso(FROZEN_NOW),
                ),
            )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute(
                insert,
                (
                    "digest-neither",
                    None,
                    "version-neither",
                    "candidate-neither",
                    None,
                    0,
                    None,
                    None,
                    "{}",
                    to_iso(FROZEN_NOW),
                ),
            )
    finally:
        conn.close()


def test_a_v2_receipt_verifies_too(conn: sqlite3.Connection, tmp_path) -> None:
    """The same single verifier, against a real receipt this build's own
    `ratify.ratify()` produces -- schema `onedoor/ratification/2`, an
    authenticated `ratified_by_user` and no declared session at all."""
    receipt = ratify.ratify(
        conn, [_policy()], expected_version=None, ratified_by_user="alice", now=FROZEN_NOW
    )
    sealed = receipt.sealed()
    assert sealed["schema"] == "onedoor/ratification/2"

    snapshot = policy_loader.snapshot_for(conn, receipt.to_version)
    assert snapshot is not None

    out = Path(tempfile.mkdtemp())
    receipt_path = out / "receipt.json"
    snapshot_path = out / "snapshot.bin"
    receipt_path.write_text(json.dumps(sealed), encoding="utf-8")
    snapshot_path.write_bytes(snapshot.encode("utf-8") if isinstance(snapshot, str) else snapshot)

    status, message = ratify.verify_files(str(receipt_path), str(snapshot_path))
    assert status == "verified", message
