"""`Policy.sensitive_params` (onedoor 0.13) redacts the approval packet's
own copy of `params` (approval-packet-v1.md Sections 1-3) -- it says
nothing about what an approver is actually shown, since nothing today
shows the approver the packet itself. Checked directly, not assumed:

- the approval link's own GET confirmation page (`service/app.py`'s
  `approval_link_confirm`) returns exactly `{"valid", "action",
  "approval_id"}` -- `action` is the link's own action ("approve" or
  "deny", from its signed claims), never the policy's `action_type` and
  never `params`;
- the `teams` notify channel's message (`approval_notify.py::_send_teams`)
  names exactly `approval_id`, `action_type`, `cost_eur`, `proposed_by`,
  `expires_at`, and the two links -- its own docstring: "Never
  `request.params`";
- the `email` channel's body is exactly `"Approve: <url>\\nDeny: <url>"`
  (`approval_notify.py::notify`).

So a sensitive param's marker can never reach any of the three regardless
of whether `sensitive_params` lists it -- there is nothing for redaction to
remove there. This test pins that structurally (the exact field shapes),
not merely "the marker happens not to appear", so a later change that adds
any param content to a channel has to touch this test deliberately rather
than slip through unnoticed.
"""

from __future__ import annotations

import json
import re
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
MARKER = "zzq-marker-91f"

TEAMS_TEXT_RE = re.compile(
    r"^onedoor approval #\d+: [^,]+, cost: (?:not stated|[\d.]+ EUR), "
    r"proposed by \S+, expires [^\n]+\nApprove: \S+\nDeny: \S+$"
)
"""The exact literal shape `_send_teams` builds: approval_id, action_type,
cost_eur (as "not stated" or "<amount> EUR"), proposed_by, expires_at, and
the two links -- nothing else. A marker-shaped value could only appear
here as all or part of `action_type`/`proposed_by`, both excluded from
`[^,]+`/`\\S+` only in the sense that a match against this whole anchored
pattern leaves no room for an extra params field; the separate `MARKER not
in text` assertion below is what actually rules out the marker hiding
inside one of those two named fields themselves."""

EMAIL_BODY_RE = re.compile(r"^Approve: \S+\nDeny: \S+$")


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_the_marker_reaches_no_channel_the_approver_or_a_link_preview_sees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")

    sent_emails: list[tuple[str, str, str]] = []
    captured_teams: dict[str, dict[str, object]] = {}

    class _Resp:
        def close(self) -> None:
            pass

    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        captured_teams["body"] = json.loads(req.data.decode())
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    app = create_app(
        db_path=tempfile.mktemp(suffix=".db"),
        policies=str(ROOT / "config" / "policies.yaml"),
        notify_config=NotifyConfig(
            approval_link_base_url="https://onedoor.example/links",
            approval_link_signing_keys=KEYS,
            approval_link_signing_key_id="k1",
            approval_link_issuer="test-deployment",
            teams_webhook_url="https://teams.example/webhook/abc",
        ),
        send_email=lambda to, subject, body: sent_emails.append((to, subject, body)),
    )
    engine = app.state.engine  # type: ignore[attr-defined]
    policy_loader.upsert(
        engine.conn,
        Policy(
            action_type="demo.sensitive_notify_email",
            tier=Tier.CONFIRM,
            dry_run=True,
            bounds=Bounds(strict_params=False),
            sensitive_params=["national_id"],
            approval_notify=ApprovalNotify(channel="email", recipient="ops@example.test"),
        ),
    )
    policy_loader.upsert(
        engine.conn,
        Policy(
            action_type="demo.sensitive_notify_teams",
            tier=Tier.CONFIRM,
            dry_run=True,
            bounds=Bounds(strict_params=False),
            sensitive_params=["national_id"],
            approval_notify=ApprovalNotify(channel="teams", recipient="ops@example.test"),
        ),
    )
    client = TestClient(app)

    r_email = client.post(
        "/v1/decide",
        json={"action_type": "demo.sensitive_notify_email", "params": {"national_id": MARKER}},
        headers=_h("dkey"),
    )
    r_teams = client.post(
        "/v1/decide",
        json={"action_type": "demo.sensitive_notify_teams", "params": {"national_id": MARKER}},
        headers=_h("dkey"),
    )
    assert r_email.json()["approval_id"] is not None
    assert r_teams.json()["approval_id"] is not None

    # Email: exactly "Approve: <url>\nDeny: <url>", no params field at all.
    assert len(sent_emails) == 1
    _to, _subject, email_body = sent_emails[0]
    assert MARKER not in email_body
    assert EMAIL_BODY_RE.match(email_body), email_body

    # Teams: exactly the named Section-7-ish fields and the two links.
    teams_text = str(captured_teams["body"]["text"])
    assert MARKER not in teams_text
    assert TEAMS_TEXT_RE.match(teams_text), teams_text

    # The by-link GET page: exactly {"valid", "action", "approval_id"}.
    approve_line = next(line for line in email_body.splitlines() if line.startswith("Approve:"))
    token = approve_line.split("/links/", 1)[1]
    page = client.get(f"/v1/approvals/by-link/{token}")
    assert page.status_code == 200
    page_json = page.json()
    assert MARKER not in json.dumps(page_json)
    assert set(page_json.keys()) == {"valid", "action", "approval_id"}
    assert page_json["action"] == "approve"  # the link's own action, never the policy's
