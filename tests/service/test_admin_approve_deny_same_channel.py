"""The admin route's `channel` must not depend on the verdict.

`/v1/approvals/{id}/approve` and `/v1/approvals/{id}/deny` are the same
admin-key route (`require_admin`), deciding the same kind of pending
approval -- the only difference is which way it goes. Section 7
(approval-packet-v1.md) derives `basis` from `channel` alone, so a
caller who goes through the same route must get the same `channel`,
and so the same `basis`, whichever verdict is recorded.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor.service.app import create_app

ROOT = Path(__file__).parent.parent.parent
ADMIN = "Zq-admin-secret-9f"
DECIDE = "Wx-decide-secret-3c"


def _app(monkeypatch: pytest.MonkeyPatch, db_path: Path) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", DECIDE)
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", ADMIN)
    app = create_app(db_path=str(db_path), policies=str(ROOT / "config" / "policies.yaml"))
    return TestClient(app)


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _propose(client: TestClient) -> int:
    r = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h(DECIDE),
    )
    assert r.json()["decision"] == "proposed"
    return int(r.json()["approval_id"])


def _approval(db_path: Path, approval_id: int) -> sqlite3.Row:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
    conn.close()
    return row


def test_admin_approve_and_admin_deny_record_the_same_channel_and_basis(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_path = tmp_path / "svc.db"
    client = _app(monkeypatch, db_path)
    approved_id, denied_id = _propose(client), _propose(client)

    approved = client.post(f"/v1/approvals/{approved_id}/approve", headers=_h(ADMIN))
    assert approved.status_code == 200
    denied = client.post(f"/v1/approvals/{denied_id}/deny", headers=_h(ADMIN))
    assert denied.status_code == 200

    approved_row = _approval(db_path, approved_id)
    denied_row = _approval(db_path, denied_id)

    # `cas_approve` records its channel into `approver_channels_json` (a list --
    # a combined approval can have more than one approver); `deny` is always a
    # single, terminal decision, so it has its own scalar `decided_channel`
    # instead. Different columns by design, but the same admin route must put
    # the same channel value into whichever one is its own.
    approved_channels = json.loads(approved_row["approver_channels_json"])
    assert approved_channels == ["key"]
    assert denied_row["decided_channel"] == "key", (
        "the same admin route must record the same channel whichever verdict it reaches"
    )
    assert approved_row["basis"] == denied_row["basis"] == "presented"
