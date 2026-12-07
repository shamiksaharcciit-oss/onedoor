"""Create, rotate, and revoke a service key, audit-before-effect (design
note 014, section 1 / slice 7): the account-change audit row (the Studio
database's `account_audit` table) is written and committed BEFORE the
key store's own write (its own, separate SQLite file) -- never the other
way, and never inside one shared transaction, because a different
SQLite file cannot share a transaction with this one.

For create and rotate, the ORDER is what makes "a key with no audit row
describing it" impossible, not merely unlikely: a process killed
between the two writes leaves an audit row with no matching key
(discoverable, and harmless -- it only describes an attempt), never a
key nobody can see was ever created. Revoke only REMOVES capability, so
the equivalent risk runs the other way -- a key revoked with no audit
row explaining who did it or when -- and the same ordering closes it
the same way: a crash between the two writes here leaves an audit row
describing an attempt and a key that is still active, never a
revocation nobody can see happened.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from onedoor.service.key_store import KeyStore, StoredKey


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def create_key(
    *, audit_conn: sqlite3.Connection, key_store: KeyStore, role: str, label: str, actor: str
) -> tuple[StoredKey, str]:
    audit_conn.execute(
        "INSERT INTO account_audit (username, event, actor, created_at) VALUES (?, ?, ?, ?)",
        (label, f"service key created ({role})", actor, _now_iso()),
    )
    return key_store.insert_new_key(role=role, label=label)


def rotate_key(
    *,
    audit_conn: sqlite3.Connection,
    key_store: KeyStore,
    key_id: str,
    role: str,
    label: str,
    actor: str,
) -> tuple[StoredKey, str]:
    audit_conn.execute(
        "INSERT INTO account_audit (username, event, actor, created_at) VALUES (?, ?, ?, ?)",
        (label, f"service key rotated ({role}, replacing {key_id})", actor, _now_iso()),
    )
    return key_store.revoke_and_insert_new_key(key_id, role=role, label=label)


def revoke_key(
    *, audit_conn: sqlite3.Connection, key_store: KeyStore, key_id: str, actor: str
) -> None:
    existing = key_store.get(key_id)
    label = existing.label if existing is not None else key_id
    role = existing.role if existing is not None else "?"
    audit_conn.execute(
        "INSERT INTO account_audit (username, event, actor, created_at) VALUES (?, ?, ?, ?)",
        (label, f"service key revoked ({role})", actor, _now_iso()),
    )
    key_store.revoke(key_id)
