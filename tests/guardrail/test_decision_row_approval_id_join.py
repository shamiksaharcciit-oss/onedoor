"""`approval_id` is the join key `canonical_row_record` already carries on
every row, literal `null` where unset (migration `0001`, not one of
`decision_digest.OMIT_WHEN_NONE`'s newer columns -- the column has existed on
every row ever written, so including it as `null` never moves an old row's
digest). `deny()`'s own decision row has always set it; the resumption path's
`exec_intent` row, written by the SAME step-10 `_audit_append` call that
already defaults `packet_digest`/`packet_format`/`basis`/`renderer` from
`resumed_*`, never did -- so an approved outcome and a denied outcome of the
SAME route exported two different shapes for the one column meant to join
a decision row back to the approval it resolved.
"""

from __future__ import annotations

from sqlite3 import Connection

import pytest

from onedoor.connectors import mock
from onedoor.decision_digest import canonical_row_record
from onedoor.guardrail import approvals, policy_loader
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute, resume_approval
from onedoor.guardrail.models import Bounds, Policy, Tier
from onedoor.guardrail.registry import ConnectorRegistry
from tests.conftest import FROZEN_NOW, make_request

RESUMED_ACTION = "demo.approval_id_join"
AUTO_ACTION = "demo.approval_id_join_auto"


def _policies(conn: Connection) -> None:
    policy_loader.upsert(
        conn,
        Policy(
            action_type=RESUMED_ACTION,
            tier=Tier.CONFIRM,
            dry_run=False,
            bounds=Bounds(strict_params=False),
        ),
    )
    policy_loader.upsert(
        conn,
        Policy(
            action_type=AUTO_ACTION,
            tier=Tier.AUTO,
            dry_run=False,
            compensating_command="demo.restore",
            bounds=Bounds(strict_params=False),
        ),
    )


@pytest.fixture(autouse=True)
def _setup(conn: Connection, registry: ConnectorRegistry) -> None:
    _policies(conn)
    registry.register(RESUMED_ACTION, mock.act_ok)
    registry.register(AUTO_ACTION, mock.act_ok)


def _propose(conn: Connection, registry: ConnectorRegistry, config: EngineConfig) -> int:
    result = evaluate_and_execute(
        make_request(RESUMED_ACTION, now=FROZEN_NOW),
        conn=conn,
        registry=registry,
        config=config,
        now=FROZEN_NOW,
    )
    assert result.approval_id is not None
    return result.approval_id


def _latest_row_for(conn: Connection, approval_id: int) -> dict[str, object]:
    row = conn.execute(
        "SELECT * FROM actions_audit WHERE approval_id=? ORDER BY id DESC LIMIT 1",
        (approval_id,),
    ).fetchone()
    return canonical_row_record(row)


def test_an_approved_and_a_denied_resumption_both_join_back_to_their_approval(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    approved_id = _propose(conn, registry, config)
    denied_id = _propose(conn, registry, config)

    outcome = resume_approval(
        approved_id, "sess-1", conn=conn, registry=registry, config=config, now=FROZEN_NOW
    )
    assert outcome.decision.decision.value == "executed"

    approvals.deny(conn, denied_id, "sess-1", FROZEN_NOW, channel="key")

    approved_exported = _latest_row_for(conn, approved_id)
    denied_exported = _latest_row_for(conn, denied_id)

    assert approved_exported["kind"] == "exec_intent"
    assert approved_exported["approval_id"] == approved_id, (
        "the resumed exec_intent row must join back to the approval it "
        "resumed, the same way the denied decision row already does"
    )
    assert denied_exported["kind"] == "decision"
    assert denied_exported["approval_id"] == denied_id


def test_a_decision_with_no_resumption_still_exports_approval_id_null(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    """The new default must never invent an `approval_id` for a decision that
    never touched an approval at all -- a plain Tier-1 auto, same as before."""
    result = evaluate_and_execute(
        make_request(AUTO_ACTION, now=FROZEN_NOW),
        conn=conn,
        registry=registry,
        config=config,
        now=FROZEN_NOW,
    )
    assert result.decision.decision.value == "executed"
    row = conn.execute("SELECT * FROM actions_audit WHERE id=?", (result.audit_id,)).fetchone()
    exported = canonical_row_record(row)
    assert exported["approval_id"] is None
