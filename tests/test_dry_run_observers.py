"""`python -m onedoor.dry_run_observers`: the read-only command, exercised
end to end against a real database and a real shipped pack."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from onedoor.dry_run_observers import EXIT_USAGE_ERROR, _open_readonly, main
from onedoor.guardrail import policy_loader
from onedoor.guardrail.models import Bounds, Policy, Tier
from onedoor.store.db import Database


def _db_with(tmp_path: Path, *policies: Policy) -> Path:
    path = tmp_path / "check.db"
    database = Database(str(path))
    database.init()
    conn = database.connect()
    for policy in policies:
        policy_loader.upsert(conn, policy)
    conn.close()
    return path


def test_a_database_with_a_rehearsing_observe_policy_is_named_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db_with(
        tmp_path,
        Policy(action_type="demo.still_dry", tier=Tier.OBSERVE, bounds=Bounds()),
    )
    rc = main(["--db", str(path)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "demo.still_dry" in out


def test_a_database_with_no_rehearsing_observe_policy_says_none_and_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db_with(
        tmp_path,
        Policy(action_type="demo.already_live", tier=Tier.OBSERVE, dry_run=False, bounds=Bounds()),
    )
    rc = main(["--db", str(path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "none" in out
    assert "demo.already_live" not in out


def test_a_missing_database_is_a_usage_error_not_a_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["--db", str(tmp_path / "nope.db")])
    assert rc == EXIT_USAGE_ERROR


def test_the_shipped_payments_pack_has_none_left_rehearsing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`onedoor/templates/payments/policies.yaml`'s own `ledger.read` sets
    `dry_run: false` -- this is the live proof that it still does."""
    rc = main(["--pack", "payments"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "none" in out


def test_an_unknown_pack_name_is_a_usage_error_naming_the_known_ones(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--pack", "not-a-real-pack"])
    assert excinfo.value.code == EXIT_USAGE_ERROR
    assert "payments" in capsys.readouterr().err


def test_db_and_pack_are_mutually_exclusive(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--db", "x.db", "--pack", "payments"])


def test_the_opened_connection_itself_refuses_a_write(tmp_path: Path) -> None:
    """The behavioral proof `mode=ro` exists for: not merely that this
    command's own code happens never to call a write, but that the
    connection it opens cannot be made to perform one even if asked --
    the actual guarantee `mode=ro` gives that an ordinary connection,
    pointed only at read-only code, does not."""
    path = _db_with(tmp_path)
    conn = _open_readonly(path)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE should_not_be_created (x)")
    finally:
        conn.close()


def test_a_policy_committed_to_the_wal_but_not_yet_checkpointed_is_still_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`immutable=1` reads only the base file -- while the service (or
    anything else) still holds the database open, a just-written policy can
    sit committed in `-wal` for a while before SQLite checkpoints it into
    the base file. `immutable=1` unconditionally would make this command
    report "none" for a policy that genuinely exists and will genuinely
    rehearse, simply because nobody had happened to checkpoint yet."""
    path = _db_with(tmp_path)
    writer = Database(str(path)).connect()
    try:
        policy_loader.upsert(
            writer, Policy(action_type="demo.still_dry", tier=Tier.OBSERVE, bounds=Bounds())
        )
        wal_path = path.with_name(path.name + "-wal")
        assert wal_path.exists(), (
            "the write must still be sitting in the WAL for this test to mean anything -- "
            "`writer` is kept open specifically so SQLite has no reason to checkpoint it yet"
        )

        rc = main(["--db", str(path)])
        out = capsys.readouterr().out

        assert rc == 1
        assert "demo.still_dry" in out
    finally:
        writer.close()


def test_the_database_is_opened_strictly_read_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run through `main` leaves the database file's own bytes and its
    folder's listing (no new -wal/-shm sidecar, no change to an existing
    one) identical, on top of the direct proof above."""
    path = _db_with(
        tmp_path,
        Policy(action_type="demo.still_dry", tier=Tier.OBSERVE, bounds=Bounds()),
    )
    before_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    before_listing = sorted(p.name for p in path.parent.iterdir())

    rc = main(["--db", str(path)])
    capsys.readouterr()

    assert rc == 1
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before_hash
    assert sorted(p.name for p in path.parent.iterdir()) == before_listing
