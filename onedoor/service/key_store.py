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

import re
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

PRINCIPAL_RE = re.compile(r"[a-z0-9][a-z0-9._:-]{0,63}")
"""A decide key's principal name (onedoor 0.15, the growth gate): what a growth record
names as the requester, and what `condition_farmable` compares with a measurement's
writers. An admin's claim of identity, given once at creation and kept on rotation."""
RESERVED_PRINCIPAL_PREFIXES = (
    "policy:",
    "principal:console:",
    "principal:onedoor-admin:",
    "key-hmac:",
)
"""Prefixes other parts of a growth record already use for something else: onedoor's own
automatic ratifier, the console's approvers, onedoor's admins, and key fingerprints."""

_PRINCIPAL_SQL = """
CREATE TRIGGER IF NOT EXISTS service_keys_principal_set_once
BEFORE UPDATE OF principal ON service_keys
WHEN old.principal IS NOT new.principal
BEGIN SELECT RAISE(ABORT, 'a key''s principal name is set once and never edited'); END;
"""

_AGENT_IDENTITY_SQL = """
CREATE TRIGGER IF NOT EXISTS service_keys_agent_identity_set_once
BEFORE UPDATE OF agent_identity_json ON service_keys
WHEN old.agent_identity_json IS NOT new.agent_identity_json
BEGIN SELECT RAISE(ABORT, 'a key''s agent identity is bound once, at creation, and never rebound or edited; to change it, create a new key'); END;
"""


def validate_principal(name: str) -> None:
    """Raises `KeyStoreError` for a name that is not a usable principal name."""
    if not isinstance(name, str) or PRINCIPAL_RE.fullmatch(name) is None:
        raise KeyStoreError(
            f"{name!r} is not a principal name: lowercase letters, digits and . _ : -, "
            "starting with a letter or digit, at most 64 characters"
        )
    for prefix in RESERVED_PRINCIPAL_PREFIXES:
        if name.startswith(prefix):
            raise KeyStoreError(f"{name!r}: a principal name may not start with {prefix!r}")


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
    principal: str | None = None
    agent_identity_json: str | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def open_store(db_path: str, *, check_same_thread: bool = True) -> sqlite3.Connection:
    conn = connect(db_path, check_same_thread=check_same_thread)
    conn.executescript(SCHEMA_SQL)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(service_keys)")}
    if "principal" not in columns:
        # Additive (onedoor 0.15): every existing key keeps working, unnamed.
        conn.execute("ALTER TABLE service_keys ADD COLUMN principal TEXT")
    if "agent_identity_json" not in columns:
        # Additive (onedoor 0.16): every existing key keeps working, with no binding.
        conn.execute("ALTER TABLE service_keys ADD COLUMN agent_identity_json TEXT")
    conn.executescript(_PRINCIPAL_SQL)
    conn.executescript(_AGENT_IDENTITY_SQL)
    return conn


