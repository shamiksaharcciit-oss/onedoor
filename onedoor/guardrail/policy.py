"""PolicyStore — read/lookup policies and effect policies, with default-deny synthesis.

An action type absent from the table resolves to a synthesized policy marked
``is_default_deny=True``, which the decision engine denies with reason
``default_deny`` (invariant 2): never proposed, never executed.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal

from onedoor.guardrail.models import (
    ApprovalNotify,
    ApprovalPolicy,
    Bounds,
    Caps,
    EffectPolicy,
    ParamEffectRule,
    Policy,
    SequencePolicy,
    Tier,
    UntrustedParams,
)
from onedoor.store.clock import from_iso


def _row_to_policy(row: sqlite3.Row) -> Policy:
    return Policy(
        action_type=row["action_type"],
        tier=Tier(row["tier"]),
        bounds=Bounds.model_validate_json(row["bounds_json"]),
        caps=Caps.model_validate_json(row["caps_json"]),
        effects=(
            json.loads(row["effects_json"], parse_float=Decimal)
            if "effects_json" in row.keys()
            else []
        ),
        param_effects=[
            ParamEffectRule.model_validate(r)
            for r in json.loads(row["param_effects_json"], parse_float=Decimal)
        ]
        if "param_effects_json" in row.keys()
        else [],
        dry_run=bool(row["dry_run"]),
        dry_run_until=from_iso(row["dry_run_until"]) if row["dry_run_until"] else None,
        compensating_command=row["compensating_command"],
        cost_param=row["cost_param"] if "cost_param" in row.keys() else None,
        undo_window_seconds=int(row["undo_window_seconds"]),
        requires_step_up=bool(row["requires_step_up"]),
        requires_external_authorization=(
            bool(row["requires_external_authorization"])
            if "requires_external_authorization" in row.keys()
            else False
        ),
        present_bound=row["present_bound"] if "present_bound" in row.keys() else None,
        bound_permit_action_type=(
            row["bound_permit_action_type"] if "bound_permit_action_type" in row.keys() else None
        ),
        untrusted_params=(
            UntrustedParams.model_validate_json(row["untrusted_params_json"])
            if "untrusted_params_json" in row.keys() and row["untrusted_params_json"]
            else None
        ),
        sensitive_params=(
            json.loads(row["sensitive_params_json"])
            if "sensitive_params_json" in row.keys() and row["sensitive_params_json"]
            else []
        ),
        known_values=(
            json.loads(row["known_values_json"])
            if "known_values_json" in row.keys() and row["known_values_json"] is not None
            else None
        ),
        sequence=(
            SequencePolicy.model_validate_json(row["sequence_json"])
            if "sequence_json" in row.keys() and row["sequence_json"]
            else None
        ),
        approval=(
            ApprovalPolicy.model_validate_json(row["approval_json"])
            if "approval_json" in row.keys() and row["approval_json"]
            else None
        ),
        approval_notify=(
            ApprovalNotify.model_validate_json(row["approval_notify_json"])
            if "approval_notify_json" in row.keys() and row["approval_notify_json"]
            else None
        ),
        is_default_deny=False,
    )


class _Snapshot:
    """Every policy and effect policy, reconstructed once per policy generation."""

    __slots__ = ("policies", "effects", "version")

    def __init__(self, conn: sqlite3.Connection, version: int) -> None:
        self.version = version
        self.policies: dict[str, Policy] = {
            r["action_type"]: _row_to_policy(r) for r in conn.execute("SELECT * FROM policies")
        }
        self.effects: dict[str, EffectPolicy] = {
            r["effect"]: EffectPolicy(
                effect=r["effect"],
                min_tier=Tier(r["min_tier"]) if r["min_tier"] is not None else None,
                caps=Caps.model_validate_json(r["caps_json"]),
            )
            for r in conn.execute("SELECT * FROM effect_policies")
        }


def invalidate(conn: sqlite3.Connection | None = None) -> None:
    """Drop the cached policy snapshot. Called by the loader after any write.

    ``PRAGMA data_version`` only changes for commits by *other* connections, so a
    process that edits policy through the same connection it decides on would
    otherwise keep reading its own stale snapshot.
    """
    if conn is not None:
        try:
            del conn._policy_snapshot  # type: ignore[attr-defined]
        except AttributeError:
            pass


def _snapshot(conn: sqlite3.Connection) -> _Snapshot:
    version = int(conn.execute("PRAGMA data_version").fetchone()[0])
    cached: _Snapshot | None = getattr(conn, "_policy_snapshot", None)
    if cached is not None and cached.version == version:
        return cached
    fresh = _Snapshot(conn, version)
    try:
        conn._policy_snapshot = fresh  # type: ignore[attr-defined]
    except AttributeError:
        pass  # a plain sqlite3.Connection cannot hold the cache; correctness is unaffected
    return fresh


class PolicyStore:
    """Thin read layer over the ``policies`` table, backed by a per-connection cache.

    The cache is invalidated by ``PRAGMA data_version`` (another connection
    committed) or explicitly by the loader (this connection wrote). Policy is read
    on every decision and changes rarely, which is the shape a cache is for — but
    the kill switch is deliberately NOT cached: a stale kill switch permits actions
    after a stop was ordered, and no latency saving is worth that.
    """

    def get(self, conn: sqlite3.Connection, action_type: str) -> Policy:
        policy = _snapshot(conn).policies.get(action_type)
        if policy is not None:
            return policy
        # Default-deny: the engine refuses anything marked is_default_deny before any
        # other policy field matters. Tier 3 and non-strict bounds only describe
        # the synthesized policy to readers such as the Studio's coverage map.
        return Policy(
            action_type=action_type,
            tier=Tier.CONFIRM,
            bounds=Bounds(strict_params=False),
            dry_run=False,
            is_default_deny=True,
        )

    def get_effect(self, conn: sqlite3.Connection, effect: str) -> EffectPolicy | None:
        return _snapshot(conn).effects.get(effect)

    def all(self, conn: sqlite3.Connection) -> list[Policy]:
        snap = _snapshot(conn)
        return [snap.policies[k] for k in sorted(snap.policies)]


def dry_run_observers(policies: Iterable[Policy], now: datetime) -> list[Policy]:
    """Every OBSERVE-tier policy among `policies` that is CURRENTLY rehearsing
    rather than actually reading, because `dry_run` has not been set to
    false -- the same `is_dry` formula `decision.py`'s own OBSERVE branch now
    checks at decide time (0.14; tier 0 did not check this before). Applied
    here to a whole set at once, not one request at a time, so a caller can
    name every one of them before anything is ever decided. Returned in the
    order given, not re-sorted -- naming them in the order their own source
    (a file, a pack) declared them reads more like that source, not a
    shuffled list of its contents."""
    return [
        p
        for p in policies
        if p.tier == Tier.OBSERVE
        and (p.dry_run or (p.dry_run_until is not None and now < p.dry_run_until))
    ]


def dry_run_observer_message(policy: Policy) -> str:
    """One line naming `policy` as a tier-0 (OBSERVE) policy that will
    rehearse rather than actually read -- the text `warnings.warn` and the
    read-only `dry-run-observers` command both show, written once so the
    two never drift apart."""
    return (
        f"onedoor: policy {policy.action_type!r} is tier 0 (OBSERVE) and dry_run "
        'is not false -- it will rehearse ("would have executed"), never actually '
        "run, until this policy sets dry_run: false. Before 0.14.0, tier 0 ran for "
        "real regardless of dry_run; see the 0.14.0 release notes."
    )
