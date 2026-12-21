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

import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime

from onedoor.service.agent_identity import AgentIdentityError, binding_json
from onedoor.service.key_store import KeyStore, KeyStoreError, StoredKey, validate_principal


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def create_key(
    *,
    audit_conn: sqlite3.Connection,
    key_store: KeyStore,
    role: str,
    label: str,
    actor: str,
    principal: str | None = None,
    agent_identity: Mapping[str, object] | None = None,
) -> tuple[StoredKey, str]:
    """`principal` (onedoor 0.15): a decide key's principal name, set once here. The audit
    row names the admin (`actor`), the name, and the new key's fingerprint, never the key;
    the key is generated first so its fingerprint can be audited before it exists.

    `agent_identity` (onedoor 0.16): an outside identity to bind to a decide key, once.
    Validated before anything is written (`AgentIdentityError` is raised as a
    `KeyStoreError` naming the member); the audit row names its profile, issuer and
    subject (never `on_behalf_of`, which can name a person). Recorded, not verified."""
    bound: str | None = None
    if agent_identity is not None:
        if role != "decide":
            raise KeyStoreError("only a decide key carries an agent identity")
        try:
            bound = binding_json(agent_identity)
        except AgentIdentityError as exc:
            raise KeyStoreError(f"agent identity refused: {exc}") from exc
    if principal is None and bound is None:
        # An unnamed key: exactly the path every key took before names existed.
        audit_conn.execute(
            "INSERT INTO account_audit (username, event, actor, created_at) VALUES (?, ?, ?, ?)",
            (label, f"service key created ({role})", actor, _now_iso()),
        )
        return key_store.insert_new_key(role=role, label=label)
    if principal is not None:
        if role != "decide":
            raise KeyStoreError("only a decide key carries a principal name")
        validate_principal(principal)
    raw_key = key_store.new_raw_key()
    named = f", named {principal}" if principal is not None else ""
    identity = ""
    if bound is not None:
        entry = json.loads(bound)[0]
        identity = (
            f", bound to agent identity profile {entry['profile']} issuer {entry['issuer']} "
            f"subject {entry['subject']} (recorded, not verified)"
        )
    event = (
        f"service key created ({role}){named}{identity}, "
        f"fingerprint {key_store.fingerprint(raw_key)}"
    )
    audit_conn.execute(
        "INSERT INTO account_audit (username, event, actor, created_at) VALUES (?, ?, ?, ?)",
        (label, event, actor, _now_iso()),
    )
    return key_store.insert_new_key(
        role=role,
        label=label,
        principal=principal,
        raw_key=raw_key,
        agent_identity_json=bound,
    )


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
