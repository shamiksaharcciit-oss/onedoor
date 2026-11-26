"""approval-packet-v1.md Section 7 on the `approvals` row itself (migration
`0057`): "All four live beside `request_digest`/`approval_ref_status`
wherever those already travel: the `approvals` row, each decision row the
approval reaches, ..." -- `request_digest` does live on `approvals`
(migration `0030`); `approval_ref_status` does not (it is `actions_audit`
only, migration `0013`), so this is the same precedent as `request_digest`
specifically.

Commit 5: `cas_approve`/`deny` build the real packet themselves, from this
approval's own `PROPOSED` row and the approval's own frozen columns --
never from a caller-supplied value. Every expected digest here is
independently recomputed through the real `approval_packet.build_packet`/
`packet_digest` path from the same data, not hand-typed.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from sqlite3 import Connection

from onedoor.guardrail import approvals, policy_loader
from onedoor.guardrail.errors import NeedsMoreApprovers
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute
from onedoor.guardrail.models import ApprovalPolicy, Bounds, Policy, Tier
from onedoor.guardrail.registry import ConnectorRegistry
from onedoor.permit import approval_packet
from onedoor.store.clock import from_iso
from tests.conftest import FROZEN_NOW, make_request


def _row(conn: Connection, approval_id: int) -> dict[str, object]:
    row = conn.execute(
        "SELECT packet_digest, packet_format, basis, renderer FROM approvals WHERE id=?",
        (approval_id,),
    ).fetchone()
    assert row is not None
    return dict(row)


def _expected_packet_digest(conn: Connection, approval_id: int) -> str:
    """Independently recomputed, from the same real data `cas_approve`/`deny`
    themselves read -- the PROPOSED row's tier/rule/policy_version, and the
    approval row's own frozen columns -- through the real
    `approval_packet.build_packet`/`packet_digest` path."""
    proposed_id = approvals.proposed_audit_id(conn, approval_id)
    assert proposed_id is not None
    proposed_row = conn.execute(
        "SELECT effective_tier, reason_code, policy_version FROM actions_audit WHERE id=?",
        (proposed_id,),
    ).fetchone()
    approval_row = conn.execute(
        "SELECT proposed_by, created_at, expires_at, request_json FROM approvals WHERE id=?",
        (approval_id,),
    ).fetchone()
    request = approvals.loads_request(approval_row["request_json"])
    packet = approval_packet.build_packet(
        approval_id=approval_id,
        action_type=request.action_type,
        tier=Tier(int(proposed_row["effective_tier"])).name.lower(),
        rule=str(proposed_row["reason_code"]),
        params=request.params,
        proposed_by=approval_row["proposed_by"],
        cost_eur=request.cost_eur,
        created_at=from_iso(approval_row["created_at"]),
        expires_at=from_iso(approval_row["expires_at"]),
        policy_version=proposed_row["policy_version"],
    )
    return approval_packet.packet_digest(packet)


def _propose_single_approver(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> int:
    result = evaluate_and_execute(
        make_request("demo.confirm", now=FROZEN_NOW),
        conn=conn,
        registry=registry,
        config=config,
        now=FROZEN_NOW,
    )
    assert result.approval_id is not None
    return result.approval_id


def test_cas_approve_builds_and_writes_the_real_packet_when_it_resolves(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    aid = _propose_single_approver(conn, registry, config)
    expected_digest = _expected_packet_digest(conn, aid)
    approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW, channel="key", renderer="view/1")
    row = _row(conn, aid)
    assert row["packet_digest"] == expected_digest
    assert row["packet_format"] == approval_packet.FORMAT
    assert row["basis"] == "presented"
    assert row["renderer"] == "view/1"


def test_cas_approve_through_the_library_channel_records_stated_by_caller(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    aid = _propose_single_approver(conn, registry, config)
    approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW, channel="library")
    row = _row(conn, aid)
    assert row["basis"] == "stated_by_caller"
    assert row["renderer"] is None


def test_cas_approve_omitting_renderer_leaves_it_null_but_still_builds_the_packet(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    aid = _propose_single_approver(conn, registry, config)
    expected_digest = _expected_packet_digest(conn, aid)
    approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW)
    row = _row(conn, aid)
    assert row["packet_digest"] == expected_digest
    assert row["renderer"] is None


def _two_person(conn: Connection) -> None:
    policy_loader.upsert(
        conn,
        Policy(
            action_type="demo.two_person",
            tier=Tier.CONFIRM,
            dry_run=False,
            bounds=Bounds(strict_params=False),
            approval=ApprovalPolicy(two_person_above_eur=Decimal("100")),
        ),
    )


def _propose_two_person(conn: Connection, registry: ConnectorRegistry, config: EngineConfig) -> int:
    result = evaluate_and_execute(
        make_request("demo.two_person", {}, cost_eur=Decimal("500"), now=FROZEN_NOW),
        conn=conn,
        registry=registry,
        config=config,
        now=FROZEN_NOW,
    )
    assert result.approval_id is not None
    return result.approval_id


def test_a_vote_that_does_not_yet_resolve_the_approval_writes_none_of_the_four(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    _two_person(conn)
    aid = _propose_two_person(conn, registry, config)
    expected_digest = _expected_packet_digest(conn, aid)
    try:
        approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW)
        raised = False
    except NeedsMoreApprovers:
        raised = True
    assert raised, "a single vote above the two-person threshold must not resolve it"
    row = _row(conn, aid)
    assert row == {
        "packet_digest": None,
        "packet_format": None,
        "basis": None,
        "renderer": None,
    }

    # The second, resolving vote: now the real packet is built and written.
    # No channel was passed, so basis is omitted too -- never "presented" by
    # default (see test_an_omitted_channel_gives_no_basis_at_all below).
    approvals.cas_approve(conn, aid, "sess-2", FROZEN_NOW + timedelta(seconds=1))
    row = _row(conn, aid)
    assert row["packet_digest"] == expected_digest
    assert row["basis"] is None


def test_deny_builds_and_writes_the_real_packet_unconditionally(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    aid = _propose_single_approver(conn, registry, config)
    expected_digest = _expected_packet_digest(conn, aid)
    approvals.deny(conn, aid, "sess-1", FROZEN_NOW, channel="library")
    row = _row(conn, aid)
    assert row["packet_digest"] == expected_digest
    assert row["packet_format"] == approval_packet.FORMAT
    assert row["basis"] == "stated_by_caller"
    assert row["renderer"] is None


def test_deny_through_an_admin_key_records_presented(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    aid = _propose_single_approver(conn, registry, config)
    approvals.deny(conn, aid, "sess-1", FROZEN_NOW, channel="key")
    row = _row(conn, aid)
    assert row["basis"] == "presented"


def test_an_omitted_channel_gives_no_basis_at_all(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    """A decision with no recorded channel asserts no basis -- never a
    default `"presented"` -- for both `cas_approve` and `deny`."""
    aid = _propose_single_approver(conn, registry, config)
    approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW)
    assert _row(conn, aid)["basis"] is None

    aid2 = _propose_single_approver(conn, registry, config)
    approvals.deny(conn, aid2, "sess-1", FROZEN_NOW)
    assert _row(conn, aid2)["basis"] is None


def test_approving_an_approval_with_no_proposed_row_at_all_writes_no_packet(
    conn: Connection,
) -> None:
    """`approvals.create()` alone, never through `evaluate_and_execute`,
    leaves no `actions_audit` row at all for this approval --
    `proposed_audit_id()` genuinely returns `None`, reaching
    `_resolution_packet`'s own defensive branch (`approvals.py:456-457`)
    for real. Never by deleting a row: the table's own append-only
    triggers refuse that, correctly."""
    request = make_request("demo.confirm", now=FROZEN_NOW)
    aid = approvals.create(conn, request, ttl_seconds=3600, now=FROZEN_NOW)
    assert approvals.proposed_audit_id(conn, aid) is None, (
        "create() alone must never write a PROPOSED actions_audit row"
    )

    approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW, channel="key")
    assert _row(conn, aid) == {
        "packet_digest": None,
        "packet_format": None,
        "basis": None,
        "renderer": None,
    }
