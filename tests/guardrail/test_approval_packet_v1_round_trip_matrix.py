"""7-group matrix (internal spec, group 1, second half): a round trip per
vector through the real decide path -- propose with the vector's own
authored members (`action_type`, `params`, `proposed_by`, `cost_eur`),
decide, approve, resume -- then let the independently-checked digest
(`tests/vectors/check_approval_packet_v1.py`'s own canonicalizer, never
onedoor's `jcs`) agree across the approval row, the bound permit's own
claim, and the decision row's export line.

Only the four authored members above are the caller's to set. `tier`,
`rule` and `policy_version` are read back from whatever the real engine
and policy snapshot actually produced for this run -- never asserted
against the vectors file's own `tier`/`rule` strings, which describe that
file's fixed packets, not a claim about what today's policy evaluation
must emit for the same inputs. `approval_id`, `created_at` and
`expires_at` are likewise whatever this approval's own row got, never the
vectors file's fixed ones.

No stubs: the redaction at `params` and the tier/rule the row ends up
with both come from a real policy evaluating the real request, never
typed in. What IS reused from onedoor's own code is
`approval_packet.build_packet`/`resolve_sensitive_paths`, to assemble the
packet shape from those real, recorded values -- the same assembly step
every other Section 7 test already relies on; only the digest comparison
itself is independent.

One of the twelve vectors never reaches this at all -- V11 -- skipped with
its own reason and covered instead by
`tests/vectors/test_approval_packet_v1_against_the_real_producer.py`
(group 1's first half), which calls the real producer directly on the
vectors' own fixed inputs: V11's `expires_at` carries a *different*
fractional second (`.123`) than its `created_at` (`.5`), and
`approvals.create()` always derives `expires_at` as
`now + timedelta(seconds=ttl_seconds)` -- adding a whole number of
seconds never changes a timestamp's own fractional part. No choice of
`now` makes the real engine produce that pair; it is not a matter of
which `now` this test happens to pick.

The other eleven all round-trip, whatever `tier`/`rule`/`policy_version`
they actually land on -- V03/V12's rule `"cap_value"` and V04's rule
`"untrusted_params_hold"` describe the vectors file's OWN fixed packets,
never a claim about what today's policy evaluation must emit for the
same `action_type`/`params`; CheckId carries no `"cap_value"` member
since 0.8.0, and `"untrusted_params_hold"` exists only in the vectors
file and its own unit test -- the engine itself never writes that
`reason_code` (confirmed by grep: it appears nowhere under `onedoor/`).
The round trip below never asserts either string -- only that the row,
the permit and the export agree with each other on whatever the real run
actually produced.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from decimal import Decimal
from sqlite3 import Connection
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from onedoor.connectors import mock
from onedoor.decision_digest import canonical_row_record
from onedoor.guardrail import approvals, policy_loader
from onedoor.guardrail.decision import PermittedIntent, decide_and_reserve
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute
from onedoor.guardrail.models import Bounds, Policy, Tier
from onedoor.guardrail.registry import ConnectorRegistry
from onedoor.permit import approval_packet, jwk, jws
from onedoor.store.clock import from_iso
from tests.conftest import FROZEN_NOW, make_request
from tests.vectors import check_approval_packet_v1 as checker

AUDIENCE = "https://payments.example.com/audience"
ISSUER = "https://onedoor.example/issuer"

# Vectors whose rule the live engine can still emit, keyed by vector id ->
# the authored members a real request actually carries (never approval_id,
# created_at, expires_at or policy_version, which are not the caller's to
# set).
_SENSITIVE_PARAMS: dict[str, list[str]] = {
    "kyc.verify": ["national_id", "account_balance"],
    "invoicing.issue": ["customer.tax_id"],
}


@dataclass(frozen=True)
class _Vector:
    id: str
    action_type: str
    proposed_by: str | None
    cost_eur: Decimal
    params: dict[str, Any]


_ROUND_TRIPPABLE = [
    _Vector(
        "V01",
        "payments.transfer",
        "agent-finance-1",
        Decimal("250.00"),
        {"recipient": "acct-123", "note": "autumn invoice settlement"},
    ),
    _Vector(
        "V02",
        "kyc.verify",
        "agent-kyc-1",
        Decimal("0.00"),
        {"full_name": "A. Example", "national_id": "ZX-99-887766"},
    ),
    _Vector(
        "V03",
        "payments.transfer",
        "agent-finance-1",
        Decimal("1234.50"),
        {"amount_eur": Decimal("1234.50"), "retry_count": 2},
    ),
    _Vector(
        "V04",
        "messages.send",
        "agent-comms-1",
        Decimal("0.00"),
        {"recipient": "collègue@example.com", "note": "Réunion — 会议 📄"},
    ),
    _Vector(
        "V05",
        "payments.transfer",
        "agent-finance-2",
        Decimal("75.00"),
        {"recipient": "acct-456", "note": "approved via the caller's own UI"},
    ),
    _Vector(
        "V06",
        "ledger.reconcile",
        "agent-ledger-1",
        Decimal("0.00"),
        {"ledger_balance_minor_units": 2**53 + 1, "retry_count": 1},
    ),
    _Vector(
        "V07",
        "invoicing.issue",
        "agent-finance-3",
        Decimal("500.00"),
        {
            "customer": {"display_name": "Example SARL", "tax_id": "FR-TAX-00219988"},
            "note": "quarterly invoice",
        },
    ),
    _Vector(
        "V08",
        "kyc.verify",
        "agent-kyc-2",
        Decimal("0.00"),
        {"full_name": "B. Example", "account_balance": Decimal("925.10")},
    ),
    _Vector(
        "V09",
        "system.maintenance",
        None,
        Decimal("0.00"),
        {"job": "nightly-reconciliation"},
    ),
    _Vector(
        "V10",
        "payments.transfer",
        "agent-finance-1",
        Decimal("250.00"),
        {"recipient": "acct-123", "note": "autumn invoice settlement"},
    ),
    _Vector(
        "V12",
        "payments.transfer",
        "agent-finance-5",
        Decimal("1234.50"),
        {"amount_eur": "1234.50", "retry_count": 2},
    ),
]

_SKIPPED_IDS = {"V11"}


def _keypair() -> tuple[Ed25519PrivateKey, bytes]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(encoding=Encoding.Raw, format=PublicFormat.Raw)
    return private, public


def _policy(action_type: str) -> Policy:
    return Policy(
        action_type=action_type,
        tier=Tier.CONFIRM,
        dry_run=False,
        bounds=Bounds(strict_params=False),
        present_bound=AUDIENCE,
        bound_permit_action_type=action_type,
        sensitive_params=_SENSITIVE_PARAMS.get(action_type, []),
    )


def _round_trip(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig, vector: _Vector
) -> None:
    policy_loader.upsert(conn, _policy(vector.action_type))
    registry.register(vector.action_type, mock.act_ok)

    issuer_priv, issuer_pub = _keypair()
    _, presenter_pub = _keypair()
    jkt = jwk.thumbprint(presenter_pub)
    cfg = dataclasses.replace(
        config,
        permit_issuer=ISSUER,
        permit_issuer_key_id="k1",
        permit_issuer_private_key=issuer_priv,
    )

    request = make_request(
        vector.action_type, vector.params, cost_eur=vector.cost_eur, now=FROZEN_NOW
    ).model_copy(update={"presented_audience": AUDIENCE, "presenter_key_thumbprint": jkt})
    proposed = evaluate_and_execute(
        request,
        conn=conn,
        registry=registry,
        config=cfg,
        now=FROZEN_NOW,
        principal=vector.proposed_by,
    )
    assert proposed.approval_id is not None, f"{vector.id}: did not propose an approval at all"
    aid = proposed.approval_id

    approved_request = approvals.cas_approve(conn, aid, "sess-1", FROZEN_NOW, channel="key")
    proposal_audit_id = approvals.proposed_audit_id(conn, aid)
    proposer_principal = approvals.proposed_decide_principal(conn, aid)
    resumed_request = approved_request.model_copy(
        update={"request_id": uuid4(), "created_at": FROZEN_NOW}
    )
    result = decide_and_reserve(
        resumed_request,
        conn=conn,
        config=cfg,
        now=FROZEN_NOW,
        approved_override=True,
        resumes_audit_id=proposal_audit_id,
        consumes_approval=aid,
        principal=proposer_principal,
    )
    assert isinstance(result, PermittedIntent), (
        f"{vector.id}: the resumption did not reach exec_intent -- {result!r}"
    )

    approval_row = conn.execute(
        "SELECT packet_digest, proposed_by, created_at, expires_at FROM approvals WHERE id=?",
        (aid,),
    ).fetchone()
    proposed_row = conn.execute(
        "SELECT effective_tier, reason_code, policy_version FROM actions_audit WHERE id=?",
        (proposal_audit_id,),
    ).fetchone()

    resolved_params = approval_packet.resolve_sensitive_paths(
        vector.params, _SENSITIVE_PARAMS.get(vector.action_type, [])
    )
    packet = approval_packet.build_packet(
        approval_id=aid,
        action_type=vector.action_type,
        tier=Tier(int(proposed_row["effective_tier"])).name.lower(),
        rule=str(proposed_row["reason_code"]),
        params=resolved_params,
        proposed_by=approval_row["proposed_by"],
        cost_eur=vector.cost_eur,
        created_at=from_iso(approval_row["created_at"]),
        expires_at=from_iso(approval_row["expires_at"]),
        policy_version=proposed_row["policy_version"],
    )
    expected_digest = checker.digest(checker.PACKET_DOMAIN_TAG, packet)
    packet_text = checker.canonical_bytes(packet).decode("utf-8")
    assert checker.classify_packet(packet_text, recorded_digest=expected_digest) is None, (
        f"{vector.id}: the real producer's own packet trips one of the checker's refusal codes"
    )

    assert approval_row["packet_digest"] == expected_digest, (
        f"{vector.id}: approvals row's packet_digest does not match the independently "
        "rebuilt packet"
    )

    assert result.bound_permit is not None, f"{vector.id}: no bound permit was issued"
    _, claims = jws.verify(result.bound_permit, issuer_pub)
    assert claims["packet_digest"] == expected_digest, (
        f"{vector.id}: the bound permit's own packet_digest claim does not match"
    )

    decision_row = conn.execute(
        "SELECT * FROM actions_audit WHERE id=?", (result.intent_audit_id,)
    ).fetchone()
    exported = canonical_row_record(dict(decision_row))
    assert exported["packet_digest"] == expected_digest, (
        f"{vector.id}: the exported decision row's packet_digest does not match"
    )


def test_every_vector_is_either_round_tripped_or_explicitly_skipped() -> None:
    covered = {v.id for v in _ROUND_TRIPPABLE} | _SKIPPED_IDS
    assert covered == {f"V{n:02d}" for n in range(1, 13)}
    assert {v.id for v in _ROUND_TRIPPABLE}.isdisjoint(_SKIPPED_IDS)


@pytest.mark.parametrize("vector", _ROUND_TRIPPABLE, ids=lambda v: v.id)
def test_a_vector_round_trips_through_the_real_path(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig, vector: _Vector
) -> None:
    _round_trip(conn, registry, config, vector)


@pytest.mark.skip(
    reason="expires_at carries a different fractional second than created_at; "
    "approvals.create() derives expires_at as now + timedelta(seconds=ttl_seconds), "
    "a whole number of seconds, so no choice of now reproduces that pair -- covered "
    "instead by test_approval_packet_v1_against_the_real_producer.py"
)
def test_v11_cannot_round_trip_through_the_real_path() -> None:
    pass
