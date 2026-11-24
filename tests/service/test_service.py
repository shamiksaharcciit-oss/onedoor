"""Decision service: auth roles, decide/report over the wire, approvals, kill switch."""

from __future__ import annotations

import json
import tempfile
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from onedoor.export import export_rows
from onedoor.guardrail import approvals
from onedoor.guardrail.models import ActionRequest, Source
from onedoor.service.app import create_app
from onedoor.store.clock import now_utc
from onedoor.store.db import tx

ROOT = Path(__file__).parent.parent.parent


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")
    app = create_app(
        db_path=tempfile.mktemp(suffix=".db"),
        policies=str(ROOT / "config" / "policies.yaml"),
    )
    return TestClient(app)


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def client_two_decide_keys(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey1,dkey2")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")
    app = create_app(
        db_path=tempfile.mktemp(suffix=".db"),
        policies=str(ROOT / "config" / "policies.yaml"),
    )
    return TestClient(app)


def test_auth_is_required_and_roles_split(client: TestClient) -> None:
    assert client.post("/v1/decide", json={"action_type": "demo.toggle"}).status_code == 401
    assert (
        client.post("/v1/killswitch", json={"engaged": True}, headers=_h("dkey")).status_code == 403
    )  # decide key lacks admin


def test_a_decide_key_can_neither_approve_nor_move_the_kill_switch(client: TestClient) -> None:
    """The credential an enforcement point holds reaches no operator route: not
    approve, not deny, not the approvals list, and not the kill switch in either
    direction -- releasing it is the dangerous one."""
    for path in ("/v1/approvals/1/approve", "/v1/approvals/1/deny", "/v1/approvals/1/grant"):
        assert client.post(path, headers=_h("dkey")).status_code == 403
    assert client.get("/v1/approvals", headers=_h("dkey")).status_code == 403
    for engaged in (True, False):
        r = client.post("/v1/killswitch", json={"engaged": engaged}, headers=_h("dkey"))
        assert r.status_code == 403


def _permit(client: TestClient) -> int:
    r = client.post(
        "/v1/decide",
        json={"action_type": "demo.toggle", "params": {"target": "demo.lamp", "state": "on"}},
        headers=_h("dkey"),
    )
    assert r.json()["decision"] == "permitted"
    return int(r.json()["intent_audit_id"])


def test_an_admin_key_is_refused_on_decide_and_report(client: TestClient) -> None:
    """Each key holds one role. An admin key is not a decide key with extra rights."""
    r = client.post(
        "/v1/decide",
        json={"action_type": "demo.toggle", "params": {"target": "demo.lamp", "state": "on"}},
        headers=_h("akey"),
    )
    assert r.status_code == 403
    intent = _permit(client)
    report = {"intent_audit_id": intent, "outcome": "success"}
    assert client.post("/v1/report", json=report, headers=_h("akey")).status_code == 403
    assert client.post("/v1/report", json=report, headers=_h("dkey")).status_code == 200


def test_a_report_is_accepted_only_from_the_decide_key_that_received_the_permit(
    client_two_decide_keys: TestClient,
) -> None:
    """Two decide keys, same scope, same role -- but the permit belongs to
    whichever one actually received it, not to the scope."""
    client = client_two_decide_keys
    r = client.post(
        "/v1/decide",
        json={"action_type": "demo.toggle", "params": {"target": "demo.lamp", "state": "on"}},
        headers=_h("dkey1"),
    )
    assert r.json()["decision"] == "permitted"
    intent = int(r.json()["intent_audit_id"])
    report = {"intent_audit_id": intent, "outcome": "success"}

    wrong_key = client.post("/v1/report", json=report, headers=_h("dkey2"))
    assert wrong_key.status_code == 404
    assert wrong_key.json()["detail"] == f"absent: no pending intent {intent}", (
        "a different decide key must get the EXACT detail text a genuinely unknown "
        "handle for this same id would get, not a message that reveals the intent "
        "exists but was received by someone else"
    )

    unknown_handle = client.post(
        "/v1/report",
        json={"intent_audit_id": intent + 999, "outcome": "success"},
        headers=_h("dkey2"),
    )
    assert unknown_handle.status_code == 404
    assert unknown_handle.json()["detail"] == f"absent: no pending intent {intent + 999}"

    right_key = client.post("/v1/report", json=report, headers=_h("dkey1"))
    assert right_key.status_code == 200


