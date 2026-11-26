"""Teams phase 1, commit 6: `/v1/decide`'s own call site threads
`action_type`/`cost_eur`/`proposed_by` through to `notify()` for a
`teams`-channel policy -- the real values, not placeholders.
"""

from __future__ import annotations

import json
import tempfile
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor.guardrail import policy_loader
from onedoor.guardrail.approval_link import NotifyConfig
from onedoor.guardrail.models import ApprovalNotify, Bounds, Policy, Tier
from onedoor.service.app import create_app

ROOT = Path(__file__).parent.parent.parent
KEYS = {"k1": b"a-test-signing-key-at-least-32-bytes-long!!"}


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def posted(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    captured: list[dict[str, object]] = []

    class _Resp:
        def close(self) -> None:
            pass

    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        captured.append(json.loads(req.data.decode()))
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return captured


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")
    monkeypatch.setenv("ONEDOOR_TEAMS_APPROVAL_WEBHOOK", "https://teams.example/webhook/abc")
    app = create_app(
        db_path=tempfile.mktemp(suffix=".db"),
        policies=str(ROOT / "config" / "policies.yaml"),
        notify_config=NotifyConfig(
            approval_link_base_url="https://onedoor.example/links",
            approval_link_signing_keys=KEYS,
            approval_link_signing_key_id="k1",
            approval_link_issuer="test-deployment",
        ),
    )
    engine = app.state.engine
    policy_loader.upsert(
        engine.conn,
        Policy(
            action_type="demo.teams_notified",
            tier=Tier.CONFIRM,
            dry_run=True,
            bounds=Bounds(strict_params=False),
            approval_notify=ApprovalNotify(channel="teams", recipient="ops@example.test"),
        ),
    )
    return TestClient(app)


def test_a_teams_proposal_posts_exactly_once_with_real_values(
    client: TestClient, posted: list[dict[str, object]]
) -> None:
    r = client.post(
        "/v1/decide",
        json={"action_type": "demo.teams_notified", "params": {}},
        headers=_h("dkey"),
    )
    approval_id = r.json()["approval_id"]
    assert approval_id is not None

    assert len(posted) == 1
    text = str(posted[0]["text"])
    assert "demo.teams_notified" in text
    assert str(approval_id) in text
    # /v1/decide's own body has no cost_eur field at all -- "not stated",
    # never "0 EUR", for every proposal made through this route.
    assert "not stated" in text
    assert "0 EUR" not in text

    engine = client.app.state.engine  # type: ignore[attr-defined]
    row = engine.conn.execute(
        "SELECT link_sent, link_channel FROM approvals WHERE id=?", (approval_id,)
    ).fetchone()
    assert row[0] == 1
    assert row[1] == "teams"
