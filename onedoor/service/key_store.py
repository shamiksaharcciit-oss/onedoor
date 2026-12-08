"""The persisted service-key store (design note 014, section 1 / slice 7):
its own small SQLite file, never the enforcer database (a second write
path, the same objection as everywhere else in that note) and never the
Studio database either (the service depends on neither today; giving it
a new dependency on the Studio database would be a new coupling this
note does not need to introduce).

Hash-only, via `onedoor.service.keys.verification_hash` (the keyed
SHA-256, HMAC-SHA-256, primitive that module already uses for
fingerprinting, extended rather than duplicated): a created key is shown
once, at creation, and is unrecoverable afterward -- the same shape as
every other credential-issuing screen that already exists elsewhere.

Revocation needs no restart because `check()` reads this store fresh on
every call -- never cached, never loaded once at startup the way the
`ONEDOOR_DECIDE_KEYS`/`ONEDOOR_ADMIN_KEYS` environment variables are. The
existing env-var keys keep working unchanged, read the same way they are
today, alongside whatever this store holds -- additive, not a cutover.

Audit-before-effect for create and rotate lives in `onedoor.ui.key_admin`,
not here: this store's own connection is a different SQLite file than the
Studio database's `account_audit` table, so the two writes cannot share
one transaction, and the ORDER two separate writes happen in is what this
module's own caller is responsible for getting right.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime

from onedoor.service import keys
from onedoor.store.db import connect

ROLES = ("decide", "admin")
"""Disjoint from each other the same way `ONEDOOR_DECIDE_KEYS` /
`ONEDOOR_ADMIN_KEYS` already are -- a stored key holds exactly one role."""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS service_keys (
    key_id     TEXT PRIMARY KEY,
    hash_hex   TEXT NOT NULL UNIQUE,
    role       TEXT NOT NULL,
    label      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
"""


class KeyStoreError(RuntimeError):
    """A key-store operation refused: an unknown role, an unknown key id,
    or similar."""


@dataclass(frozen=True, slots=True)
class StoredKey:
    key_id: str
    role: str
    label: str
    created_at: str
    revoked_at: str | None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def open_store(db_path: str, *, check_same_thread: bool = True) -> sqlite3.Connection:
    conn = connect(db_path, check_same_thread=check_same_thread)
    conn.executescript(SCHEMA_SQL)
    return conn


def _row_to_key(row: sqlite3.Row) -> StoredKey:
    return StoredKey(
        key_id=row["key_id"],
        role=row["role"],
        label=row["label"],
        created_at=row["created_at"],
        revoked_at=row["revoked_at"],
    )


class KeyStore:
    """Bound to the key store's own connection and the HMAC secret that
    hashes a raw key into what this store actually keeps."""

    def __init__(self, conn: sqlite3.Connection, *, secret: bytes) -> None:
        self._conn = conn
        self._secret = secret
        # Found on review: `check()` is the one method of this class a real
        # request path calls -- `onedoor.service.app.require_kill_switch_key`,
        # under FastAPI's threadpool, concurrently, against this ONE shared
        # `sqlite3.Connection` (opened `check_same_thread=False` so more than
        # one thread may use it at all). The sqlite3 docs are explicit that
        # sharing one connection across threads is the caller's job to
        # serialize, never implicit -- this class's other methods
        # (create/rotate/revoke) are reached only through the key-management
        # screen's own step-up gate, one admin at a time in practice, so only
        # `check()` gets its own lock here.
        self._check_lock = threading.Lock()

    def list_all(self) -> list[StoredKey]:
        return [
            _row_to_key(row)
            for row in self._conn.execute("SELECT * FROM service_keys ORDER BY created_at")
        ]

    def get(self, key_id: str) -> StoredKey | None:
        row = self._conn.execute(
            "SELECT * FROM service_keys WHERE key_id = ?", (key_id,)
        ).fetchone()
        return None if row is None else _row_to_key(row)

    def check(self, raw_key: str, *, role: str) -> bool:
        """`True` iff an ACTIVE key with this role hashes to a row in this
        store. Reads the store fresh every call -- no caching, which is
        what makes a revocation effective on the very next request."""
        hash_hex = keys.verification_hash(raw_key, self._secret)
        with self._check_lock:
            row = self._conn.execute(
                "SELECT 1 FROM service_keys WHERE hash_hex = ? AND role = ? AND revoked_at IS NULL",
                (hash_hex, role),
            ).fetchone()
        return row is not None

    def insert_new_key(self, *, role: str, label: str) -> tuple[StoredKey, str]:
        """The write a create goes through -- but never called directly by
        a UI route: `onedoor.ui.key_admin.create_key` calls this only
        AFTER its own audit row has already committed, to its own,
        different database file. This method has no way to enforce that
        itself (two different SQLite files cannot share one transaction),
        which is exactly why the ordering is `key_admin`'s job, not this
        class's."""
        if role not in ROLES:
            raise KeyStoreError(f"{role!r} is not a known key role: {ROLES}")
        raw_key = secrets.token_urlsafe(32)
        key_id = secrets.token_hex(8)
        hash_hex = keys.verification_hash(raw_key, self._secret)
        now = _now_iso()
        self._conn.execute(
            "INSERT INTO service_keys (key_id, hash_hex, role, label, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (key_id, hash_hex, role, label, now),
        )
        stored = self.get(key_id)
        if stored is None:  # pragma: no cover - the insert above just committed
            raise KeyStoreError(f"key {key_id!r} vanished immediately after creation")
        return stored, raw_key

    def revoke_and_insert_new_key(
        self, key_id: str, *, role: str, label: str
    ) -> tuple[StoredKey, str]:
        """Rotation's own write: the old key_id's row is revoked and a new
        one is inserted. Also only ever called through
        `onedoor.ui.key_admin.rotate_key`, for the same audit-before-effect
        reason as `insert_new_key`."""
        existing = self.get(key_id)
        if existing is None:
            raise KeyStoreError(f"no key {key_id!r} exists")
        self._conn.execute(
            "UPDATE service_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
            (_now_iso(), key_id),
        )
        return self.insert_new_key(role=role, label=label)

    def revoke(self, key_id: str) -> None:
        """Revoke needs no step-up (design note 014, section 1): it only
        removes capability, the same asymmetry the kill switch's own
        engage/disengage split already reflects. No audit-before-effect
        ordering question either -- there is no new row whose existence
        without an audit entry would be unsafe; UPDATE Set revoked_at
        is itself the one and only write."""
        if self.get(key_id) is None:
            raise KeyStoreError(f"no key {key_id!r} exists")
        self._conn.execute(
            "UPDATE service_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
            (_now_iso(), key_id),
        )
