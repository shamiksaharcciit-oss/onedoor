"""`Policy.sensitive_params` (models.py:567, onedoor 0.13) through the real
store, not a `Policy(...)` object handed straight to `build_packet` --
every existing sensitive-param test does only that, and none of them
caught that the field was never written by `policy_loader.upsert` nor read
back by the snapshot (`policy.py`'s `_row_to_policy`): a policy loaded the
real way, through `PolicyStore.get()`, always got `sensitive_params=[]`
regardless of what was upserted, so the redaction it is supposed to
trigger (approval-packet-v1.md Section 2/3) never fired in production.
Never released -- the field and this fix land inside the same unreleased
cycle.

Audit (migration `0058`'s own commit message has the full table): every
other `Policy` field -- `action_type`, `tier`, `bounds`, `caps`,
`effects`, `param_effects`, `dry_run`, `dry_run_until`,
`compensating_command`, `cost_param`, `undo_window_seconds`,
`requires_step_up`, `requires_external_authorization`, `present_bound`,
`bound_permit_action_type`, `untrusted_params`, `sequence`, `approval`,
`approval_notify` -- already has its own column, its own place in
`upsert`'s `INSERT`/`ON CONFLICT` list, and its own read in
`_row_to_policy`. `is_default_deny` is the one field with no column at
all, and that is by design, documented at its own definition
(`policy.py:146-154`): it is never a real policy's own column, only a
marker the snapshot sets `False` on every stored policy and `PolicyStore`
synthesizes `True` on the no-such-row fallback. No other field is dropped
the way `sensitive_params` was -- no second test is added here, since
there is nothing else to add it for.

The YAML file loader (`policy_loader.load_file`) has no separate path of
its own: `Policy.model_validate(entry)` already parses `sensitive_params`
from YAML correctly (it is an ordinary pydantic field), and `load_file`
calls the same `upsert()` this file fixes -- one defect, one fix, not two.

`upsert()` itself now refuses outright, by name, on a connection that has
not run migration 0058 -- never a silent fallback that writes a policy
with no `sensitive_params` column to carry it. A connection this old is
not something `upsert()` degrades gracefully for; a caller seeding
policies on one is expected to migrate first, the same as any other
caller of this function always has been.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from onedoor.connectors import mock
from onedoor.decision_digest import canonical_row_json, canonical_row_record
from onedoor.export import export_rows
from onedoor.guardrail import approvals, policy_loader
from onedoor.guardrail.decision import PermittedIntent, decide_and_reserve
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute
from onedoor.guardrail.models import Bounds, Policy, Tier
from onedoor.guardrail.policy import PolicyStore
from onedoor.guardrail.registry import ConnectorRegistry
from onedoor.permit import approval_packet, jwk, jws
from onedoor.store.clock import from_iso
from onedoor.store.db import _MIGRATIONS_DIR
from onedoor.store.db import connect as db_connect
from tests.conftest import FROZEN_NOW, make_request

AUDIENCE = "https://payments.example.com/audience"
ISSUER = "https://onedoor.example/issuer"
ACTION = "demo.sensitive_kyc"
PLAINTEXT = "ZX-99-887766"
MARKER = "zzq-marker-91f"
"""A sensitive-value sentinel for the redaction test below -- short, no
hex run (never looks like a digest or a commit id), no 20-char run of
`[A-Za-z0-9_-]` (never looks like a link token the notify path's own
`_redact_token_shaped_text` would mask on its way into a log line, which
would make the marker's absence there trivially true for the wrong
reason)."""


def _keypair() -> tuple[Ed25519PrivateKey, bytes]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(encoding=Encoding.Raw, format=PublicFormat.Raw)
    return private, public


def test_upsert_then_get_returns_sensitive_params_unchanged(conn: Connection) -> None:
    policy_loader.upsert(
        conn,
        Policy(
            action_type=ACTION,
            tier=Tier.CONFIRM,
            dry_run=False,
            bounds=Bounds(strict_params=False),
            sensitive_params=["national_id", "customer.tax_id"],
        ),
    )
    got = PolicyStore().get(conn, ACTION)
    assert got.sensitive_params == ["national_id", "customer.tax_id"]

    # A second upsert with none at all must clear it back to [] -- not
    # leave the first upsert's list stuck, the same round trip every other
    # list field on this table already gets.
    policy_loader.upsert(
        conn,
        Policy(action_type=ACTION, tier=Tier.CONFIRM, dry_run=False, bounds=Bounds()),
    )
    assert PolicyStore().get(conn, ACTION).sensitive_params == []


def test_upsert_refuses_by_name_on_a_connection_missing_the_migration(tmp_path: Path) -> None:
    """Never a silent fallback that drops sensitive_params: a connection
    that has not run migration 0058 gets a refusal naming that migration
    and how to run it, not a policy written one column short of what its
    own INSERT names."""
    path = str(tmp_path / "pre_0058.db")
    conn = db_connect(path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    for migration_path in sorted(_MIGRATIONS_DIR.glob("*.sql")):
        if migration_path.name[:4] == "0058":
            continue
        conn.executescript(migration_path.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
            (migration_path.name,),
        )
    with pytest.raises(RuntimeError, match="0058_policy_sensitive_params"):
        policy_loader.upsert(conn, Policy(action_type=ACTION, tier=Tier.CONFIRM, dry_run=False))


def _reconstruct_packet(
    conn: Connection,
    approval_id: int,
    request: object,
    *,
    proposed_by: str | None,
    created_at: object,
    expires_at: object,
) -> dict[str, object]:
    """The exact real functions `approvals._resolution_packet` itself
    calls, over the exact real inputs it uses (`approvals.py:426-448`) --
    necessary because that function keeps only the digest, the format and
    the basis (approval-packet-v1.md Section 7): the packet dict itself is
    never persisted anywhere, in any column or any file. There is no
    packet file to open and check instead; that absence is itself the
    fact the caller of this helper is checking."""
    proposed_id = approvals.proposed_audit_id(conn, approval_id)
    proposed_row = conn.execute(
        "SELECT effective_tier, reason_code, policy_version FROM actions_audit WHERE id=?",
        (proposed_id,),
    ).fetchone()
    policy = PolicyStore().get(conn, request.action_type)  # type: ignore[attr-defined]
    resolved_params = approval_packet.resolve_sensitive_paths(
        request.params,
        policy.sensitive_params,  # type: ignore[attr-defined]
    )
    return approval_packet.build_packet(
        approval_id=approval_id,
        action_type=request.action_type,  # type: ignore[attr-defined]
        tier=Tier(int(proposed_row["effective_tier"])).name.lower(),
        rule=str(proposed_row["reason_code"]),
        params=resolved_params,
        proposed_by=proposed_by,
        cost_eur=request.cost_eur,  # type: ignore[attr-defined]
        created_at=created_at,
        expires_at=expires_at,
        policy_version=proposed_row["policy_version"],
    )


def _decide_with_marker(
    conn: Connection,
    registry: ConnectorRegistry,
    cfg: EngineConfig,
    action_type: str,
    presenter_pub: bytes,
    *,
    sensitive: bool,
) -> tuple[int, object, PermittedIntent]:
    policy_loader.upsert(
        conn,
        Policy(
            action_type=action_type,
            tier=Tier.CONFIRM,
            dry_run=False,
            bounds=Bounds(strict_params=False),
            present_bound=AUDIENCE,
            bound_permit_action_type=action_type,
            sensitive_params=["national_id"] if sensitive else [],
        ),
    )
    registry.register(action_type, mock.act_ok)
    jkt = jwk.thumbprint(presenter_pub)
    request = make_request(
        action_type, {"full_name": "A. Example", "national_id": MARKER}, now=FROZEN_NOW
    ).model_copy(update={"presented_audience": AUDIENCE, "presenter_key_thumbprint": jkt})
    proposed = evaluate_and_execute(
        request, conn=conn, registry=registry, config=cfg, now=FROZEN_NOW, principal="agent-1"
    )
    assert proposed.approval_id is not None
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
    assert isinstance(result, PermittedIntent)
    return aid, resumed_request, result


def test_the_marker_value_is_redacted_in_the_packet_and_present_everywhere_else_by_design(
    conn: Connection,
    registry: ConnectorRegistry,
    config: EngineConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Drops the digest-comparison proof the previous version of this test
    used (two packets compared across two different `action_type`s always
    digest differently, `sensitive_params` or not -- shown directly by
    building both with none configured) for the value itself: a marker,
    followed through every real place a sensitive param travels, through
    the real store and the real producer.

    Scope: redaction (approval-packet-v1.md Sections 1-3) covers
    the packet's own copy of `params` ONLY. The decision row, the actions
    audit row and the export keep the frozen params exactly as received
    (`audit.py::frozen_params`; `docs/EXPORT.md`) -- by design, an accurate
    record of what was actually decided, not a second redaction bug. The
    permit's `authorization_details` carries the real, decided
    `action_object`, because the connector needs it to execute
    (`bound_permit.py::issue`); its `action_digest` and `packet_digest`
    claims are each a SHA-256 over canonical bytes, hash-shaped like
    `redact_param`'s own digest member -- never a preimage, so the marker
    can no more appear there than in any other hash. No packet file is
    ever written: `_resolution_packet` keeps only the digest, the format
    and the basis -- there is no file to search, named here rather than
    silently skipped.
    """
    caplog.set_level(0)  # every logger, at any level -- not only guardrail/'s
    issuer_priv, issuer_pub = _keypair()
    _, presenter_pub = _keypair()
    cfg = dataclasses.replace(
        config,
        permit_issuer=ISSUER,
        permit_issuer_key_id="k1",
        permit_issuer_private_key=issuer_priv,
    )

    aid, request, result = _decide_with_marker(
        conn, registry, cfg, "demo.sensitive_marker", presenter_pub, sensitive=True
    )

    approval_row = conn.execute(
        "SELECT packet_digest, proposed_by, created_at, expires_at FROM approvals WHERE id=?",
        (aid,),
    ).fetchone()
    reconstructed = _reconstruct_packet(
        conn,
        aid,
        request,
        proposed_by=approval_row["proposed_by"],
        created_at=from_iso(approval_row["created_at"]),
        expires_at=from_iso(approval_row["expires_at"]),
    )

    # The packet itself: the marker is gone, replaced by redact_param's own
    # exact shape, not a guess at what "redacted" looks like.
    assert reconstructed["params"]["national_id"] == approval_packet.redact_param(MARKER)
    reconstructed_bytes = json.dumps(reconstructed).encode("utf-8")
    assert MARKER.encode("utf-8") not in reconstructed_bytes

    # Tied to what the decision actually committed to, not merely to what a
    # rebuild would produce: the reconstruction's digest equals the one the
    # row and the permit both carry, and both are hash-shaped.
    reconstructed_digest = approval_packet.packet_digest(reconstructed)
    assert reconstructed_digest == approval_row["packet_digest"]
    assert result.bound_permit is not None
    _, claims = jws.verify(result.bound_permit, issuer_pub)
    assert claims["packet_digest"] == approval_row["packet_digest"]
    assert MARKER.encode("utf-8") not in claims["packet_digest"].encode("utf-8")
    assert MARKER.encode("utf-8") not in claims["action_digest"].encode("utf-8")

    # Everywhere else: the real value, by design -- not a second bug to fix.
    decision_row = conn.execute(
        "SELECT * FROM actions_audit WHERE id=?", (result.intent_audit_id,)
    ).fetchone()
    assert MARKER.encode("utf-8") in canonical_row_json(canonical_row_record(decision_row))
    exported = [row for row in export_rows(conn) if row["id"] == result.intent_audit_id]
    assert len(exported) == 1
    assert MARKER.encode("utf-8") in canonical_row_json(exported[0])
    assert MARKER in json.dumps(claims["authorization_details"])

    # No log line leaks it. Today, no module under onedoor/guardrail/ (the
    # direct-call flow this test exercises) calls `logging`/`logger.*` at
    # all -- checked directly -- so `caplog.records` is already empty here;
    # this assertion is about the marker, not about emptiness, so a log
    # line added later fails this test only if it leaks the marker, never
    # merely by existing.
    assert all(MARKER not in record.getMessage() for record in caplog.records)

    # Positive control: the same flow, the parameter not sensitive. The
    # marker now reaches the packet too, proving the search above can see
    # it when it IS there, not only when it isn't.
    caplog.clear()
    control_aid, control_request, _control_result = _decide_with_marker(
        conn, registry, cfg, "demo.sensitive_marker_control", presenter_pub, sensitive=False
    )
    control_row = conn.execute(
        "SELECT packet_digest, proposed_by, created_at, expires_at FROM approvals WHERE id=?",
        (control_aid,),
    ).fetchone()
    control_packet = _reconstruct_packet(
        conn,
        control_aid,
        control_request,
        proposed_by=control_row["proposed_by"],
        created_at=from_iso(control_row["created_at"]),
        expires_at=from_iso(control_row["expires_at"]),
    )
    assert control_packet["params"]["national_id"] == MARKER
    assert approval_packet.packet_digest(control_packet) == control_row["packet_digest"]
    assert all(MARKER not in record.getMessage() for record in caplog.records)
