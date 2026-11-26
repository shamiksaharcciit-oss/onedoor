"""approval-packet-v1.md Section 7 on the `approvals` row itself (migration
`0057`): "All four live beside `request_digest`/`approval_ref_status`
wherever those already travel: the `approvals` row, each decision row the
approval reaches, ..." -- `request_digest` does live on `approvals`
(migration `0030`); `approval_ref_status` does not (it is `actions_audit`
only, migration `0013`), so this is the same precedent as `request_digest`
specifically. Plumbing only: `cas_approve`/`deny` write whatever the
caller passes; no caller builds a real packet yet (that is commit 5).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from sqlite3 import Connection

from onedoor.guardrail import approvals, policy_loader
from onedoor.guardrail.errors import NeedsMoreApprovers
from onedoor.guardrail.executor import EngineConfig
from onedoor.guardrail.models import ApprovalPolicy, Bounds, Policy, Tier
from onedoor.store.db import tx
from tests.conftest import FROZEN_NOW, make_request

_PACKET_DIGEST = "sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg=:"
_PACKET_FORMAT = "onedoor-approval-packet/1"


def _row(conn: Connection, approval_id: int) -> dict[str, object]:
    row = conn.execute(
        "SELECT packet_digest, packet_format, basis, renderer FROM approvals WHERE id=?",
        (approval_id,),
    ).fetchone()
    assert row is not None
    return dict(row)


def _propose_single_approver(conn: Connection, config: EngineConfig) -> int:
    with tx(conn):
        return approvals.create(
            conn,
            make_request("demo.confirm", now=FROZEN_NOW),
            config.approval_ttl_seconds,
            FROZEN_NOW,
            proposed_by="agent-7",
        )


def test_cas_approve_writes_all_four_when_it_resolves_the_approval(
    conn: Connection, config: EngineConfig
) -> None:
    aid = _propose_single_approver(conn, config)
    approvals.cas_approve(
        conn,
        aid,
        "sess-1",
        FROZEN_NOW,
        packet_digest=_PACKET_DIGEST,
        packet_format=_PACKET_FORMAT,
        basis="presented",
        renderer="onedoor-studio-approval-view/1",
    )
    row = _row(conn, aid)
    assert row["packet_digest"] == _PACKET_DIGEST
    assert row["packet_format"] == _PACKET_FORMAT
    assert row["basis"] == "presented"
    assert row["renderer"] == "onedoor-studio-approval-view/1"


def test_cas_approve_omitting_the_values_leaves_all_four_null(
    conn: Connection, config: EngineConfig
) -> None:
    aid = _propose_single_approver(conn, config)
    approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW)
    row = _row(conn, aid)
    assert row == {
        "packet_digest": None,
        "packet_format": None,
        "basis": None,
        "renderer": None,
    }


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


def _propose_two_person(conn: Connection, config: EngineConfig) -> int:
    with tx(conn):
        return approvals.create(
            conn,
            make_request("demo.two_person", {}, cost_eur=Decimal("500"), now=FROZEN_NOW),
            config.approval_ttl_seconds,
            FROZEN_NOW,
            proposed_by="agent-7",
        )


def test_a_vote_that_does_not_yet_resolve_the_approval_writes_none_of_the_four(
    conn: Connection, config: EngineConfig
) -> None:
    _two_person(conn)
    aid = _propose_two_person(conn, config)
    try:
        approvals.cas_approve(
            conn,
            aid,
            "sess-1",
            FROZEN_NOW,
            packet_digest=_PACKET_DIGEST,
            packet_format=_PACKET_FORMAT,
            basis="presented",
        )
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

    # The second, resolving vote: now the values are written.
    approvals.cas_approve(
        conn,
        aid,
        "sess-2",
        FROZEN_NOW + timedelta(seconds=1),
        packet_digest=_PACKET_DIGEST,
        packet_format=_PACKET_FORMAT,
        basis="presented",
    )
    row = _row(conn, aid)
    assert row["packet_digest"] == _PACKET_DIGEST
    assert row["basis"] == "presented"


def test_deny_writes_all_four_unconditionally(conn: Connection, config: EngineConfig) -> None:
    aid = _propose_single_approver(conn, config)
    approvals.deny(
        conn,
        aid,
        "sess-1",
        FROZEN_NOW,
        channel="library",
        packet_digest=_PACKET_DIGEST,
        packet_format=_PACKET_FORMAT,
        basis="stated_by_caller",
    )
    row = _row(conn, aid)
    assert row["packet_digest"] == _PACKET_DIGEST
    assert row["packet_format"] == _PACKET_FORMAT
    assert row["basis"] == "stated_by_caller"
    assert row["renderer"] is None


def test_deny_omitting_the_values_leaves_all_four_null(
    conn: Connection, config: EngineConfig
) -> None:
    aid = _propose_single_approver(conn, config)
    approvals.deny(conn, aid, "sess-1", FROZEN_NOW)
    row = _row(conn, aid)
    assert row == {
        "packet_digest": None,
        "packet_format": None,
        "basis": None,
        "renderer": None,
    }
