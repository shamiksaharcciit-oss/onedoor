"""Teams phase 1: a realistic, secret-shaped webhook URL never reaches any
place a reader of this deployment's own records could see it -- not the
`actions_audit` row, not the `approvals` row, not an exported decision
line, not the log after an ordinary send, and not the log after a POST that
fails in a way designed to try to leak the URL through its own exception
text. `test_approval_notify_teams_redaction.py` already covers the failure-
log case with a short placeholder URL; this test uses the actual shape a
real Teams incoming webhook has (a GUID-bearing path segment that itself IS
the credential), through the real `/v1/decide` path end to end, rather than
calling `approval_notify.notify` directly.
"""

from __future__ import annotations

import json
import tempfile
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor.export import export_rows
from onedoor.guardrail import policy_loader
from onedoor.guardrail.approval_link import NotifyConfig
from onedoor.guardrail.models import ApprovalNotify, Bounds, Policy, Tier
from onedoor.service.app import create_app

ROOT = Path(__file__).parent.parent.parent
KEYS = {"k1": b"a-test-signing-key-at-least-32-bytes-long!!"}

SECRET_WEBHOOK = (
    "https://teams.contoso.com/webhookb2/11111111-aaaa-bbbb-cccc-"
    "222222222222@tenant/IncomingWebhook/zzq-teams-secret-token-93kd/44444444"
)


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")
    app = create_app(
        db_path=tempfile.mktemp(suffix=".db"),
        policies=str(ROOT / "config" / "policies.yaml"),
        notify_config=NotifyConfig(
            approval_link_base_url="https://onedoor.example/links",
            approval_link_signing_keys=KEYS,
            approval_link_signing_key_id="k1",
            approval_link_issuer="test-deployment",
            teams_webhook_url=SECRET_WEBHOOK,
        ),
    )
    engine = app.state.engine  # type: ignore[attr-defined]
    policy_loader.upsert(
        engine.conn,
        Policy(
            action_type="demo.teams_secret_url",
            tier=Tier.CONFIRM,
            dry_run=True,
            bounds=Bounds(strict_params=False),
            approval_notify=ApprovalNotify(channel="teams", recipient="ops@example.test"),
        ),
    )
    return TestClient(app)


def test_the_secret_webhook_url_never_reaches_a_row_an_export_or_a_log(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _Resp:
        def close(self) -> None:
            pass

    fail_next = {"on": False}

    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        if fail_next["on"]:
            raise TimeoutError(f"connection to {req.full_url} timed out")
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    with caplog.at_level("INFO"):
        r1 = client.post(
            "/v1/decide",
            json={"action_type": "demo.teams_secret_url", "params": {"note": "ordinary"}},
            headers=_h("dkey"),
        )
    approval_id = r1.json()["approval_id"]
    assert approval_id is not None

    engine = client.app.state.engine  # type: ignore[attr-defined]
    audit_row = engine.conn.execute(
        "SELECT * FROM actions_audit WHERE action_type='demo.teams_secret_url' ORDER BY id LIMIT 1"
    ).fetchone()
    assert SECRET_WEBHOOK not in json.dumps(dict(audit_row), default=str)

    approvals_row = engine.conn.execute(
        "SELECT * FROM approvals WHERE id=?", (approval_id,)
    ).fetchone()
    assert SECRET_WEBHOOK not in json.dumps(dict(approvals_row), default=str)

    exported = export_rows(engine.conn)
    assert SECRET_WEBHOOK not in json.dumps(exported, default=str)

    assert SECRET_WEBHOOK not in caplog.text

    # A forced failure whose own exception text would otherwise embed the URL.
    fail_next["on"] = True
    caplog.clear()
    with caplog.at_level("WARNING"):
        r2 = client.post(
            "/v1/decide",
            json={"action_type": "demo.teams_secret_url", "params": {"note": "forces a failure"}},
            headers=_h("dkey"),
        )
    assert r2.status_code == 200, r2.text
    assert SECRET_WEBHOOK not in caplog.text
    assert "the Teams webhook" in caplog.text
