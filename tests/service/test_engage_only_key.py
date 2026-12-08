"""The engage-only kill-switch credential (design note 014, section 4 /
slice 8): `ONEDOOR_ENGAGE_KEYS` authenticates for exactly one (route,
parameter) pair -- `POST /v1/killswitch` with `engaged: true` -- and is
refused everywhere else. An allowlist of one, not a denylist of one, so
each refused category below is its own test, matching the design note's
own test plan.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor.service.app import create_app

ROOT = Path(__file__).parent.parent.parent


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")
    monkeypatch.setenv("ONEDOOR_ENGAGE_KEYS", "ekey")
    app = create_app(
        db_path=tempfile.mktemp(suffix=".db"),
        policies=str(ROOT / "config" / "policies.yaml"),
    )
    return TestClient(app)


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_an_engage_only_key_engages(client: TestClient) -> None:
    resp = client.post("/v1/killswitch", json={"engaged": True}, headers=_h("ekey"))
    assert resp.status_code == 200
    assert resp.json()["kill_switch"] is True


def test_an_engage_only_key_cannot_release(client: TestClient) -> None:
    client.post("/v1/killswitch", json={"engaged": True}, headers=_h("akey"))
    resp = client.post("/v1/killswitch", json={"engaged": False}, headers=_h("ekey"))
    assert resp.status_code == 403
    # Refused, not silently ignored -- the switch is still engaged.
    health = client.get("/v1/health")
    assert health.json()["kill_switch"] is True


def test_an_engage_only_key_cannot_decide(client: TestClient) -> None:
    resp = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h("ekey"),
    )
    assert resp.status_code == 403


def test_an_engage_only_key_cannot_report(client: TestClient) -> None:
    resp = client.post(
        "/v1/report",
        json={"intent_audit_id": 1, "outcome": "success"},
        headers=_h("ekey"),
    )
    assert resp.status_code == 403


def test_an_engage_only_key_cannot_list_approvals(client: TestClient) -> None:
    resp = client.get("/v1/approvals", headers=_h("ekey"))
    assert resp.status_code == 403


@pytest.mark.parametrize("action", ["approve", "deny", "grant"])
def test_an_engage_only_key_cannot_decide_an_approval(client: TestClient, action: str) -> None:
    resp = client.post(f"/v1/approvals/1/{action}", headers=_h("ekey"))
    assert resp.status_code == 403


def test_an_admin_key_may_still_both_engage_and_release(client: TestClient) -> None:
    """Unchanged by slice 8: an admin credential keeps both directions --
    only the NEW, narrower engage-only credential is one-way."""
    engaged = client.post("/v1/killswitch", json={"engaged": True}, headers=_h("akey"))
    assert engaged.status_code == 200
    released = client.post("/v1/killswitch", json={"engaged": False}, headers=_h("akey"))
    assert released.status_code == 200


def test_an_unknown_key_is_refused_on_killswitch(client: TestClient) -> None:
    resp = client.post("/v1/killswitch", json={"engaged": True}, headers=_h("not-a-real-key"))
    assert resp.status_code == 403


@pytest.mark.parametrize(
    ("decide_env", "admin_env", "engage_env"),
    [
        ("dkey,shared-secret-value", "akey", "shared-secret-value"),
        ("dkey", "akey,shared-secret-value", "shared-secret-value"),
    ],
)
def test_an_engage_key_shared_with_decide_or_admin_stops_the_service_from_starting(
    monkeypatch: pytest.MonkeyPatch, decide_env: str, admin_env: str, engage_env: str
) -> None:
    """The disjointness check (design note 014, section 4) now covers all
    three key sets pairwise, not just decide/admin -- an engage-only key
    sharing a value with either of the other two defeats the point of it
    being narrower than admin."""
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", decide_env)
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", admin_env)
    monkeypatch.setenv("ONEDOOR_ENGAGE_KEYS", engage_env)
    with pytest.raises(RuntimeError, match="both") as refused:
        create_app(
            db_path=tempfile.mktemp(suffix=".db"),
            policies=str(ROOT / "config" / "policies.yaml"),
        )
    assert "shared-secret-value" not in str(refused.value)
