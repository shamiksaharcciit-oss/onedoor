"""approval-packet-v1.md Section 7 / the round trip (30yj, 30yk): a plain
deny (`approvals.deny()`, never through `decide_and_reserve`) now writes a
`kind="decision"` DENIED row too, not only the §7 values onto the `approvals`
row -- "a denial is a decision row, written and exported like an approval,
with the same §7 values, and with no permit claim" (30yj §2). Its own
`reason_code` is the new `CheckId.APPROVER_DECLINED`, never one of the
engine's own checks' codes, and it names the earliest PROPOSED row via
`resumes_audit_id`, the same link an approved resumption's `exec_intent`
row already carries (30yk §3).

Four tests, 30yk §4:
1. One transaction -- a failure between the two writes leaves neither.
2. Both callers (admin deny, link deny) each write exactly one such row.
3. The vocabularies stay apart -- a human denial never carries an engine
   CheckId, and an engine denial never carries `APPROVER_DECLINED`.
4. The row's digest equals the approvals row's `packet_digest`, independently
   rebuilt from the export the way 30yj §1 requires -- never by calling
   `onedoor.permit.approval_packet`, the producer this check exists to
   distrust.
"""

from __future__ import annotations

import base64
import hashlib
import json
from decimal import Decimal
from sqlite3 import Connection

import pytest

from onedoor._vendor.canonical import canon_datetime, canon_decimal
from onedoor.export import export_rows
from onedoor.guardrail import audit, killswitch, policy_loader
from onedoor.guardrail.decision import decide_and_reserve
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute
from onedoor.guardrail.models import ActionResult, Bounds, CheckId, Decision, Policy, Tier
from onedoor.guardrail.registry import ConnectorRegistry
from onedoor.permit import jcs
from onedoor.store.clock import from_iso
from tests.conftest import FROZEN_NOW, make_request

ACTION = "demo.deny_s7"

_PACKET_DOMAIN_TAG = b"aadp:approval-packet:v1"
"""Duplicated from `onedoor.permit.approval_packet.PACKET_DOMAIN_TAG` on
purpose -- this file's own digest must never call that module."""


def _policy(conn: Connection) -> None:
    policy_loader.upsert(
        conn,
        Policy(
            action_type=ACTION, tier=Tier.CONFIRM, dry_run=False, bounds=Bounds(strict_params=False)
        ),
    )


def _propose(conn: Connection, registry: ConnectorRegistry, config: EngineConfig) -> int:
    result = evaluate_and_execute(
        make_request(ACTION, now=FROZEN_NOW),
        conn=conn,
        registry=registry,
        config=config,
        now=FROZEN_NOW,
    )
    assert result.approval_id is not None
    return result.approval_id


@pytest.fixture(autouse=True)
def _setup(conn: Connection, registry: ConnectorRegistry) -> None:
    _policy(conn)
    from onedoor.connectors import mock

    registry.register(ACTION, mock.act_ok)


def _decision_rows(conn: Connection, approval_id: int) -> list[dict[str, object]]:
    rows = conn.execute(
        "SELECT * FROM actions_audit WHERE approval_id=? AND kind='decision' ORDER BY id ASC",
        (approval_id,),
    ).fetchall()
    return [dict(row) for row in rows]


# --- 1. One transaction -------------------------------------------------------


