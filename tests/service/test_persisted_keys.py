"""The service's own `require_decide`/`require_admin` against the
persisted key store (design note 014, section 1 / slice 7): additive to
`ONEDOOR_DECIDE_KEYS`/`ONEDOOR_ADMIN_KEYS`, never a cutover -- a
persisted key works alongside an env-var key, and revocation takes
effect on the very next request, with no service restart.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor.service import keys as key_fingerprint
from onedoor.service.app import create_app
from onedoor.service.key_store import KeyStore
from onedoor.service.key_store import open_store as open_key_store

ROOT = Path(__file__).parent.parent.parent
ENV_DECIDE = "Wx-decide-secret-3c"
ENV_ADMIN = "Zq-admin-secret-9f"


def _app(monkeypatch: pytest.MonkeyPatch, db_path: Path, key_store_db: Path) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", ENV_DECIDE)
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", ENV_ADMIN)
    app = create_app(
        db_path=str(db_path),
        policies=str(ROOT / "config" / "policies.yaml"),
        key_store_db=str(key_store_db),
    )
    return TestClient(app)


def _key_store(key_store_db: Path) -> KeyStore:
    return KeyStore(
        open_key_store(str(key_store_db)), secret=key_fingerprint.load_secret(str(key_store_db))
    )


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_a_persisted_decide_key_works_alongside_the_env_var_ones(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key_store_db = tmp_path / "keys.db"
    client = _app(monkeypatch, tmp_path / "svc.db", key_store_db)
    _stored, raw_key = _key_store(key_store_db).insert_new_key(role="decide", label="ci-runner")

    resp = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h(raw_key),
    )
    assert resp.status_code == 200
    assert resp.json()["decision"] == "proposed"

    # The env-var key still works too -- additive, not a cutover.
    resp = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h(ENV_DECIDE),
    )
    assert resp.status_code == 200


def test_a_persisted_key_with_the_wrong_role_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key_store_db = tmp_path / "keys.db"
    client = _app(monkeypatch, tmp_path / "svc.db", key_store_db)
    _stored, raw_key = _key_store(key_store_db).insert_new_key(role="decide", label="ci-runner")

    resp = client.get("/v1/approvals", headers=_h(raw_key))
    assert resp.status_code == 403


def test_a_persisted_admin_key_can_list_approvals(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key_store_db = tmp_path / "keys.db"
    client = _app(monkeypatch, tmp_path / "svc.db", key_store_db)
    _stored, raw_key = _key_store(key_store_db).insert_new_key(role="admin", label="on-call")

    resp = client.get("/v1/approvals", headers=_h(raw_key))
    assert resp.status_code == 200


def test_an_unknown_key_is_still_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key_store_db = tmp_path / "keys.db"
    client = _app(monkeypatch, tmp_path / "svc.db", key_store_db)

    resp = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h("not-a-real-key"),
    )
    assert resp.status_code == 403


def test_revoking_a_persisted_key_refuses_the_very_next_request_no_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key_store_db = tmp_path / "keys.db"
    client = _app(monkeypatch, tmp_path / "svc.db", key_store_db)
    key_store = _key_store(key_store_db)
    stored, raw_key = key_store.insert_new_key(role="decide", label="ci-runner")

    first = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h(raw_key),
    )
    assert first.status_code == 200

    key_store.revoke(stored.key_id)

    second = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 6}},
        headers=_h(raw_key),
    )
    assert second.status_code == 403
