"""Growth decisions in the usual views, read from the growth record and labelled so.

Studio's history and the viewer show growth decisions beside the actions. They read them
from `growth_events` only: the audit table, its row preimage, its receipts and its export
are untouched, and a decision reference issued before stays valid.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor import decision_ref
from onedoor.export import export_rows
from onedoor.guardrail import preimage
from onedoor.studio import server as studio_server
from onedoor.viewer.page import build_page
from tests.growth.test_growth_service import Deployment

ISSUER = "https://onedoor.example/growth-views"

ACTIONS_AUDIT_COLUMNS = (
    "id", "request_id", "kind", "parent_id", "action_type", "source", "params_json",
    "decision", "reason_code", "nominal_tier", "effective_tier", "detail", "connector_ok",
    "error", "payload_json", "approval_id", "undo_until", "undo_of", "created_at",
    "policy_version", "protocol", "budget_json", "outcome", "prev_hash", "seq", "row_hash",
    "sig", "key_id", "alg", "e_digest", "i_digest", "t_digest", "v_digest", "anchor_ref",
    "params_provenance", "payload_provenance", "malformed_kind", "canon_schema",
    "opaque_class", "approval_ref_status", "preimage_version", "evaluation_trace_json",
    "resumes_audit_id", "decide_principal", "resume_digest_expected", "resume_digest_actual",
    "permit_jti", "untrusted_matched_json", "sequence_events_considered",
    "sequence_rule_matched", "sequence_history_incomplete", "plan_ref",
    "plan_consumed_count_after", "plan_consumed_amount_after", "approvers_json",
    "escalated_to", "escalated_at", "resume_key_principal_mismatch", "resume_thread_id",
    "resume_tool_call_id", "packet_digest", "packet_format", "basis", "renderer",
    "unlisted_matched_json", "agent_identity_json",
)  # fmt: skip
"""The audit table as 0.15 found it. Growth adds nothing to it."""


@pytest.fixture
def dep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Deployment:
    monkeypatch.setenv("ONEDOOR_ISSUER", ISSUER)
    return Deployment(tmp_path, monkeypatch)


def _a_permit_and_a_refusal(dep: Deployment) -> tuple[str, str]:
    permit = dep.grow().json()["event_id"]
    refusal = dep.grow(
        payload={"node_type": "chunker.grown", "parent": "root", "privilege": ["pay"]}
    ).json()
    assert refusal["state"] == "denied", refusal
    return permit, refusal["event_id"]


def _audit_rows(dep: Deployment) -> int:
    return int(dep.conn.execute("SELECT COUNT(*) FROM actions_audit").fetchone()[0])


def _studio_history(dep: Deployment, tmp_path: Path) -> str:
    state = studio_server.open_state(str(dep.db), str(tmp_path / "studio.db"))
    try:
        response = TestClient(studio_server.create_app(state)).get("/history")
        assert response.status_code == 200
        return response.text
    finally:
        state.close()


def _growth_section(html: str) -> str:
    assert "Growth decisions" in html, "no growth section"
    return html[html.index("Growth decisions") :]


def test_a_growth_permit_and_a_refusal_show_in_both_views_with_their_label(
    dep: Deployment, tmp_path: Path
) -> None:
    permit, refusal = _a_permit_and_a_refusal(dep)
    for name, html in (
        ("studio history", _studio_history(dep, tmp_path)),
        ("viewer", build_page(dep.conn)),
    ):
        section = _growth_section(html)
        assert "from the growth record, not the audit chain" in section, name
        assert section.count("growth record") >= 3, f"{name}: each entry carries its label"
        assert "permit" in section and "deny" in section, name
        assert "privilege_exceeds_meet" in section, name
        if name == "studio history":
            assert permit in section and refusal in section, name


def test_the_audit_table_and_its_row_preimage_are_unchanged_and_never_written(
    dep: Deployment, tmp_path: Path
) -> None:
    columns = tuple(r[1] for r in dep.conn.execute("PRAGMA table_info(actions_audit)"))
    assert columns == ACTIONS_AUDIT_COLUMNS
    assert preimage.CURRENT_VERSION == "onedoor/row-preimage/9"
    assert preimage.version_for({}) == "onedoor/row-preimage/8"
    assert preimage.version_for({"agent_identity_json": '[{"profile":"other"}]'}) == (
        "onedoor/row-preimage/9"
    )
    before = _audit_rows(dep)
    _a_permit_and_a_refusal(dep)
    _studio_history(dep, tmp_path)
    build_page(dep.conn)
    assert _audit_rows(dep) == before, "growth and its views add no audit row"


def test_a_decision_reference_issued_before_still_verifies(dep: Deployment, tmp_path: Path) -> None:
    decided = dep.client.post(
        "/v1/decide",
        json={"action_type": "chunk.write", "params": {}},
        headers={"Authorization": f"Bearer {dep.govern}"},
    ).json()
    ref = decided.get("decision_ref")
    assert ref is not None, decided
    _a_permit_and_a_refusal(dep)
    _studio_history(dep, tmp_path)
    build_page(dep.conn)
    rows = [json.loads(json.dumps(row)) for row in export_rows(dep.conn)]
    result = decision_ref.check(ref, rows)
    assert result.status == decision_ref.MATCHES, result


def test_the_live_page_shows_each_growth_workflow_s_state_read_only(
    dep: Deployment, tmp_path: Path
) -> None:
    """Design v3.3: a read-only line per workflow (normal, reduced or stopped, with the
    anchor) at viewer role and above, and no growth control."""
    dep.grow()
    dep.conn.execute(
        "INSERT INTO growth_workflow_state (workflow, state, anchor_events, "
        "anchor_last_event_id, stopped_reason, updated_at) VALUES "
        "('ingest', 'stopped', 1, 'ingest-000000', 'the console refused the record', 'now') "
        "ON CONFLICT(workflow) DO UPDATE SET state='stopped', anchor_events=1, "
        "anchor_last_event_id='ingest-000000', stopped_reason='the console refused the record'"
    )
    state = studio_server.open_state(str(dep.db), str(tmp_path / "studio.db"))
    try:
        html = TestClient(studio_server.create_app(state)).get("/state").text
    finally:
        state.close()
    assert "Growth workflows" in html, "no growth status line"
    panel = html[html.index("Growth workflows") :]
    panel = panel[: panel.index("</div>")]
    assert "ingest" in panel and "stopped" in panel
    assert "the console refused the record" in panel
    assert "1 event(s), up to" in panel and "ingest-000000" in panel
    assert "<form" not in panel and "<button" not in panel, "read only: no control"