def _row_to_key(row: sqlite3.Row) -> StoredKey:
    return StoredKey(
        key_id=row["key_id"],
        role=row["role"],
        label=row["label"],
        created_at=row["created_at"],
        revoked_at=row["revoked_at"],
        principal=row["principal"] if "principal" in row.keys() else None,
        agent_identity_json=(
            row["agent_identity_json"] if "agent_identity_json" in row.keys() else None
        ),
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

    def active_key_for(self, raw_key: str) -> StoredKey | None:
        """The ACTIVE key `raw_key` is, whatever its role, or None. Read fresh, like
        `check()`. The service's start-up check uses it to find a key that an environment
        list gives one role while this store gives it another (onedoor 0.16)."""
        hash_hex = keys.verification_hash(raw_key, self._secret)
        with self._check_lock:
            row = self._conn.execute(
                "SELECT * FROM service_keys WHERE hash_hex = ? AND revoked_at IS NULL",
                (hash_hex,),
            ).fetchone()
        return None if row is None else _row_to_key(row)

    def close(self) -> None:
        """Close this store's connection: used when the service refuses to start."""
        self._conn.close()

    @staticmethod
    def new_raw_key() -> str:
        """A fresh key. Generated before anything is written, so the caller can audit the
        key's fingerprint first (audit-before-effect) and then store exactly this key."""
        return secrets.token_urlsafe(32)

    def fingerprint(self, raw_key: str) -> str:
        """The key's keyed fingerprint, as decisions record it; never any part of the key."""
        return keys.fingerprint(raw_key, self._secret)

    def insert_new_key(
        self,
        *,
        role: str,
        label: str,
        principal: str | None = None,
        raw_key: str | None = None,
        agent_identity_json: str | None = None,
    ) -> tuple[StoredKey, str]:
        """The write a create goes through -- but never called directly by
        a UI route: `onedoor.ui.key_admin.create_key` calls this only
        AFTER its own audit row has already committed, to its own,
        different database file. This method has no way to enforce that
        itself (two different SQLite files cannot share one transaction),
        which is exactly why the ordering is `key_admin`'s job, not this
        class's.

        `principal` (onedoor 0.15): a decide key's principal name, set here once and
        never edited; only a decide key may carry one.

        `agent_identity_json` (onedoor 0.16): the outside identity bound to a decide key,
        already validated by `onedoor.service.agent_identity.binding_json`. Bound here,
        once; the trigger refuses any later change. Recorded, not verified."""
        if role not in ROLES:
            raise KeyStoreError(f"{role!r} is not a known key role: {ROLES}")
        if principal is not None:
            if role != "decide":
                raise KeyStoreError("only a decide key carries a principal name")
            validate_principal(principal)
        if agent_identity_json is not None and role != "decide":
            raise KeyStoreError("only a decide key carries an agent identity")
        raw_key = raw_key if raw_key is not None else self.new_raw_key()
        key_id = secrets.token_hex(8)
        hash_hex = keys.verification_hash(raw_key, self._secret)
        now = _now_iso()
        self._conn.execute(
            "INSERT INTO service_keys "
            "(key_id, hash_hex, role, label, created_at, principal, agent_identity_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (key_id, hash_hex, role, label, now, principal, agent_identity_json),
        )
        stored = self.get(key_id)
        if stored is None:  # pragma: no cover - the insert above just committed
            raise KeyStoreError(f"key {key_id!r} vanished immediately after creation")
        return stored, raw_key

    def principal_for(self, raw_key: str, *, role: str = "decide") -> str | None:
        """The principal name of the ACTIVE key with this role that `raw_key` is, or None
        (no such key, or a key with no name). Read fresh, like `check()`."""
        hash_hex = keys.verification_hash(raw_key, self._secret)
        with self._check_lock:
            row = self._conn.execute(
                "SELECT principal FROM service_keys WHERE hash_hex = ? AND role = ? "
                "AND revoked_at IS NULL",
                (hash_hex, role),
            ).fetchone()
        return None if row is None else row["principal"]

    def agent_identity_for(self, raw_key: str) -> str | None:
        """The agent identity bound to the ACTIVE decide key `raw_key` is, as stored (the
        canonical JSON of a one-entry list), or None: no such key, or a key with no
        binding. Read fresh, like `check()`. Recorded at creation, not verified."""
        hash_hex = keys.verification_hash(raw_key, self._secret)
        with self._check_lock:
            row = self._conn.execute(
                "SELECT agent_identity_json FROM service_keys WHERE hash_hex = ? "
                "AND role = 'decide' AND revoked_at IS NULL",
                (hash_hex,),
            ).fetchone()
        return None if row is None else row["agent_identity_json"]

    def revoke_and_insert_new_key(
        self, key_id: str, *, role: str, label: str, raw_key: str | None = None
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
        # The principal name is kept on rotation: one principal, one name, across its keys.
        # So is the agent identity (onedoor 0.16): rotation changes the secret, not who
        # the key was registered as.
        return self.insert_new_key(
            role=role,
            label=label,
            principal=existing.principal,
            raw_key=raw_key,
            agent_identity_json=existing.agent_identity_json,
        )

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
