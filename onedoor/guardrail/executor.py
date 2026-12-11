"""The guardrail executor — the critical path.

``evaluate_and_execute`` is a deterministic state machine over one SQLite
connection. Ordered checks: kill-switch (FIRST) -> policy lookup / default-deny ->
Tier-1 integrity -> bounds -> dry-run -> caps -> execute. It is the ONLY module
permitted to import/call connector ``act_*`` functions, via the injected
``ConnectorRegistry``.

Two-phase execution keeps the connector network call outside any DB lock:
Tx A decides + reserves caps + records intent, the connector runs unlocked, Tx B
appends the result. The audit log stays append-only throughout (two linked rows
for executed actions).
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from sqlite3 import Connection
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from onedoor.config import Settings
from onedoor.guardrail import approvals
from onedoor.guardrail import decision as decision_mod
from onedoor.guardrail.errors import ApprovalError
from onedoor.guardrail.mandate import MandateResolver
from onedoor.guardrail.models import (
    ActionRequest,
    ActionResult,
    JsonValue,
    Outcome,
    Source,
)
from onedoor.guardrail.policy import PolicyStore
from onedoor.guardrail.registry import ConnectorRegistry
from onedoor.store.clock import now_utc
from onedoor.store.db import tx


@dataclass(frozen=True)
class EngineConfig:
    approval_ttl_seconds: int
    connector_timeout_seconds: float
    tz: ZoneInfo
    # Group-commit batch size for RESULT audit rows. 0 = off (default): every
    # report is its own durable transaction. Intent rows are never buffered —
    # invariant 9 requires them durable before the permit is returned.
    audit_group_commit: int = 0
    # How long a permit may hold its budget reservation before, absent a report,
    # the reservation is reclaimed and the permit voided (AADP section 6). This
    # is the "execute_within" deadline. 0 disables reclamation.
    reservation_ttl_seconds: int = 3600
    # AADP -03 §8.1: the deployment's own mandate-layer client, never
    # built into onedoor and never called over a network by this package. None
    # (the default) means no action type ever consults a mandate authority,
    # regardless of any policy's `requires_external_authorization`.
    mandate_resolver: MandateResolver | None = None
    # The mandate authority's Ed25519 public key (raw 32 bytes), configured per
    # deployment. Required only when `mandate_resolver` is set; a ratification
    # cannot verify against a key nobody configured.
    mandate_authority_public_key: bytes | None = None
    # Bound-permit issuance (bound-permit profile §§3-4), configured per deployment.
    # None (the default, for all three) means no action type ever gets a bound
    # permit issued, whatever a policy's present_bound/bound_permit_action_type
    # say -- issuance needs an issuer identity and a signing key configured, the
    # same way mandate deferral needs a resolver configured before it does anything.
    permit_issuer: str | None = None
    permit_issuer_key_id: str | None = None
    permit_issuer_private_key: Any = None
    # The bound permit's `mandate` claim (0.15): off by default, so permits are
    # issued exactly as 0.14 issues them. A 0.14 recipient -- and a 0.15 one with
    # no mandate evaluator -- refuses a permit that carries the claim (step 11,
    # `mandate-unavailable`), so a deployment turns this on only once every
    # recipient can read it. The claim becomes the default in 0.16.
    permit_mandate_claim: bool = False
    # A reference to onedoor's own decision, joinable and checkable against an
    # export (ruling on joining a onedoor decision to a onetrace run). None (the
    # default) means no decide response ever carries a decision_ref -- this is a
    # deployment-declared id, never a hostname guessed at runtime, so a
    # deployment that has not set one gets no reference rather than a fabricated
    # one. Distinct from `permit_issuer`: that identifies who signs a bound
    # permit; this identifies who decided, for a plain, unsigned reference that
    # every decide response can carry regardless of whether bound permits are
    # ever used.
    issuer: str | None = None
    # Rules across a sequence (onedoor 0.11): the per-session cap on
    # `sequence_events` rows -- the oldest is dropped first once a session
    # reaches it, regardless of any one rule's own `within_seconds` (storage is
    # bounded independently of what a rule asks for). 500 is generous for a
    # single agent session's own settled actions; raise it for a deployment
    # whose sessions run far longer than that between restarts.
    sequence_max_events_per_session: int = 500
    # Two-person rule and escalation (onedoor 0.11): the deployment's own
    # lookup from an action type to a backup approver identity, consulted
    # only for a still-pending approval whose policy declares `approval.
    # escalate_after_seconds` and only once that window has elapsed. None
    # (the default) means escalation never fires, whatever a policy's own
    # `escalate_after_seconds` says -- the same "a mechanism configured by
    # its own hook, absent by default" shape `mandate_resolver` and
    # `permit_issuer` already use.
    escalation_resolver: Callable[[str], str | None] | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> EngineConfig:
        return cls(
            approval_ttl_seconds=settings.approval_ttl_seconds,
            connector_timeout_seconds=settings.connector_timeout_seconds,
            tz=ZoneInfo(settings.timezone),
            reservation_ttl_seconds=getattr(settings, "reservation_ttl_seconds", 3600),
        )


def _redact(message: str) -> str:
    return message[:200]


def _call_with_timeout(
    act: object, params: dict[str, JsonValue], timeout: float
) -> dict[str, JsonValue]:
    from onedoor.guardrail.registry import ActFn

    fn: ActFn = act  # type: ignore[assignment]
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(fn, params)
    try:
        return future.result(timeout=timeout)
    finally:
        # Don't block on a still-running connector call (the worker can't be
        # cancelled once started); return immediately after a timeout.
        pool.shutdown(wait=False, cancel_futures=True)


def evaluate_and_execute(
    request: ActionRequest,
    *,
    conn: Connection,
    registry: ConnectorRegistry,
    config: EngineConfig,
    now: datetime,
    policy_store: PolicyStore | None = None,
    approved_override: bool = False,
    resumes_audit_id: int | None = None,
    principal: str | None = None,
    consumes_approval: int | None = None,
) -> ActionResult:
    """Evaluate a request against policy and, if permitted, execute it.

    Since v0.2 this is a thin composition of the decision/enforcement split:
    :func:`onedoor.guardrail.decision.decide_and_reserve` (Tx A) -> connector call
    outside any DB lock -> :func:`onedoor.guardrail.decision.report_result` (Tx B).
    External enforcement points (an MCP proxy, a gateway filter) compose the
    same two phases around their own act.

    `resumes_audit_id`, `principal` and `consumes_approval` are passed through to
    :func:`onedoor.guardrail.decision.decide_and_reserve`, which is where they are
    actually documented -- see there.
    """
    outcome = decision_mod.decide_and_reserve(
        request,
        conn=conn,
        config=config,
        now=now,
        policy_store=policy_store,
        approved_override=approved_override,
        resumes_audit_id=resumes_audit_id,
        principal=principal,
        consumes_approval=consumes_approval,
    )
    if not isinstance(outcome, decision_mod.PermittedIntent):
        return outcome

    # --- CONNECTOR CALL (outside any DB lock), fail-soft. ---
    # All four outcomes are reachable here, and the distinctions are not cosmetic.
    # `no connector registered` means the action was NEVER ATTEMPTED -- the
    # dispatch found nothing to call -- so its reservation is released rather than
    # settled. Reporting that as `failure`, as this did before ND-039, charged budget
    # for an action that never occurred: the A4b defect, in the in-process binding.
    # A timeout is DOUBT, not evidence of non-occurrence: the connector may well have
    # acted and simply not returned, so it settles. Settle on doubt; release only on
    # a positive assertion.
    result_outcome: Outcome
    error: str | None
    payload: dict[str, JsonValue] | None
    if outcome.present_bound is not None:
        # AADP -03 §6's own fail-closed rule: a PEP that does not
        # recognize `present_bound` MUST refuse to exercise the permit itself and
        # report not_attempted. This in-process executor calls a connector directly
        # -- it does not implement audience presentation -- so it is exactly such a
        # PEP, and self-executing here would be the one thing the obligation exists
        # to prevent.
        result_outcome = Outcome.NOT_ATTEMPTED
        error = (
            f"permit is bound to audience {outcome.present_bound!r}; the in-process "
            f"executor does not implement presentation and refuses to self-execute"
        )
        payload = None
    else:
        act = registry.resolve(request.action_type)
        if act is None:
            result_outcome = Outcome.NOT_ATTEMPTED
            error, payload = "no connector registered for action_type", None
        else:
            try:
                payload = _call_with_timeout(act, request.params, config.connector_timeout_seconds)
                result_outcome, error = Outcome.SUCCESS, None
            except FuturesTimeout:
                result_outcome, error, payload = Outcome.TIMEOUT, "connector timeout", None
            except Exception as exc:
                result_outcome, error, payload = Outcome.FAILURE, _redact(str(exc)), None

    return decision_mod.report_result(
        outcome,
        conn=conn,
        config=config,
        outcome=result_outcome,
        payload=payload,
        error=error,
        approved_override=approved_override,
        now=now,
    )


def propose_action(
    action_type: str,
    params: dict[str, JsonValue],
    rationale: str,
    *,
    conn: Connection,
    registry: ConnectorRegistry,
    config: EngineConfig,
    source: Source = Source.LLM,
    session_id: str | None = None,
    cost_eur: Decimal = Decimal(0),
    now: datetime | None = None,
    policy_store: PolicyStore | None = None,
    principal: str | None = None,
) -> ActionResult:
    """The single write path. Mints the request id server-side (invariant 1/3/11).

    `principal` is recorded as who proposed a Tier-3
    approval this call creates (`approvals.proposed_by`), the same identity
    `cas_approve`'s self-approval exclusion later compares an approver
    against. Omitted (the default), the row stays unattributed -- exactly
    the 0.10.2 behaviour every existing caller of this function already
    expects, unaffected by this new, optional keyword. Omitting
    it is not merely silent about who proposed the action -- it also
    means NO identity is excluded from later approving it. The
    self-approval check compares the approver just presented against
    `proposed_by`; with `proposed_by` left `NULL`, there is nothing to
    compare against, so the very caller that proposed the action (under
    whatever identity it later presents) can approve its own proposal.
    Passing `principal` is what makes the proposer's own identity
    something that exclusion can ever apply to.
    """
    when = now or now_utc()
    request = ActionRequest(
        request_id=uuid4(),
        action_type=action_type,
        params=params,
        source=source,
        rationale=rationale,
        session_id=session_id,
        cost_eur=cost_eur,
        created_at=when,
    )
    return evaluate_and_execute(
        request,
        conn=conn,
        registry=registry,
        config=config,
        now=when,
        policy_store=policy_store,
        principal=principal,
    )


def resume_approval(
    approval_id: int,
    session_id: str,
    *,
    conn: Connection,
    registry: ConnectorRegistry,
    config: EngineConfig,
    now: datetime | None = None,
    policy_store: PolicyStore | None = None,
) -> ActionResult:
    """Approve a Tier-3 request as `session_id` and resume it through the full pipeline.

    This function authenticates nobody: `session_id` is whatever its caller
    established. The store refuses the approval when `session_id` is the principal
    recorded as having proposed the action.

    `cas_approve` runs OUTSIDE any `tx(conn)` here, per its own docstring: it is
    already one atomic, self-committing CAS. Above a policy's two-person
    threshold, a first approver's `NeedsMoreApprovers` must propagate with that
    vote already durable -- wrapping the call in an enclosing transaction would
    roll the vote back along with the exception, which is not "not approved
    yet", it is "the vote was lost".
    """
    when = now or now_utc()
    # A library vote is its own channel, the same way a key vote and
    # a link vote already are -- without this, a library vote carried no
    # channel at all, invisible to the mixed-channel check, and could pair
    # with a link vote (one recipient, one vote) to complete a two-person
    # approval that was never really two distinct identities being checked
    # against each other's channel.
    original = approvals.cas_approve(conn, approval_id, session_id, when, channel="library")
    with tx(conn):
        proposal_audit_id = approvals.proposed_audit_id(conn, approval_id)
        proposer_principal = approvals.proposed_decide_principal(conn, approval_id)
    resumed = original.model_copy(update={"request_id": uuid4(), "created_at": when})
    result = evaluate_and_execute(
        resumed,
        conn=conn,
        registry=registry,
        config=config,
        now=when,
        policy_store=policy_store,
        approved_override=True,
        resumes_audit_id=proposal_audit_id,
        principal=proposer_principal,
        consumes_approval=approval_id,
    )
    return result


def resume_ratification(
    approval_id: int,
    *,
    conn: Connection,
    registry: ConnectorRegistry,
    config: EngineConfig,
    now: datetime | None = None,
    policy_store: PolicyStore | None = None,
) -> ActionResult:
    """Resume a mandate-ratified request through the full pipeline, exactly once.

    Mirrors `resume_approval`'s shape: the single-use gate
    (`approvals.cas_resume_ratified`) runs BEFORE the resumed re-evaluation, in its
    own transaction, so a second resumption of the same ratified record -- under
    whatever fresh request_id it mints -- finds the row no longer 'ratified' and is
    refused before `evaluate_and_execute` runs a second time.
    """
    when = now or now_utc()
    with tx(conn):
        original = approvals.cas_resume_ratified(conn, approval_id, when)
        proposal_audit_id = approvals.proposed_audit_id(conn, approval_id)
    resumed = original.model_copy(update={"request_id": uuid4(), "created_at": when})
    result = evaluate_and_execute(
        resumed,
        conn=conn,
        registry=registry,
        config=config,
        now=when,
        policy_store=policy_store,
        approved_override=True,
        resumes_audit_id=proposal_audit_id,
        consumes_approval=approval_id,
    )
    return result


def deny_approval(
    approval_id: int, session_id: str, *, conn: Connection, now: datetime | None = None
) -> None:
    """`approvals.deny()` now manages its own transaction (0.13: the
    approvals-row update and the new decision row it writes commit
    together) -- wrapping it in another `tx()` here would nest a second
    `BEGIN IMMEDIATE`, which sqlite3 refuses."""
    when = now or now_utc()
    approvals.deny(conn, approval_id, session_id, when)


__all__ = [
    "ApprovalError",
    "EngineConfig",
    "deny_approval",
    "evaluate_and_execute",
    "propose_action",
    "resume_approval",
    "resume_ratification",
]