def test_a_failure_between_the_two_writes_leaves_neither(
    conn: Connection,
    registry: ConnectorRegistry,
    config: EngineConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from onedoor.guardrail import approvals

    aid = _propose(conn, registry, config)
    before = _decision_rows(conn, aid)
    assert len(before) == 1  # the PROPOSED row alone

    def _boom(*args: object, **kwargs: object) -> int:
        raise RuntimeError("injected failure between the two writes")

    monkeypatch.setattr(audit, "append", _boom)

    with pytest.raises(RuntimeError, match="injected failure"):
        approvals.deny(conn, aid, "sess-1", FROZEN_NOW)

    approval_row = conn.execute("SELECT state FROM approvals WHERE id=?", (aid,)).fetchone()
    assert approval_row["state"] == "pending", "the UPDATE must have rolled back too"

    after = _decision_rows(conn, aid)
    assert after == before, "no new row -- the failed audit.append must not leave a partial write"


# --- 2. Both callers -----------------------------------------------------------


@pytest.mark.parametrize("channel", [None, "link"])
def test_admin_and_link_deny_each_write_exactly_one_such_row(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig, channel: str | None
) -> None:
    from onedoor.guardrail import approvals

    aid = _propose(conn, registry, config)
    before = _decision_rows(conn, aid)
    proposed_id = before[0]["id"]

    approvals.deny(conn, aid, "sess-1", FROZEN_NOW, channel=channel)

    after = _decision_rows(conn, aid)
    assert len(after) == 2
    new_row = after[1]
    assert new_row["decision"] == Decision.DENIED.value
    assert new_row["reason_code"] == CheckId.APPROVER_DECLINED.value
    assert new_row["resumes_audit_id"] == proposed_id

    approval_row = conn.execute(
        "SELECT decided_channel, packet_digest FROM approvals WHERE id=?", (aid,)
    ).fetchone()
    assert approval_row["decided_channel"] == channel
    assert new_row["packet_digest"] == approval_row["packet_digest"]


# --- 3. The vocabularies stay apart --------------------------------------------


def test_human_and_engine_denials_never_share_a_reason_code(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    from onedoor.guardrail import approvals

    aid = _propose(conn, registry, config)
    approvals.deny(conn, aid, "sess-1", FROZEN_NOW, channel="key")
    human_row = _decision_rows(conn, aid)[1]
    assert human_row["reason_code"] == CheckId.APPROVER_DECLINED.value

    killswitch.set_engaged(conn, True)
    result = decide_and_reserve(
        make_request(ACTION, now=FROZEN_NOW), conn=conn, config=config, now=FROZEN_NOW
    )
    assert isinstance(result, ActionResult)
    assert result.decision.decision == Decision.DENIED
    assert result.decision.reason_code != CheckId.APPROVER_DECLINED
    assert result.audit_id is not None
    engine_row = conn.execute(
        "SELECT reason_code FROM actions_audit WHERE id=?", (result.audit_id,)
    ).fetchone()
    assert engine_row["reason_code"] != CheckId.APPROVER_DECLINED.value
    assert human_row["reason_code"] != engine_row["reason_code"]


# --- 4. The row's digest, independently rebuilt from the export ---------------


def _independent_packet_digest(conn: Connection, approval_id: int, decision_row_id: int) -> str:
    """30yj §1's own rule: rebuilds the 11-member packet from already-recorded
    facts -- the decision row, read through the real export (`export_rows`),
    and the approvals row's own stored fields -- and takes Section 6's digest
    over it by hand (`jcs.canonical_bytes` + `hashlib.sha256`, the same
    primitives the spec names, never `onedoor.permit.approval_packet`)."""
    exported: dict[object, dict[str, object]] = {row["id"]: row for row in export_rows(conn)}
    decision = exported[decision_row_id]
    approval_row = conn.execute(
        "SELECT proposed_by, created_at, expires_at, request_json FROM approvals WHERE id=?",
        (approval_id,),
    ).fetchone()
    request = json.loads(str(approval_row["request_json"]))
    # §1's own rule: `rule` names the EARLIEST PROPOSED row's reason_code,
    # never the resolving row's own -- read it from that row, not the one
    # being checked (they may be the same row only for an approval's
    # exec_intent when no resumption separates propose from resolve).
    proposed_id = conn.execute(
        "SELECT id FROM actions_audit WHERE approval_id=? AND kind='decision' ORDER BY id ASC LIMIT 1",
        (approval_id,),
    ).fetchone()["id"]
    proposed = exported[proposed_id]
    packet: dict[str, object] = {
        "format": "onedoor-approval-packet/1",
        "approval_id": approval_id,
        "action_type": decision["action_type"],
        "tier": Tier(int(str(decision["effective_tier"]))).name.lower(),
        "rule": str(proposed["reason_code"]),
        "params": json.loads(str(decision["params_json"])),
        "proposed_by": approval_row["proposed_by"],
        "cost_eur": canon_decimal(Decimal(str(request.get("cost_eur", "0")))),
        "created_at": canon_datetime(from_iso(str(approval_row["created_at"]))),
        "expires_at": canon_datetime(from_iso(str(approval_row["expires_at"]))),
        "policy_version": decision["policy_version"],
    }
    body = _PACKET_DOMAIN_TAG + b"\x00" + jcs.canonical_bytes(packet)
    digest = hashlib.sha256(body).digest()
    return "sha-256=:" + base64.b64encode(digest).decode("ascii") + ":"


def test_the_denial_rows_digest_matches_the_approvals_row_independently(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    from onedoor.guardrail import approvals

    aid = _propose(conn, registry, config)
    approvals.deny(conn, aid, "sess-1", FROZEN_NOW, channel="key")
    new_row = _decision_rows(conn, aid)[1]

    approval_row = conn.execute("SELECT packet_digest FROM approvals WHERE id=?", (aid,)).fetchone()
    assert new_row["packet_digest"] == approval_row["packet_digest"]

    rebuilt = _independent_packet_digest(conn, aid, int(str(new_row["id"])))
    assert rebuilt == new_row["packet_digest"]
