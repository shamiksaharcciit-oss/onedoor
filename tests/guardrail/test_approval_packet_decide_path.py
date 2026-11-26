"""Commit 5 (0.13): `cas_approve`/`deny` build and record the real packet at
decide time, sourced from the approval's own PROPOSED row -- never from a
live policy lookup, and never from any PROPOSED row but the earliest, even
when a resumed propose call under the same `approval_id` has added a
second one.
"""

from __future__ import annotations

from sqlite3 import Connection

from onedoor.guardrail import approvals, policy_loader
from onedoor.guardrail.decision import PermittedIntent, decide_and_reserve
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute
from onedoor.guardrail.models import ActionResult, Bounds, Policy, Tier
from onedoor.guardrail.registry import ConnectorRegistry
from onedoor.permit import approval_packet
from onedoor.store.clock import from_iso
from tests.conftest import FROZEN_NOW, make_request


def _proposed_policy_version(conn: Connection, approval_id: int) -> str:
    proposed_id = approvals.proposed_audit_id(conn, approval_id)
    assert proposed_id is not None
    row = conn.execute(
        "SELECT policy_version FROM actions_audit WHERE id=?", (proposed_id,)
    ).fetchone()
    return str(row["policy_version"])


def _bump_global_policy_version(conn: Connection, marker: str) -> None:
    """Changes the policy snapshot hash (`policy_current.version_hash`) by
    upserting an unrelated policy -- `policy_loader.upsert` hashes the
    whole table, so any content change moves it, demo.confirm's own
    policy included or not."""
    policy_loader.upsert(
        conn,
        Policy(action_type=marker, tier=Tier.OBSERVE, bounds=Bounds(strict_params=False)),
    )


def test_a_policy_edit_between_propose_and_approve_is_never_consulted(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    result = evaluate_and_execute(
        make_request("demo.confirm", now=FROZEN_NOW),
        conn=conn,
        registry=registry,
        config=config,
        now=FROZEN_NOW,
    )
    assert result.approval_id is not None
    aid = result.approval_id
    original_policy_version = _proposed_policy_version(conn, aid)

    _bump_global_policy_version(conn, "demo.marker_1")
    live_policy_version = conn.execute(
        "SELECT version_hash FROM policy_current WHERE id=1"
    ).fetchone()["version_hash"]
    assert live_policy_version != original_policy_version, (
        "the edit must actually change the live policy snapshot, or this test proves nothing"
    )

    approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW)
    row = conn.execute("SELECT packet_digest FROM approvals WHERE id=?", (aid,)).fetchone()

    approval_row = conn.execute(
        "SELECT proposed_by, created_at, expires_at, request_json FROM approvals WHERE id=?",
        (aid,),
    ).fetchone()
    request = approvals.loads_request(approval_row["request_json"])
    proposed_id = approvals.proposed_audit_id(conn, aid)
    proposed_row = conn.execute(
        "SELECT effective_tier, reason_code FROM actions_audit WHERE id=?", (proposed_id,)
    ).fetchone()
    expected_packet = approval_packet.build_packet(
        approval_id=aid,
        action_type=request.action_type,
        tier=Tier(int(proposed_row["effective_tier"])).name.lower(),
        rule=str(proposed_row["reason_code"]),
        params=request.params,
        proposed_by=approval_row["proposed_by"],
        cost_eur=request.cost_eur,
        created_at=from_iso(approval_row["created_at"]),
        expires_at=from_iso(approval_row["expires_at"]),
        policy_version=original_policy_version,
    )
    assert row["packet_digest"] == approval_packet.packet_digest(expected_packet)


def test_a_resumed_propose_adding_a_second_proposed_row_still_uses_the_first(
    conn: Connection, config: EngineConfig
) -> None:
    def _propose() -> ActionResult | PermittedIntent:
        return decide_and_reserve(
            make_request("demo.confirm", now=FROZEN_NOW),
            conn=conn,
            config=config,
            now=FROZEN_NOW,
            thread_id="thread-1",
            tool_call_id="call-1",
        )

    first = _propose()
    assert isinstance(first, ActionResult)
    aid = first.approval_id
    assert aid is not None
    first_policy_version = _proposed_policy_version(conn, aid)

    _bump_global_policy_version(conn, "demo.marker_2")

    second = _propose()
    assert isinstance(second, ActionResult)
    assert second.approval_id == aid, "the same resume key must reuse the same approval"

    # Two PROPOSED rows now share this approval_id; proposed_audit_id() must
    # still name the earliest.
    proposed_id = approvals.proposed_audit_id(conn, aid)
    rows = conn.execute(
        "SELECT id, policy_version FROM actions_audit WHERE approval_id=? AND kind='decision' "
        "ORDER BY id ASC",
        (aid,),
    ).fetchall()
    assert len(rows) == 2, "the resumed propose must have added a second PROPOSED row"
    assert proposed_id == rows[0]["id"]
    assert rows[0]["policy_version"] == first_policy_version
    assert rows[1]["policy_version"] != first_policy_version

    approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW)

    approval_row = conn.execute(
        "SELECT proposed_by, created_at, expires_at, request_json FROM approvals WHERE id=?",
        (aid,),
    ).fetchone()
    request = approvals.loads_request(approval_row["request_json"])
    proposed_row = conn.execute(
        "SELECT effective_tier, reason_code FROM actions_audit WHERE id=?", (proposed_id,)
    ).fetchone()
    expected_packet = approval_packet.build_packet(
        approval_id=aid,
        action_type=request.action_type,
        tier=Tier(int(proposed_row["effective_tier"])).name.lower(),
        rule=str(proposed_row["reason_code"]),
        params=request.params,
        proposed_by=approval_row["proposed_by"],
        cost_eur=request.cost_eur,
        created_at=from_iso(approval_row["created_at"]),
        expires_at=from_iso(approval_row["expires_at"]),
        policy_version=first_policy_version,
    )
    written = conn.execute("SELECT packet_digest FROM approvals WHERE id=?", (aid,)).fetchone()
    assert written["packet_digest"] == approval_packet.packet_digest(expected_packet), (
        "the packet must use the EARLIEST PROPOSED row's policy_version, never the second"
    )
