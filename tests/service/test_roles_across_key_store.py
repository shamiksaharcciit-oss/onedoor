"""One key, one role, across the environment lists, the key store and grown nodes' keys.

The service refuses to start when a key in ONEDOOR_DECIDE_KEYS, ONEDOOR_ADMIN_KEYS or
ONEDOOR_ENGAGE_KEYS appears in two of those lists. It also refuses (onedoor 0.16) when such
a key is the key store's active key of another role, as a key made in `onedoor ui`'s key
screen is, or when a key in ONEDOOR_ADMIN_KEYS or ONEDOOR_ENGAGE_KEYS is a grown node's key.
Before, only the lists were compared with each other, so a stored admin key copied into
ONEDOOR_DECIDE_KEYS could propose an action and approve it. A grown node's key in
ONEDOOR_DECIDE_KEYS is allowed: it keeps its one role and stays bound to its node, which
tests/growth/test_growth_service.py pins
(`test_a_node_key_also_listed_in_decide_keys_is_still_bound_to_its_node`).

Each test builds the service with `create_app` over a temporary database and key store;
nothing listens on a port.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI

from onedoor.growth import gate as growth_gate
from onedoor.service import keys as key_fingerprint
from onedoor.service.app import create_app
from onedoor.service.key_store import KeyStore, StoredKey
from onedoor.service.key_store import open_store as open_key_store

ROOT = Path(__file__).parent.parent.parent
POLICIES = str(ROOT / "config" / "policies.yaml")
KEY_LISTS = ("ONEDOOR_DECIDE_KEYS", "ONEDOOR_ADMIN_KEYS", "ONEDOOR_ENGAGE_KEYS")


@pytest.fixture(autouse=True)
def _no_listed_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*KEY_LISTS, "ONEDOOR_KEY_STORE_DB"):
        monkeypatch.delenv(name, raising=False)


def _create(tmp_path: Path) -> FastAPI:
    return create_app(
        db_path=str(tmp_path / "svc.db"),
        policies=POLICIES,
        key_store_db=str(tmp_path / "keys.db"),
    )


def _close(app: FastAPI) -> None:
    app.state.engine.key_store.close()
    app.state.engine.conn.close()


def _stored_key(tmp_path: Path, role: str, *, revoke: bool = False) -> tuple[StoredKey, str]:
    """A key as the key screen makes one: generated, stored, shown once."""
    db = str(tmp_path / "keys.db")
    store = KeyStore(open_key_store(db), secret=key_fingerprint.load_secret(db))
    try:
        stored, raw_key = store.insert_new_key(role=role, label="made in the key screen")
        if revoke:
            store.revoke(stored.key_id)
        return stored, raw_key
    finally:
        store.close()


def _node_key(tmp_path: Path) -> str:
    """A grown node's key, issued by the growth gate on the service's own database."""
    app = _create(tmp_path)
    state = app.state.engine
    with state.lock:
        raw_key = growth_gate.issue_node_key(state.conn, "ingest", "n1")
    _close(app)
    assert isinstance(raw_key, str)
    return raw_key


def _refusal(tmp_path: Path) -> str:
    with pytest.raises(RuntimeError) as refused:
        _create(tmp_path)
    return str(refused.value)


def _holds_no_part_of(message: str, raw_key: str) -> bool:
    """No run of 8 characters from the key appears in the message."""
    return not any(raw_key[i : i + 8] in message for i in range(len(raw_key) - 7))


@pytest.mark.parametrize(
    ("env_name", "stored_role"),
    [
        ("ONEDOOR_DECIDE_KEYS", "admin"),
        ("ONEDOOR_ADMIN_KEYS", "decide"),
        ("ONEDOOR_ENGAGE_KEYS", "admin"),
        ("ONEDOOR_ENGAGE_KEYS", "decide"),
    ],
)
def test_a_listed_key_the_key_store_holds_in_another_role_stops_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_name: str, stored_role: str
) -> None:
    stored, raw_key = _stored_key(tmp_path, stored_role)
    monkeypatch.setenv(env_name, raw_key)
    message = _refusal(tmp_path)
    assert f"a key in {env_name} is also the key store's active {stored_role} key" in message
    assert stored.key_id in message
    assert message.endswith("each key must hold exactly one role")


@pytest.mark.parametrize("env_name", ["ONEDOOR_ADMIN_KEYS", "ONEDOOR_ENGAGE_KEYS"])
def test_a_listed_key_that_is_a_grown_nodes_key_stops_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_name: str
) -> None:
    raw_key = _node_key(tmp_path)
    monkeypatch.setenv(env_name, raw_key)
    message = _refusal(tmp_path)
    assert f"a key in {env_name} is also the key of grown node n1 in workflow ingest" in message
    assert raw_key not in message
    assert _holds_no_part_of(message, raw_key)


def test_the_message_names_the_stored_key_id_and_never_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal is a start-up log line: it says which stored key to revoke, by its id,
    and holds no key and no part of one."""
    stored, raw_key = _stored_key(tmp_path, "admin")
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", raw_key)
    message = _refusal(tmp_path)
    assert stored.key_id in message
    assert raw_key not in message
    assert _holds_no_part_of(message, raw_key)


def test_a_key_listed_in_the_role_the_store_gives_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One role, decide, held in two places: allowed."""
    _stored, raw_key = _stored_key(tmp_path, "decide")
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", raw_key)
    _close(_create(tmp_path))


def test_a_revoked_stored_key_of_another_role_does_not_stop_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A revoked key authorises nothing, so it holds no role to clash with."""
    _stored, raw_key = _stored_key(tmp_path, "admin", revoke=True)
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", raw_key)
    _close(_create(tmp_path))
