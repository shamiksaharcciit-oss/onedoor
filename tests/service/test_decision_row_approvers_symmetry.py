"""`approvers` names whoever decided the proposal a decision row resumes --
approved it (`cas_approve`) or denied it (`deny`) -- the same way `basis`
already names the channel the same way whichever verdict it reaches
(`test_admin_approve_deny_same_channel.py`). Before this fix, `deny()`'s own
`PolicyDecision` never set `approvers`, so every denial exported `None`
there while the sibling approval, through the same route, exported a real
list.

Two routes, each voting one approval each way: admin key (`state.principal`)
and link (`claims.recipient` -- the link's addressee, a bearer-link holder,
not necessarily a signed-in person, same identity space whichever verdict
the link token names).
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor.decision_digest import canonical_row_record
from onedoor.guardrail import approval_link, approvals, policy_loader
from onedoor.guardrail.approval_link import NotifyConfig
from onedoor.guardrail.models import ApprovalNotify, ApprovalPolicy, Bounds, Policy, Tier
from onedoor.service.app import create_app
from onedoor.store.clock import now_utc

ROOT = Path(__file__).parent.parent.parent
ADMIN = "Zq-admin-secret-9f"
DECIDE = "Wx-decide-secret-3c"
KEYS = {"k1": b"a-test-signing-key-at-least-32-bytes-long!!"}
ISSUER = "test-deployment"
RECIPIENT = "ops@example.test"
PAY = "money.transfer"


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", DECIDE)
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", ADMIN)
    app = create_app(
        db_path=tempfile.mktemp(suffix=".db"),
        policies=str(ROOT / "config" / "policies.yaml"),
        notify_config=NotifyConfig(
            approval_link_base_url="https://onedoor.example/links",
            approval_link_signing_keys=KEYS,
            approval_link_signing_key_id="k1",
            approval_link_issuer=ISSUER,
        ),
    )
    return TestClient(app)


def _propose(client: TestClient) -> int:
    r = client.post(
        "/v1/decide",
        json={"action_type": PAY, "params": {"amount_eur": 5}},
        headers=_h(DECIDE),
    )
    assert r.json()["decision"] == "proposed"
    return int(r.json()["approval_id"])


def _exported_approvers_of_last_row(client: TestClient) -> list[str] | None:
    """The row the immediately preceding call just wrote -- `approval_id` is not
    yet a reliable join key for the resumed row here (that is gap 2, its own
    commit); `MAX(id)` sidesteps it, since each decide/approve/deny call under
    test writes exactly one `actions_audit` row, last."""
    engine = client.app.state.engine  # type: ignore[attr-defined]
    row = engine.conn.execute(
        "SELECT * FROM actions_audit WHERE id=(SELECT MAX(id) FROM actions_audit)"
    ).fetchone()
    exported = canonical_row_record(row)
    raw = exported.get("approvers_json")
    return None if raw is None else json.loads(raw)  # type: ignore[arg-type]


def test_admin_route_exports_approvers_the_same_way_for_approve_and_deny(
    client: TestClient,
) -> None:
    approved_id, denied_id = _propose(client), _propose(client)
    assert client.post(f"/v1/approvals/{approved_id}/approve", headers=_h(ADMIN)).status_code == 200
    approved = _exported_approvers_of_last_row(client)
    assert client.post(f"/v1/approvals/{denied_id}/deny", headers=_h(ADMIN)).status_code == 200
    denied = _exported_approvers_of_last_row(client)

    assert approved == denied, "the same admin key, the same route, must name the same decider"
    assert denied is not None


def test_link_route_exports_approvers_as_the_link_addressee_for_approve_and_deny(
    client: TestClient,
) -> None:
    engine = client.app.state.engine  # type: ignore[attr-defined]
    policy_loader.upsert(
        engine.conn,
        Policy(
            action_type=PAY,
            tier=Tier.CONFIRM,
            dry_run=True,
            bounds=Bounds(strict_params=False, required=["amount_eur"]),
            cost_param="amount_eur",
            approval=ApprovalPolicy(),
            approval_notify=ApprovalNotify(channel="email", recipient=RECIPIENT),
        ),
    )
    approved_id, denied_id = _propose(client), _propose(client)

    def _link(approval_id: int, action: str) -> str:
        digest = approvals.resume_digest(PAY, {"amount_eur": 5})
        return approval_link.issue(
            approval_id=approval_id,
            action=action,
            recipient=RECIPIENT,
            now=now_utc(),
            ttl_seconds=3600,
            signing_keys=KEYS,
            key_id="k1",
            issuer=ISSUER,
            request_digest=digest,
        )

    r1 = client.post(f"/v1/approvals/by-link/{_link(approved_id, 'approve')}")
    assert r1.status_code == 200
    # The link route votes (`cas_approve`, channel="link") and stops there --
    # the same way `/grant` does, by design (app.py's own docstring on
    # `/grant`): nothing resumes a link-granted approval through the link
    # route itself. Presenting `approval_ref` is how the proposing decide key
    # actually resumes one in production; `resumed_approvers` is read back
    # from `approvals.approvers_json` either way, so this still proves what
    # the link vote itself recorded.
    resume = client.post(
        "/v1/decide",
        json={"action_type": PAY, "params": {"amount_eur": 5}, "approval_ref": approved_id},
        headers=_h(DECIDE),
    )
    assert resume.json()["decision"] in {"permitted", "dry_run"}
    approved = _exported_approvers_of_last_row(client)
    r2 = client.post(f"/v1/approvals/by-link/{_link(denied_id, 'deny')}")
    assert r2.status_code == 200
    denied = _exported_approvers_of_last_row(client)

    assert approved == [RECIPIENT]
    assert denied == [RECIPIENT], (
        "the link's addressee -- the holder of a bearer link, not a signed-in "
        "person -- must be named the same way whichever verdict the token carries"
    )
