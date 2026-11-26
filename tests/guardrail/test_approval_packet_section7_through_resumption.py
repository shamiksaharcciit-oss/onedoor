"""Section 7 (approval-packet-v1.md) wired through the real decide path --
not just `cas_approve`/`deny`'s own write to the `approvals` row (commit 5),
but what a resumption carries forward onto the decision row it writes next
(`decision.py`'s `resumed_packet_digest`/`resumed_packet_format`/
`resumed_basis`/`resumed_renderer`, read from the same approval row
`resumed_approvers` already reads from) and the permit claim it issues
(`bound_permit.issue`'s own `packet_digest` parameter, added in commit 4,
never threaded in until now).

A missing channel gives no basis anywhere: omitted, never null, never
"presented" -- the same rule `approvals.py:428-481` already enforces on the
approvals row itself, now followed through to the decision row, the permit
claim, and the export line that row produces. `basis` itself is never a
permit claim at all (approval-packet-v1.md Section 7: only `packet_digest`
is), so the permit-claim assertion below is that it is simply absent,
independent of channel.
"""

from __future__ import annotations

import dataclasses
from sqlite3 import Connection
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from onedoor.connectors import mock
from onedoor.decision_digest import canonical_row_record
from onedoor.guardrail import approvals, policy_loader
from onedoor.guardrail.decision import PermittedIntent, decide_and_reserve
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute
from onedoor.guardrail.models import ActionResult, Bounds, Caps, CheckId, Decision, Policy, Tier
from onedoor.guardrail.registry import ConnectorRegistry
from onedoor.permit import approval_packet, jwk, jws
from onedoor.store.clock import from_iso
from tests.conftest import FROZEN_NOW, make_request

ACTION = "demo.confirm_with_permit"
AUDIENCE = "https://payments.example.com/audience"
ISSUER = "https://onedoor.example/issuer"


def _keypair() -> tuple[Ed25519PrivateKey, bytes]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(encoding=Encoding.Raw, format=PublicFormat.Raw)
    return private, public


def _policy(conn: Connection) -> None:
    policy_loader.upsert(
        conn,
        Policy(
            action_type=ACTION,
            tier=Tier.CONFIRM,
            dry_run=False,
            bounds=Bounds(strict_params=False),
            present_bound=AUDIENCE,
            bound_permit_action_type=ACTION,
        ),
    )


def _propose(conn: Connection, registry: ConnectorRegistry, config: EngineConfig, jkt: str) -> int:
    request = make_request(ACTION, now=FROZEN_NOW).model_copy(
        update={"presented_audience": AUDIENCE, "presenter_key_thumbprint": jkt}
    )
    result = evaluate_and_execute(
        request, conn=conn, registry=registry, config=config, now=FROZEN_NOW
    )
    assert result.approval_id is not None
    return result.approval_id


def _resume(
    conn: Connection, config: EngineConfig, approval_id: int, *, channel: str | None
) -> PermittedIntent:
    approved_request = approvals.cas_approve(
        conn, approval_id, "sess-1", FROZEN_NOW, channel=channel
    )
    proposal_audit_id = approvals.proposed_audit_id(conn, approval_id)
    proposer_principal = approvals.proposed_decide_principal(conn, approval_id)
    resumed = approved_request.model_copy(update={"request_id": uuid4(), "created_at": FROZEN_NOW})
    result = decide_and_reserve(
        resumed,
        conn=conn,
        config=config,
        now=FROZEN_NOW,
        approved_override=True,
        resumes_audit_id=proposal_audit_id,
        consumes_approval=approval_id,
        principal=proposer_principal,
    )
    assert isinstance(result, PermittedIntent)
    return result


def _expected_packet_digest(conn: Connection, approval_id: int) -> str:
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