def test_a_report_against_a_pre_upgrade_row_with_no_recorded_decide_key_is_refused(
    client: TestClient,
) -> None:
    """`decide_principal` is NULL on a row written before
    this column existed (simulated here, since a fresh store can't produce one
    honestly) -- it carries no identity to prove the reporting key is the one that
    received it, so a report against it fails closed, with the same refusal an
    unknown handle gets, never a permissive pass-through for an old row.
    """
    intent = _permit(client)
    conn = client.app.state.engine.conn  # type: ignore[attr-defined]
    with tx(conn):
        conn.execute("DROP TRIGGER actions_audit_no_update")
        conn.execute("UPDATE actions_audit SET decide_principal=NULL WHERE id=?", (intent,))
        conn.execute(
            "CREATE TRIGGER actions_audit_no_update BEFORE UPDATE ON actions_audit "
            "BEGIN SELECT RAISE(ABORT, 'actions_audit is append-only'); END"
        )

    report = {"intent_audit_id": intent, "outcome": "success"}
    refused = client.post("/v1/report", json=report, headers=_h("dkey"))
    assert refused.status_code == 404
    assert refused.json()["detail"] == f"absent: no pending intent {intent}"


def test_one_credential_cannot_both_propose_and_approve(client: TestClient) -> None:
    proposed = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h("dkey"),
    ).json()
    assert proposed["decision"] == "proposed"
    approve = f"/v1/approvals/{proposed['approval_id']}/approve"
    assert client.post(approve, headers=_h("dkey")).status_code == 403
    r = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h("akey"),
    )
    assert r.status_code == 403


