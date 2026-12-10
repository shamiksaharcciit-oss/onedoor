"""The migration runner records each applied migration's content hash and
refuses to start when an applied migration's file no longer matches it.

The hash is sha256 over the file's bytes with CRLF normalized to LF, and no
other normalization: a checkout that only changed line endings is the same
migration, and any other byte change is not.

A database migrated by a runner from before this check has no hashes. Those
rows are backfilled once, from the files as they stand at that first start,
logged, and marked `backfilled` -- so a reader can tell a hash taken when the
migration ran from one taken later.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import sqlite3
from pathlib import Path

import pytest

from onedoor.store import db
from onedoor.store.db import MigrationIntegrityError, connect, run_migrations

REAL_DIR = db._MIGRATIONS_DIR


@pytest.fixture
def migrations_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private copy of the shipped migrations, so a test can edit one."""
    copy = tmp_path / "migrations"
    copy.mkdir()
    for path in sorted(REAL_DIR.glob("*.sql")):
        shutil.copyfile(path, copy / path.name)
    monkeypatch.setattr(db, "_MIGRATIONS_DIR", copy)
    return copy


@pytest.fixture
def conn(tmp_path: Path):
    c = connect(str(tmp_path / "onedoor.db"))
    try:
        yield c
    finally:
        c.close()


def _expected(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _rows(conn: sqlite3.Connection) -> dict[str, tuple[str, str, str]]:
    return {
        r["version"]: (r["content_sha256"], r["hash_origin"], r["applied_at"])
        for r in conn.execute("SELECT * FROM schema_migrations")
    }


def _old_runner(conn: sqlite3.Connection, migrations: Path, upto: int | None = None) -> None:
    """What the runner did before content hashes: two columns, no hash."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    paths = sorted(migrations.glob("*.sql"))
    for path in paths if upto is None else paths[:upto]:
        conn.executescript(path.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
            (path.name,),
        )


def test_a_fresh_store_records_every_migration_hash_as_applied(
    migrations_dir: Path, conn: sqlite3.Connection
) -> None:
    applied = run_migrations(conn)
    files = sorted(migrations_dir.glob("*.sql"))
    assert applied == [p.name for p in files]
    rows = _rows(conn)
    for path in files:
        digest, origin, _ = rows[path.name]
        assert digest == _expected(path)
        assert origin == "applied"


def test_an_applied_migration_edited_afterwards_refuses_to_start(
    migrations_dir: Path, conn: sqlite3.Connection
) -> None:
    run_migrations(conn)
    target = sorted(migrations_dir.glob("*.sql"))[4]
    target.write_bytes(target.read_bytes() + b"\n-- edited after it ran\n")
    newer = migrations_dir / "9999_later.sql"
    newer.write_text("CREATE TABLE later_marker (x INTEGER);\n", encoding="utf-8")
    before = _rows(conn)

    with pytest.raises(MigrationIntegrityError, match=target.name):
        run_migrations(conn)

    assert _rows(conn) == before, "a refused start must not write anything"
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert "later_marker" not in tables, "a refused start must not apply newer migrations"


def test_a_line_ending_only_change_is_the_same_migration(
    migrations_dir: Path, conn: sqlite3.Connection
) -> None:
    run_migrations(conn)
    for path in migrations_dir.glob("*.sql"):
        lf = path.read_bytes().replace(b"\r\n", b"\n")
        path.write_bytes(lf.replace(b"\n", b"\r\n"))
    assert run_migrations(conn) == []


def test_a_lone_carriage_return_is_a_change(migrations_dir: Path, conn: sqlite3.Connection) -> None:
    run_migrations(conn)
    target = sorted(migrations_dir.glob("*.sql"))[0]
    target.write_bytes(target.read_bytes().replace(b"\n", b"\r", 1))
    with pytest.raises(MigrationIntegrityError, match=target.name):
        run_migrations(conn)


def test_a_store_from_the_old_runner_is_backfilled_once_and_marked(
    migrations_dir: Path, conn: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    _old_runner(conn, migrations_dir)
    files = sorted(migrations_dir.glob("*.sql"))

    with caplog.at_level(logging.WARNING, logger="onedoor.store.db"):
        assert run_migrations(conn) == []
    rows = _rows(conn)
    for path in files:
        digest, origin, _ = rows[path.name]
        assert digest == _expected(path)
        assert origin == "backfilled"
    backfill_logs = [r for r in caplog.records if "backfilled" in r.getMessage()]
    assert len(backfill_logs) == 1
    assert str(len(files)) in backfill_logs[0].getMessage()

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="onedoor.store.db"):
        assert run_migrations(conn) == []
    assert not [r for r in caplog.records if "backfilled" in r.getMessage()]
    assert _rows(conn) == rows, "a second start must not touch backfilled rows"


def test_a_partly_migrated_old_store_backfills_old_rows_and_applies_new_ones(
    migrations_dir: Path, conn: sqlite3.Connection
) -> None:
    _old_runner(conn, migrations_dir, upto=10)
    files = sorted(migrations_dir.glob("*.sql"))
    applied = run_migrations(conn)
    assert applied == [p.name for p in files[10:]]
    rows = _rows(conn)
    assert {rows[p.name][1] for p in files[:10]} == {"backfilled"}
    assert {rows[p.name][1] for p in files[10:]} == {"applied"}


def test_a_backfilled_migration_edited_later_still_refuses(
    migrations_dir: Path, conn: sqlite3.Connection
) -> None:
    _old_runner(conn, migrations_dir)
    run_migrations(conn)
    target = sorted(migrations_dir.glob("*.sql"))[2]
    target.write_bytes(target.read_bytes() + b"-- edited\n")
    with pytest.raises(MigrationIntegrityError, match="backfilled"):
        run_migrations(conn)


def test_the_shipped_files_match_their_own_recorded_hashes(conn: sqlite3.Connection) -> None:
    """Against the real, unpatched migrations directory."""
    run_migrations(conn)
    for path in sorted(REAL_DIR.glob("*.sql")):
        assert _rows(conn)[path.name][0] == _expected(path)