def _setup(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> tuple[int, bytes, EngineConfig]:
    registry.register(ACTION, mock.act_ok)
    _policy(conn)
    issuer_priv, issuer_pub = _keypair()
    _, presenter_pub = _keypair()
    jkt = jwk.thumbprint(presenter_pub)
    cfg = dataclasses.replace(
        config,
        permit_issuer=ISSUER,
        permit_issuer_key_id="k1",
        permit_issuer_private_key=issuer_priv,
    )
    aid = _propose(conn, registry, cfg, jkt)
    return aid, issuer_pub, cfg


def test_approve_with_no_channel_gives_no_basis_on_every_surface(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    aid, issuer_pub, cfg = _setup(conn, registry, config)
    expected_digest = _expected_packet_digest(conn, aid)

    result = _resume(conn, cfg, aid, channel=None)

    # 1. the decision row this resumption wrote (kind="exec_intent")
    decision_row = conn.execute(
        "SELECT packet_digest, basis FROM actions_audit WHERE id=?", (result.intent_audit_id,)
    ).fetchone()
    assert decision_row["packet_digest"] == expected_digest
    assert decision_row["basis"] is None

    # 2. the approvals row (already covered directly by commit 5's own tests;
    #    checked again here to confirm the SAME resolution travels onto both)
    approval_row = conn.execute("SELECT basis FROM approvals WHERE id=?", (aid,)).fetchone()
    assert approval_row["basis"] is None

    # 3. the permit claim
    assert result.bound_permit is not None
    _, claims = jws.verify(result.bound_permit, issuer_pub)
    assert claims["packet_digest"] == expected_digest
    assert "basis" not in claims, "basis is never a permit claim at all, by design"

    # 4. the export line
    raw_row = conn.execute(
        "SELECT * FROM actions_audit WHERE id=?", (result.intent_audit_id,)
    ).fetchone()
    exported = canonical_row_record(dict(raw_row))
    assert exported["packet_digest"] == expected_digest
    assert "basis" not in exported, "omitted entirely, never written as null"


def test_approve_with_a_channel_carries_the_real_basis_onto_every_surface(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    """The positive case, so the wiring above is shown to be live, not just
    always `None`: a real channel's `basis` reaches the same three places."""
    aid, issuer_pub, cfg = _setup(conn, registry, config)
    expected_digest = _expected_packet_digest(conn, aid)

    result = _resume(conn, cfg, aid, channel="key")

    decision_row = conn.execute(
        "SELECT packet_digest, basis FROM actions_audit WHERE id=?", (result.intent_audit_id,)
    ).fetchone()
    assert decision_row["packet_digest"] == expected_digest
    assert decision_row["basis"] == "presented"

    approval_row = conn.execute("SELECT basis FROM approvals WHERE id=?", (aid,)).fetchone()
    assert approval_row["basis"] == "presented"

    assert result.bound_permit is not None
    _, claims = jws.verify(result.bound_permit, issuer_pub)
    assert claims["packet_digest"] == expected_digest
    assert "basis" not in claims

    raw_row = conn.execute(
        "SELECT * FROM actions_audit WHERE id=?", (result.intent_audit_id,)
    ).fetchone()
    exported = canonical_row_record(dict(raw_row))
    assert exported["packet_digest"] == expected_digest
    assert exported["basis"] == "presented"


def test_an_engine_denial_after_approval_still_carries_section7_onto_that_row(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    """A resumption the engine denies on a LATER check (here, the daily
    rate cap) never reaches `exec_intent` at all -- it writes one of the
    many other `kind="decision"` rows `_decide_and_reserve` can produce.
    `_audit_append`, the one place every such call in that function goes
    through, must still carry the four Section 7 values onto it, the
    exact same way `exec_intent`'s own call already does."""
    action = "demo.confirm_once_s7"
    policy_loader.upsert(
        conn,
        Policy(
            action_type=action,
            tier=Tier.CONFIRM,
            dry_run=False,
            caps=Caps(daily_rate=1),
            bounds=Bounds(strict_params=False),
        ),
    )
    registry.register(action, mock.act_ok)

    def _propose() -> int:
        result = evaluate_and_execute(
            make_request(action, now=FROZEN_NOW),
            conn=conn,
            registry=registry,
            config=config,
            now=FROZEN_NOW,
        )
        assert result.approval_id is not None
        return result.approval_id

    def _resume_raw(approval_id: int, *, channel: str | None) -> ActionResult:
        approved = approvals.cas_approve(conn, approval_id, "sess-1", FROZEN_NOW, channel=channel)
        proposal_audit_id = approvals.proposed_audit_id(conn, approval_id)
        proposer_principal = approvals.proposed_decide_principal(conn, approval_id)
        resumed = approved.model_copy(update={"request_id": uuid4(), "created_at": FROZEN_NOW})
        return evaluate_and_execute(
            resumed,
            conn=conn,
            registry=registry,
            config=config,
            now=FROZEN_NOW,
            approved_override=True,
            resumes_audit_id=proposal_audit_id,
            consumes_approval=approval_id,
            principal=proposer_principal,
        )

    first_id = _propose()
    second_id = _propose()
    expected_digest = _expected_packet_digest(conn, second_id)

    # Spends the one-per-day cap, so the second resumption below is denied
    # by it, never reaching exec_intent.
    first = _resume_raw(first_id, channel="key")
    assert first.decision.decision == Decision.EXECUTED

    second = _resume_raw(second_id, channel=None)
    assert second.decision.decision == Decision.DENIED
    assert second.decision.reason_code == CheckId.RATE_EXHAUSTED

    row = conn.execute(
        "SELECT packet_digest, basis FROM actions_audit WHERE id=?", (second.audit_id,)
    ).fetchone()
    assert row["packet_digest"] == expected_digest, (
        "the denying decision row must still carry the real packet digest"
    )
    assert row["basis"] is None, "no channel was given, so no basis -- even on a denial"
