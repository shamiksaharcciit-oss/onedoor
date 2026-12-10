"""SQLite connection management (WAL) and explicit transaction control.

Connections run in autocommit mode (``isolation_level=None``) so the guardrail
executor can issue precise ``BEGIN IMMEDIATE`` transactions — it must take the
write lock up front to serialize cap accounting without deadlocking at commit.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_log = logging.getLogger(__name__)


class MigrationIntegrityError(RuntimeError):
    """An already-applied migration's file no longer matches the content hash
    recorded for it. The store refuses to start rather than run on top of a
    schema history that no longer describes what actually ran."""


def migration_digest(path: Path) -> str:
    """sha256 of a migration file's bytes, with CRLF normalized to LF and no
    other normalization: a line-ending-only change is the same migration, and
    any other byte change is not."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


class Connection(sqlite3.Connection):
    """A connection that can carry per-connection caches.

    ``sqlite3.Connection`` is a C type: it has no ``__dict__`` and cannot be
    weak-referenced, so a cache cannot be keyed on it from outside. Subclassing
    gives it an instance dict, which means a cache lives and dies exactly with the
    connection it belongs to — no global registry, no id reuse, nothing to clean up.
    """

    __slots__ = ("_policy_snapshot", "_audit_buffer", "_onedoor_signing_key")


def connect(db_path: str, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open a configured connection. Caller owns its lifecycle.

    ``check_same_thread=False`` is for callers that serialize access with their
    own lock (e.g. the decision service, whose endpoints run in a threadpool);
    the engine's transactions remain the concurrency mechanism either way.
    """
    conn = sqlite3.connect(
        db_path,
        isolation_level=None,
        timeout=10.0,
        check_same_thread=check_same_thread,
        factory=Connection,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit IMMEDIATE transaction: BEGIN up front, COMMIT/ROLLBACK on exit.

    Taking the write lock immediately (rather than deferring to first write)
    serializes concurrent writers at entry, which is what makes cap
    check-and-reserve free of double-spend.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def run_migrations(conn: sqlite3.Connection) -> list[str]:
    """Apply any un-applied forward-only migrations. Returns applied filenames.

    Each applied migration's content hash (`migration_digest`) is recorded with
    it, `hash_origin = 'applied'`. On every start, every recorded hash is checked
    against its file first; a mismatch raises `MigrationIntegrityError` before
    anything is written or applied.

    A store migrated by a runner from before content hashes has rows with no
    hash. Those are backfilled once, from the files as they stand at that first
    start, inside one transaction, logged, and marked `hash_origin =
    'backfilled'` -- a hash taken later, not when the migration ran. From then on
    they are checked like any other row. A recorded migration whose file is no
    longer shipped is not checked (migrations are forward-only; none is removed).
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL, "
        "content_sha256 TEXT, hash_origin TEXT)"
    )
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(schema_migrations)")}
    has_hashes = {"content_sha256", "hash_origin"} <= columns
    recorded: dict[str, tuple[str | None, str | None]] = {
        row["version"]: (row["content_sha256"], row["hash_origin"]) if has_hashes else (None, None)
        for row in conn.execute("SELECT * FROM schema_migrations")
    }
    files = {path.name: path for path in sorted(_MIGRATIONS_DIR.glob("*.sql"))}

    mismatches = []
    for version, (digest, origin) in sorted(recorded.items()):
        if digest is None or version not in files:
            continue
        current = migration_digest(files[version])
        if current != digest:
            mismatches.append(f"{version}: recorded sha256 {digest} ({origin}), file now {current}")
    if mismatches:
        raise MigrationIntegrityError(
            "refusing to start: applied migration file(s) changed since they were "
            "recorded -- restore them exactly as shipped:\n  " + "\n  ".join(mismatches)
        )

    to_backfill = sorted(v for v, (d, _) in recorded.items() if d is None and v in files)
    if not has_hashes or to_backfill:
        # A SAVEPOINT, not `tx`'s BEGIN: `run_migrations` is public and a caller's
        # connection may already hold an open transaction (the stdlib's default
        # isolation level opens one implicitly on a write). A savepoint nests inside
        # it, and on an autocommit connection is its own transaction -- all-or-nothing
        # either way.
        conn.execute("SAVEPOINT migration_content_hashes")
        try:
            for column in ("content_sha256", "hash_origin"):
                if column not in columns:
                    conn.execute(f"ALTER TABLE schema_migrations ADD COLUMN {column} TEXT")
            for version in to_backfill:
                conn.execute(
                    "UPDATE schema_migrations SET content_sha256=?, hash_origin='backfilled' "
                    "WHERE version=? AND content_sha256 IS NULL",
                    (migration_digest(files[version]), version),
                )
        except BaseException:
            conn.execute("ROLLBACK TO migration_content_hashes")
            conn.execute("RELEASE migration_content_hashes")
            raise
        conn.execute("RELEASE migration_content_hashes")
        if to_backfill:
            _log.warning(
                "migration content hashes backfilled for %d migration(s) applied before "
                "hashes were recorded, taken from the files as they stand now: %s .. %s",
                len(to_backfill),
                to_backfill[0],
                to_backfill[-1],
            )

    newly: list[str] = []
    for name, path in files.items():
        if name in recorded:
            continue
        digest = migration_digest(path)
        # DDL (triggers, tables) must run outside an explicit transaction block here;
        # executescript commits any pending transaction, so run each migration cleanly.
        conn.executescript(path.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, content_sha256, hash_origin) "
            "VALUES (?, datetime('now'), ?, 'applied')",
            (name, digest),
        )
        newly.append(name)
    return newly


class Database:
    """Thin handle bound to a db path. Hands out short-lived connections."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path

    def connect(self, *, check_same_thread: bool = True) -> sqlite3.Connection:
        return connect(self.db_path, check_same_thread=check_same_thread)

    def init(self) -> list[str]:
        """Open a connection, run migrations, close. Returns applied migrations."""
        conn = self.connect()
        try:
            return run_migrations(conn)
        finally:
            conn.close()