def test_a_key_configured_for_both_roles_stops_the_service_from_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refused when the service is built, not on first use -- and without echoing the
    key, which would put a secret in a startup log."""
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey,shared-secret-value")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey,shared-secret-value")
    with pytest.raises(RuntimeError, match="both") as refused:
        create_app(
            db_path=tempfile.mktemp(suffix=".db"),
            policies=str(ROOT / "config" / "policies.yaml"),
        )
    assert "shared-secret-value" not in str(refused.value)


def test_decide_permit_then_report(client: TestClient) -> None:
    r = client.post(
        "/v1/decide",
        json={"action_type": "demo.toggle", "params": {"target": "demo.lamp", "state": "on"}},
        headers=_h("dkey"),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["decision"] == "permitted"
    assert body["intent_audit_id"] is not None
    rep = client.post(
        "/v1/report",
        json={
            "intent_audit_id": body["intent_audit_id"],
            "outcome": "success",
            "payload": {"done": 1},
        },
        headers=_h("dkey"),
    )
    assert rep.status_code == 200
    assert rep.json()["decision"] == "executed"
    # double report of the same intent is refused
    again = client.post(
        "/v1/report",
        json={"intent_audit_id": body["intent_audit_id"], "outcome": "success"},
        headers=_h("dkey"),
    )
    assert again.status_code == 404


def test_a_replayed_decide_carries_the_same_id_field_as_the_live_answer(
    client: TestClient,
) -> None:
    """A repeated `request_id` against one process already returns the first
    decision outright (decide_and_reserve's prior-result check) -- this is
    about the REPLY SHAPE, not the dedup itself: the live answer and the
    replayed answer must name the permitted row under the SAME field, not
    `intent_audit_id` for one and `audit_id` for the other."""
    body = {"action_type": "demo.toggle", "params": {"target": "demo.lamp", "state": "on"}}
    request_id = "8e2a1c44-0000-4000-8000-00000000abcd"

    live = client.post("/v1/decide", json={**body, "request_id": request_id}, headers=_h("dkey"))
    assert live.status_code == 200
    live_body = live.json()
    assert live_body["decision"] == "permitted"
    assert live_body["intent_audit_id"] is not None

    replayed = client.post(
        "/v1/decide", json={**body, "request_id": request_id}, headers=_h("dkey")
    )
    assert replayed.status_code == 200
    replayed_body = replayed.json()

    assert replayed_body["intent_audit_id"] == live_body["intent_audit_id"], (
        "the replay must name the same row under the same field the live answer used"
    )
    assert replayed_body["decision_ref"] == live_body["decision_ref"]


def test_bounds_denial_over_the_wire(client: TestClient) -> None:
    r = client.post(
        "/v1/decide",
        json={"action_type": "demo.toggle", "params": {"target": "demo.lamp", "state": "up"}},
        headers=_h("dkey"),
    )
    assert r.json()["decision"] == "denied"
    assert r.json()["reason"] == "bounds"


def test_an_unlisted_action_is_refused_over_http_in_words_a_caller_can_act_on(
    client: TestClient,
) -> None:
    r = client.post(
        "/v1/decide", json={"action_type": "demo.unlisted", "params": {"x": 1}}, headers=_h("dkey")
    )
    body = r.json()
    assert r.status_code == 200
    assert body["decision"] == "denied" and body["reason"] == "default_deny"
    assert body["approval_id"] is None
    assert "declare" in body["detail"]
    assert client.get("/v1/approvals", headers=_h("akey")).json() == []


def test_a_tier3_proposal_is_approved_by_an_admin_key(client: TestClient) -> None:
    r = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h("dkey"),
    )
    body = r.json()
    assert body["decision"] == "proposed" and body["reason"] == "tier_confirm"
    aid = body["approval_id"]

    pending = client.get("/v1/approvals", headers=_h("akey")).json()
    assert [p["id"] for p in pending] == [aid]

    ok = client.post(f"/v1/approvals/{aid}/approve", headers=_h("akey"))
    assert ok.status_code == 200
    assert ok.json()["decision"] == "permitted"  # obligation handed back for enforcement


def test_the_proposing_decide_key_can_report_an_admin_approved_intent(
    client: TestClient,
) -> None:
    """The admin key that calls /approve cannot be the resumed intent's own
    principal -- each key holds exactly one role, and /v1/report is gated on
    require_decide, never require_admin. Found by reproducing it directly: an
    admin-approved intent's decide_principal was NULL, so /v1/report refused
    the very decide key that proposed the action, 404, as if the intent did
    not exist -- not a 403 naming the wrong key, the same "absent" a stranger
    gets. decide_and_reserve's resume must carry the proposer's own
    principal, not the admin's and not None.
    """
    proposed = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h("dkey"),
    ).json()
    aid = proposed["approval_id"]

    approved = client.post(f"/v1/approvals/{aid}/approve", headers=_h("akey"))
    assert approved.status_code == 200
    intent_audit_id = approved.json()["intent_audit_id"]
    assert intent_audit_id is not None

    report = client.post(
        "/v1/report",
        json={"intent_audit_id": intent_audit_id, "outcome": "success", "payload": {}},
        headers=_h("dkey"),
    )
    assert report.status_code == 200
    assert report.json()["decision"] == "executed"


def test_an_approval_is_consumed_even_when_its_resumption_is_denied(client: TestClient) -> None:
    proposed = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h("dkey"),
    ).json()
    approval_id = proposed["approval_id"]
    client.post("/v1/killswitch", json={"engaged": True}, headers=_h("akey"))

    resumed = client.post(f"/v1/approvals/{approval_id}/approve", headers=_h("akey"))
    assert resumed.json()["decision"] == "denied"
    assert resumed.json()["reason"] == "kill_switch"
    engine = client.app.state.engine  # type: ignore[attr-defined]
    state = engine.conn.execute("SELECT state FROM approvals WHERE id=?", (approval_id,))
    assert state.fetchone()[0] == "consumed"

    client.post("/v1/killswitch", json={"engaged": False}, headers=_h("akey"))
    later = client.post(
        "/v1/decide",
        json={
            "action_type": "money.transfer",
            "params": {"amount_eur": 5},
            "approval_ref": approval_id,
        },
        headers=_h("dkey"),
    ).json()
    assert later["decision"] != "permitted", "a consumed approval grants nothing"


def test_the_grant_route_approves_without_resuming(client: TestClient) -> None:
    """`/grant` is `cas_approve` alone: the row ends up `approved`, not `consumed`,
    and nothing executes -- unlike `/approve`, which still resumes immediately
    (`test_a_tier3_proposal_is_approved_by_an_admin_key`, unchanged)."""
    proposed = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": {"amount_eur": 5}},
        headers=_h("dkey"),
    ).json()
    approval_id = proposed["approval_id"]

    granted = client.post(f"/v1/approvals/{approval_id}/grant", headers=_h("akey"))
    assert granted.status_code == 200
    engine = client.app.state.engine  # type: ignore[attr-defined]
    row = engine.conn.execute("SELECT state FROM approvals WHERE id=?", (approval_id,)).fetchone()
    assert row[0] == "approved"
    intents = engine.conn.execute("SELECT COUNT(*) FROM actions_audit WHERE kind='exec_intent'")
    assert intents.fetchone()[0] == 0, "granting alone must not execute anything"

    # The ref it leaves behind resumes exactly by approval reference.
    resumed = client.post(
        "/v1/decide",
        json={
            "action_type": "money.transfer",
            "params": {"amount_eur": 5},
            "approval_ref": approval_id,
        },
        headers=_h("dkey"),
    )
    assert resumed.json()["decision"] == "permitted"


def test_grant_refuses_the_proposer_the_same_way_approve_does(client: TestClient) -> None:
    """The self-approval check lives in `cas_approve` itself, so `/grant`
    inherits it structurally -- demonstrated here the same way the engine-level
    refusal is: by making the granting principal equal the recorded proposer."""
    engine = client.app.state.engine  # type: ignore[attr-defined]
    admin_principal = engine.principal("akey")
    with tx(engine.conn):
        approval_id = approvals.create(
            engine.conn,
            ActionRequest(
                request_id=uuid4(),
                action_type="money.transfer",
                params={"amount_eur": 5},
                source=Source.LLM,
                rationale="test",
                created_at=now_utc(),
            ),
            3600,
            now_utc(),
            proposed_by=admin_principal,
        )

    refused = client.post(f"/v1/approvals/{approval_id}/grant", headers=_h("akey"))
    assert refused.status_code == 409
    assert "proposed" in refused.json()["detail"]
    row = engine.conn.execute("SELECT state FROM approvals WHERE id=?", (approval_id,)).fetchone()
    assert row[0] == "pending"


def test_kill_switch_clamps_and_health_reports(client: TestClient) -> None:
    client.post("/v1/killswitch", json={"engaged": True}, headers=_h("akey"))
    r = client.post(
        "/v1/decide",
        json={"action_type": "demo.toggle", "params": {"target": "demo.lamp", "state": "on"}},
        headers=_h("dkey"),
    )
    assert r.json()["decision"] == "denied" and r.json()["reason"] == "kill_switch"
    assert client.get("/v1/health").json()["kill_switch"] is True


# --- approval_ref over HTTP ---------------------------------------------------------


def _approval_ref_status(client: TestClient) -> str | None:
    row = client.app.state.engine.conn.execute(  # type: ignore[attr-defined]
        "SELECT approval_ref_status FROM actions_audit ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row["approval_ref_status"]


def _approved_ref(
    client: TestClient, params: dict[str, object], *, proposing_key: str = "dkey"
) -> int:
    """An approval already granted, sitting `approved` and unconsumed (ND-009).

    Built directly against the engine's own connection -- the admin HTTP route
    (`/v1/approvals/{id}/approve`) executes immediately and never leaves an
    `approved`-but-unconsumed row for a PEP to resume, so this is the only way to
    reach the state `approval_ref` exists to resume.

    `proposed_by` is set to `proposing_key`'s own fingerprint, the same value
    the real HTTP propose path would have recorded for whichever decide key
    later presents the ref -- this fixture skips the HTTP propose call, not
    the identity it would have authenticated.
    """
    engine = client.app.state.engine  # type: ignore[attr-defined]
    now = now_utc()
    request = ActionRequest(
        request_id=uuid4(),
        action_type="money.transfer",
        params=params,  # type: ignore[arg-type]
        source=Source.LLM,
        rationale="wo-d1 step 2 fixture",
        created_at=now,
    )
    with tx(engine.conn):
        approval_id = approvals.create(
            engine.conn,
            request,
            engine.config.approval_ttl_seconds,
            now,
            proposed_by=engine.principal(proposing_key),
        )
        approvals.cas_approve(engine.conn, approval_id, "human-1", now)
    return approval_id


def test_a_valid_approval_ref_over_http_reaches_the_engine_and_is_honored(
    client: TestClient,
) -> None:
    params = {"to": "acme-gmbh", "amount_eur": "40.00"}
    approval_id = _approved_ref(client, params)

    r = client.post(
        "/v1/decide",
        json={"action_type": "money.transfer", "params": params, "approval_ref": approval_id},
        headers=_h("dkey"),
    )
    assert r.status_code == 200
    assert r.json()["decision"] == "permitted", r.json()
    assert _approval_ref_status(client) == "honored"


def test_a_malformed_approval_ref_is_refused_in_the_engines_own_words(
    client: TestClient,
) -> None:
    """An ID no approval was ever created for: refused as `unknown`, never an error.

    The action still re-evaluates on its own merits -- money.transfer is Tier 3 with
    no approval attached, so it proposes exactly as it would with no ref at all
    (ND-009: a bad ref evaluates as absent, and never errors).
    """
    r = client.post(
        "/v1/decide",
        json={
            "action_type": "money.transfer",
            "params": {"to": "acme-gmbh", "amount_eur": "40.00"},
            "approval_ref": 999999,
        },
        headers=_h("dkey"),
    )
    assert r.status_code == 200
    assert r.json()["decision"] == "proposed"
    assert _approval_ref_status(client) == "unknown"


def test_no_approval_ref_behaves_exactly_as_today(client: TestClient) -> None:
    r = client.post(
        "/v1/decide",
        json={
            "action_type": "money.transfer",
            "params": {"to": "acme-gmbh", "amount_eur": "40.00"},
        },
        headers=_h("dkey"),
    )
    assert r.status_code == 200
    assert r.json()["decision"] == "proposed"
    assert _approval_ref_status(client) == "absent"


# --- no_effect over HTTP -----------------------------------------------------------


def test_no_effect_on_a_timeout_is_accepted_and_ignored_over_http(client: TestClient) -> None:
    """AADP -03 §4.1 requires a PDP to IGNORE `no_effect` on any outcome but
    `failure`, never refuse the report over it."""
    r = client.post(
        "/v1/decide",
        json={"action_type": "demo.capped", "params": {}},
        headers=_h("dkey"),
    )
    intent_audit_id = r.json()["intent_audit_id"]
    rep = client.post(
        "/v1/report",
        json={"intent_audit_id": intent_audit_id, "outcome": "timeout", "no_effect": True},
        headers=_h("dkey"),
    )
    assert rep.status_code == 200
    assert rep.json()["decision"] == "failed", "a timeout still settles; no_effect had no bearing"


def test_no_effect_on_a_failure_never_releases_the_rate_budget_over_http(
    client: TestClient,
) -> None:
    """`demo.capped` allows 2 calls/day. A no_effect failure must not give the slot
    back, so a third call the same day still exhausts the cap (-03 §4.1)."""

    def _spend() -> int:
        r = client.post(
            "/v1/decide", json={"action_type": "demo.capped", "params": {}}, headers=_h("dkey")
        )
        return r.json()["intent_audit_id"]

    first = _spend()
    client.post(
        "/v1/report",
        json={"intent_audit_id": first, "outcome": "failure", "no_effect": True},
        headers=_h("dkey"),
    )
    second = _spend()
    assert second is not None

    third = client.post(
        "/v1/decide", json={"action_type": "demo.capped", "params": {}}, headers=_h("dkey")
    )
    assert third.json()["decision"] == "denied"
    assert third.json()["reason"] == "rate_exhausted", (
        "the no_effect report must not have freed the slot"
    )


# --- a malformed approval_ref -------------------------------------------------------


def test_a_malformed_approval_ref_is_refused_in_the_http_layers_own_words(
    client: TestClient,
) -> None:
    """`approval_ref` is `int | None` on the wire (DecideBody). A wrong-typed value
    (a string that is not an integer) never reaches the engine at all: FastAPI/
    Pydantic's body validation refuses it with a 422 and its own message before
    `decide()` runs. This is DIFFERENT from an `int` that names no approval (the
    "unknown" case, which the engine itself refuses) -- this is a
    value the wire schema itself cannot accept.

    The client receives the HTTP layer's words, not the engine's,
    and that is pinned here rather than rewritten -- -03 does not require the engine
    to see a value its own wire type already rejects.
    """
    r = client.post(
        "/v1/decide",
        json={
            "action_type": "money.transfer",
            "params": {"to": "acme-gmbh", "amount_eur": "40.00"},
            "approval_ref": "not-a-number",
        },
        headers=_h("dkey"),
    )
    assert r.status_code == 422, "a wrong-typed approval_ref is refused before decide() runs"
    detail = r.json()["detail"]
    assert isinstance(detail, list) and detail, "FastAPI's own validation-error shape"
    assert detail[0]["loc"] == ["body", "approval_ref"]
    assert detail[0]["type"] == "int_parsing"
    assert "integer" in detail[0]["msg"], (
        f"the client must receive the HTTP layer's own words, got: {detail[0]['msg']!r}"
    )


# --- request_id is the join field ---------------------------------------------------


def test_request_id_survives_decide_to_audit_row_to_export_unchanged(
    client: TestClient,
) -> None:
    """The value on the wire (DecideBody.request_id, app.py:95), the value stored
    (audit._row_values, audit.py:437: `str(request.request_id)`), and the value in
    the export (export.export_rows, generic over columns) must be the same string.

    This is the join field the onetrace extension uses (docs/EXPORT.md, "Join
    field"): if any of the three disagreed, a reader stitching a decide response to
    its audit/export row by request_id would silently join the wrong row.
    """
    known_id = "8e2a1c44-0000-4000-8000-00000000abcd"
    r = client.post(
        "/v1/decide",
        json={
            "action_type": "demo.toggle",
            "params": {"target": "demo.lamp", "state": "on"},
            "request_id": known_id,
        },
        headers=_h("dkey"),
    )
    assert r.status_code == 200
    assert r.json()["request_id"] == known_id, "the wire response must echo the same id"

    engine = client.app.state.engine  # type: ignore[attr-defined]
    row = engine.conn.execute(
        "SELECT id, request_id FROM actions_audit WHERE request_id=? ORDER BY id DESC LIMIT 1",
        (known_id,),
    ).fetchone()
    assert row is not None, "the audit row must be findable by the wire's own request_id"
    assert row["request_id"] == known_id

    exported = export_rows(engine.conn)
    exported_row = next(r for r in exported if r["id"] == row["id"])
    assert exported_row["request_id"] == known_id == row["request_id"] == r.json()["request_id"]


# --- the resume key (thread_id/tool_call_id) over HTTP -------------------------------


def test_a_resume_key_over_http_finds_its_own_pending_proposal(client: TestClient) -> None:
    """DecideBody.thread_id/tool_call_id -- the same resume key
    `decide_and_reserve` has taken as keyword arguments since 0.12 -- were never
    wired to this route: a caller retrying a tool call over HTTP minted a brand
    new, unrelated proposal every time, instead of finding the one it already
    made. Wiring them through is the whole fix; the resume semantics themselves
    (same key -> same row, scoped to the caller) are `decide_and_reserve`'s own
    and are exercised directly in `tests/guardrail/test_resume_key_scope.py`.
    """
    body = {
        "action_type": "money.transfer",
        "params": {"amount_eur": 5},
        "thread_id": "thread-1",
        "tool_call_id": "call-1",
    }
    first = client.post("/v1/decide", json=body, headers=_h("dkey")).json()
    assert first["decision"] == "proposed"
    assert first["approval_id"] is not None

    second = client.post("/v1/decide", json=body, headers=_h("dkey")).json()
    assert second["decision"] == "proposed"
    assert second["approval_id"] == first["approval_id"], (
        "a retried call at the same resume key must resume the same proposal, not mint a second one"
    )

    unrelated = client.post(
        "/v1/decide", json={**body, "tool_call_id": "call-2"}, headers=_h("dkey")
    ).json()
    assert unrelated["approval_id"] != first["approval_id"], (
        "a different tool_call_id is a different call and must still propose fresh"
    )


# --- the body's own numeric parsing (parse_float=Decimal) ----------------------------


def test_the_bodys_params_keep_every_digit_the_wire_sent_not_just_a_doubles(
    client: TestClient,
) -> None:
    """`/v1/decide`'s `body: DecideBody` parameter is bound by FastAPI/Pydantic's
    own automatic body parsing, which -- like stdlib `json.loads`'s own default --
    hands every JSON float to Python's native `float` (an IEEE double) before
    `ActionRequest` ever sees it. 0.12.1's own fix (`Decimal(repr(value))`) recovers
    the double's OWN text exactly, but it cannot recover digits the double never had
    room for in the first place: a wire value carrying more significant digits than
    a double holds is silently rounded away before 0.12.1's fix ever runs.

    Every other JSON ingress in this codebase already parses with
    `parse_float=Decimal` for exactly this reason; this route's own body, bound by
    FastAPI rather than an explicit `json.loads` call, was the one ingress still
    missing it -- flagged in advance by
    test_params_float_normalization.py's own
    test_a_decimal_valued_digest_is_stable_across_two_runs docstring as "the HTTP
    body's own future... 0.13, parse_float=Decimal".

    Sent as a raw body (not the `json=` kwarg, which would round the literal to a
    float before it ever left this test) so the exact digits on the wire are
    controlled here.
    """
    raw = b'{"action_type": "money.transfer", "params": {"amount_eur": 1234.100000000000000012345}}'
    r = client.post(
        "/v1/decide",
        content=raw,
        headers={**_h("dkey"), "Content-Type": "application/json"},
    )
    assert r.status_code == 200
    approval_id = r.json()["approval_id"]
    assert approval_id is not None

    engine = client.app.state.engine  # type: ignore[attr-defined]
    row = engine.conn.execute(
        "SELECT request_json FROM approvals WHERE id=?", (approval_id,)
    ).fetchone()
    # `params_raw` (the verbatim-text provenance field, E10) ALREADY carries every
    # digit the wire sent -- that is a separate capture, not this fix, and checking
    # it would pass regardless of whether `params` itself kept its precision. What
    # the engine actually evaluates against (bounds, caps, resume_digest, ...) is
    # `params`, so that is the field this test reads back.
    stored = json.loads(row["request_json"], parse_float=Decimal)
    assert stored["params"]["amount_eur"] == Decimal("1234.100000000000000012345"), (
        "the wire's own extra significant digits must survive into `params` -- what "
        "the engine actually evaluates -- not be rounded away by a float round-trip "
        f"first: {stored['params']['amount_eur']!r}"
    )
