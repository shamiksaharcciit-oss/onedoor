"""Tier-3 approval lifecycle (pure persistence).

State transitions use compare-and-set so the TTL-expiry race is closed: approving
after expiry affects zero rows and is rejected. The ``actions_audit`` table stays
append-only; the ``approvals`` table is legitimately mutable lifecycle state.

This module does NOT import the executor. The *resume-on-approve* orchestration
lives in :mod:`app.guardrail.executor` (which imports this), avoiding a cycle.
"""

from __future__ import annotations

import hmac
import json
import sqlite3
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from onedoor._vendor.canonical import digest_obj
from onedoor.guardrail import audit
from onedoor.guardrail.caps import resolve_cost
from onedoor.guardrail.errors import ApprovalError, NeedsMoreApprovers
from onedoor.guardrail.models import (
    ActionRequest,
    Approval,
    ApprovalState,
    CheckId,
    Decision,
    JsonValue,
    PolicyDecision,
    Tier,
)
from onedoor.guardrail.policy import PolicyStore
from onedoor.permit import approval_packet
from onedoor.store.clock import from_iso, to_iso
from onedoor.store.db import tx

RESUME_DIGEST_KIND = "onedoor/resume-request-digest/1"


def normalize_identity(identity: str) -> str:
    """An approver identity compared the same way
    regardless of case, edge whitespace, or a Unicode format character
    hidden inside it -- "alice", "Alice", "alice " and "alice" followed by
    a zero-width space were four different identities to an exact-string
    comparison, each counted as its own approver. NFKC normalization,
    then casefolding, then trimming closes the first three; a format
    character (Unicode category `Cf` -- a zero-width space, a
    left-to-right override, and similarly invisible codepoints) surviving
    that is refused outright rather than silently accepted, since nothing
    about its presence can be display-verified by a human reading a log.
    """
    normalized = unicodedata.normalize("NFKC", identity).casefold().strip()
    if any(unicodedata.category(ch) == "Cf" for ch in normalized):
        raise ApprovalError(
            f"identity {identity!r} holds a Unicode format character, which is refused"
        )
    return normalized


def resume_digest(action_type: str, params: dict[str, JsonValue]) -> str:
    """What a resumed proposal is CHECKED against: the request's canonical digest,
    deliberately WITHOUT `request_id`.

    `onedoor.guardrail.mandate.core_digest` solves the opposite problem -- it is
    request_id-bound ON PURPOSE, so a ratification cannot be replayed onto a
    different record. A resumed LangGraph node rebuilds its `ActionRequest` with a
    fresh `request_id` every time (that is the bug this digest exists to catch
    around, not a property to bind to), so the two facts that make a resume "the
    same request" are exactly `action_type` and `params` -- the same canonical
    rendering `core_digest` uses for `params`, reused here rather than introducing
    a second canonicalisation scheme.
    """
    params_digest = digest_obj(_canon(params))
    return digest_obj(
        {"kind": RESUME_DIGEST_KIND, "action_type": action_type, "params_digest": params_digest}
    )


def _canon(value: object) -> object:
    if isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _canon(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_canon(v) for v in value]
    return value


def _row_to_approval(row: sqlite3.Row) -> Approval:
    keys = row.keys()
    return Approval(
        approval_id=int(row["id"]),
        request=loads_request(row["request_json"]),
        state=ApprovalState(row["state"]),
        created_at=from_iso(row["created_at"]),
        expires_at=from_iso(row["expires_at"]),
        decided_at=from_iso(row["decided_at"]) if row["decided_at"] else None,
        decided_by_session=row["decided_by_session"],
        resulting_audit_id=row["resulting_audit_id"],
        approvers=(
            json.loads(row["approvers_json"])
            if "approvers_json" in keys and row["approvers_json"]
            else []
        ),
        backup_approver=row["backup_approver"] if "backup_approver" in keys else None,
        escalated_at=(
            from_iso(row["escalated_at"])
            if "escalated_at" in keys and row["escalated_at"]
            else None
        ),
        link_used_at=(
            from_iso(row["link_used_at"])
            if "link_used_at" in keys and row["link_used_at"]
            else None
        ),
        link_sent=bool(row["link_sent"]) if "link_sent" in keys else False,
        link_channel=row["link_channel"] if "link_channel" in keys else None,
    )


def dumps_request(request: ActionRequest) -> str:
    """Persist a request so its numeric params survive the round trip.

    `model_dump_json()` renders a `Decimal` param as a JSON *string*, and the
    approval resumption then re-validates it as a `str` -- which the bounds gate
    refuses as "must be numeric", denying every approved numeric action. Found by
    running the MCP demo end to end after E10's `parse_float=Decimal` landed: step 5,
    "a human approves", reported `approved action did not execute (reason: bounds)`.

    It fails closed, so it is a correctness break rather than a safety hole. Same
    class as the audit serializer, at the other persistence boundary -- a numeric
    parameter must be a JSON number wherever it is stored, or it stops being numeric
    when read back.
    """
    return audit.dumps_json_value(request.model_dump())


def loads_request(text: str) -> ActionRequest:
    """The matching read: JSON numbers become `Decimal`, never float (E10)."""
    return ActionRequest.model_validate(json.loads(text, parse_float=Decimal))


def create(
    conn: sqlite3.Connection,
    request: ActionRequest,
    ttl_seconds: int,
    now: datetime,
    *,
    mandate_core_digest: str | None = None,
    mandate_combined: bool = False,
    proposed_by: str | None = None,
    thread_id: str | None = None,
    tool_call_id: str | None = None,
    policy_store: PolicyStore | None = None,
) -> int:
    """Create a pending approval.

    `mandate_core_digest` set marks it mandate-gated: `cas_approve`/
    `deny` refuse it structurally, and only `onedoor.guardrail.mandate.ratify` can
    resolve it, against exactly this digest.

    `mandate_combined` marks a mandate-gated approval whose action onedoor's own checks
    also send to a human: it is released only when the mandate authority has ratified it
    AND an approver has then approved it (`mandate_authority` 2 rather than 1).

    `proposed_by` is the principal that asked, as authenticated by the caller of the
    engine; `cas_approve` refuses an approval by that same principal.

    `thread_id`/`tool_call_id` (migration `0030`) are the caller's resume key, when it
    has one -- NULL for every caller that does not (the HTTP service, the MCP
    integration, direct engine calls), unconstrained by the unique index either way.
    `request_digest` is computed and stored ONLY when both are given: a row with no
    resume key is never looked up by `find_by_resume_key`, and `resume_digest` rejects
    a raw float in `params` (E10) -- a real, legitimate shape for a caller that has no
    resume key and no reason to canonicalise anything. Computing it unconditionally
    would make an ordinary, non-resumable propose fail on a param shape every other
    path on this route already tolerates.

    `required_approvers_at_proposal` (migration `0042`) is
    `required_approvers` evaluated against the policy AS IT STANDS RIGHT NOW,
    frozen into the row -- the snapshot `cas_approve` later compares against
    the then-current policy, taking whichever is stricter.
    """
    digest = (
        resume_digest(request.action_type, request.params)
        if thread_id is not None and tool_call_id is not None
        else None
    )
    snapshot_required = required_approvers(
        conn, request, policy_store=policy_store or PolicyStore()
    )
    cur = conn.execute(
        "INSERT INTO approvals "
        "(request_json, action_type, state, created_at, expires_at, "
        "mandate_authority, mandate_core_digest, proposed_by, "
        "thread_id, tool_call_id, request_digest, required_approvers_at_proposal) "
        "VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            dumps_request(request),
            request.action_type,
            to_iso(now),
            to_iso(now + timedelta(seconds=ttl_seconds)),
            (2 if mandate_combined else 1) if mandate_core_digest is not None else None,
            mandate_core_digest,
            proposed_by,
            thread_id,
            tool_call_id,
            digest,
            snapshot_required,
        ),
    )
    return int(cur.lastrowid or 0)


_NO_PRINCIPAL = b"\x00onedoor/no-principal"
"""A byte string no real principal can produce (`keys.fingerprint` output
never carries a NUL), so `principal_matches` can compare the "nobody
authenticated" case the same way it compares two real principals -- never a
branch that skips comparing at all."""


def _principal_bytes(principal: str | None) -> bytes:
    return _NO_PRINCIPAL if principal is None else principal.encode("utf-8")


def principal_matches(a: str | None, b: str | None) -> bool:
    """Constant-time identity match, where `None` and the literal text its
    own fold produces are one identity (below) -- a caller who authenticated
    nobody is compared against that fact itself, not treated as a wildcard
    that matches whoever else also authenticated nobody only by accident of
    both being absent checks.

    `None` and the literal text `_NO_PRINCIPAL` decodes to are one bucket
    here: `_principal_bytes` folds both to the same sentinel, so a caller
    presenting that exact text as its own principal would match a row
    proposed with no principal at all. This is safe because no real
    fingerprint can ever take that shape: `_NO_PRINCIPAL` is NUL-prefixed,
    and `keys.fingerprint` returns only its own fixed prefix followed by
    lowercase hex -- a byte sequence that never contains a NUL. A real
    principal can only collide with `None` here by typing the sentinel's
    own text literally, never by holding a fingerprint this module ever
    issued."""
    return hmac.compare_digest(_principal_bytes(a), _principal_bytes(b))


def find_by_resume_key(
    conn: sqlite3.Connection,
    thread_id: str,
    tool_call_id: str,
    now: datetime,
    principal: str | None,
) -> tuple[sqlite3.Row | None, bool, bool]:
    """The row, if any, a resume with this exact (thread_id, tool_call_id) AND
    this exact principal would reuse -- whether a row for a DIFFERENT
    principal exists at this key, for the caller's own evidence only -- and
    whether the CALLER'S OWN row at this key was just expired here.

    The rule, stated once over every value of :class:`ApprovalState`: a row is
    IN FLIGHT while its state is `pending`, `ratified` or `approved` AND
    `expires_at` is later than `now`. A resume key reuses its in-flight row,
    and only that; everything else -- `denied`, `expired`, `consumed`,
    `executed`, or any of the three in-flight states past its own expiry --
    gets a fresh row.

    A LangGraph resume re-executes the interrupted node from the top --
    `_decide()` runs once with no reference, which must find the row
    whatever in-flight state waiting left it in (`pending`: no one has acted;
    `ratified`: the mandate authority has, the approver hasn't yet;
    `approved`: the approver has, but the resumed node hasn't yet presented
    the reference to consume it) -- and only then, separately, with the
    reference. A row that has been consumed, denied or expired is no longer
    reusable -- `cas_approve`/`cas_resume_ratified` will never flip it again
    -- so a resume that finds one must get a fresh pending approval of its
    own, the same as a caller presenting this resume key for the very first
    time.

    An in-flight row found past its own `expires_at` is marked `expired`
    here, in the caller's own transaction, before returning --
    nothing in `onedoor/` calls `sweep`, so without this an approval past its
    expiry would otherwise keep its in-flight state and be reused forever
    (and, for `pending`/`ratified`, never actually be approvable again
    either). This runs whoever's row it is: a maintenance write, not a
    disclosure by itself. The THIRD return value is `True` only when the row
    just expired this way was the CALLER'S OWN (by `principal_matches`) --
    the caller's own resume is told apart from a key nothing was ever
    proposed at, so it can be denied rather than silently re-proposed
    (`CheckId.APPROVAL_EXPIRED`). A different principal's row expiring here
    is still just expired, as before -- `other_in_flight` is unexpired-only,
    unchanged by this; nothing new is disclosed about another principal.

    **A row at this key for a DIFFERENT principal is treated exactly as no
    row at all**: the first return value is `None`, the same as when nothing
    matches the key itself, and the caller gets no id, no state and no
    `RESUME_REQUEST_MISMATCH` from it. The second return value is `True`
    whenever some OTHER principal holds an in-flight, unexpired row at this
    key -- whether or not the caller also has its own -- so the caller can
    still record the fact in its own ledger's evidence, never in anything a
    caller sees.

    Since migration `0052`, more than one principal can hold its own
    in-flight row at the same key at once, so every row at the key is read
    and every lapsed one is expired here -- not only the first one SQLite
    happens to return, which (reading the index that satisfies this query)
    is ordered by principal, not by proposal order. Reading and expiring
    only the first row let a caller's OWN still-live row go unread whenever
    some other principal's row sorted ahead of it, live or lapsed; the
    caller's own resume then collided with its own existing row trying to
    propose a "fresh" one that already existed.

    Returns the raw row (not an :class:`Approval`) because the caller needs
    `request_digest` and `id` to decide whether to reuse it at all -- `_row_to_approval`
    would have to grow a field most callers never need.
    """
    rows: list[sqlite3.Row] = conn.execute(
        "SELECT * FROM approvals WHERE thread_id=? AND tool_call_id=? "
        "AND state IN ('pending', 'ratified', 'approved')",
        (thread_id, tool_call_id),
    ).fetchall()
    own_row: sqlite3.Row | None = None
    other_in_flight = False
    own_expired = False
    for row in rows:
        mine = principal_matches(row["proposed_by"], principal)
        if row["expires_at"] <= to_iso(now):
            conn.execute("UPDATE approvals SET state='expired' WHERE id=?", (row["id"],))
            if mine:
                own_expired = True
            continue
        if mine:
            own_row = row
        else:
            other_in_flight = True
    return own_row, other_in_flight, own_expired


def get(conn: sqlite3.Connection, approval_id: int) -> Approval | None:
    row = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
    return _row_to_approval(row) if row else None


def list_pending(conn: sqlite3.Connection) -> list[Approval]:
    rows = conn.execute("SELECT * FROM approvals WHERE state='pending' ORDER BY created_at DESC")
    return [_row_to_approval(r) for r in rows]


def _refuse_if_mandate_gated(
    conn: sqlite3.Connection, approval_id: int, *, session_id: str, now: datetime
) -> None:
    """The structural half of the rule: not merely "the HTTP route doesn't expose
    it", but "this function refuses it even if something else calls it directly".

    AADP -03 §8.1: an approval waiting on a mandate-layer deferral is resolved by
    the mandate authority's ratification and by nothing else -- an admin key is
    "nothing else", however it reaches this function.

    A refused attempt is still an attempt, and is audited -- who tried, when, which
    approval -- BEFORE `ApprovalError` is raised, the same way a wrong-key
    ratification attempt is audited before `mandate.ratify` refuses it. Silence here
    would mean the one route explicitly forbidden from resolving a mandate-gated
    approval is also the one route that leaves no trace when it tries.
    """
    row = conn.execute(
        "SELECT mandate_authority, state FROM approvals WHERE id=?", (approval_id,)
    ).fetchone()
    if row is not None and row["mandate_authority"] == 2 and row["state"] == "ratified":
        return  # the mandate half is done; an approver may now give the other half
    if row is not None and row["mandate_authority"]:
        intent_row = conn.execute(
            "SELECT * FROM actions_audit WHERE approval_id=? ORDER BY id DESC LIMIT 1",
            (approval_id,),
        ).fetchone()
        if intent_row is not None:  # pragma: no cover - defensive; every approval has one
            audit.append_expiry(
                conn,
                intent_row,
                now,
                detail=f"admin attempt by session {session_id!r} on a mandate-gated approval",
                kind="mandate_admin_attempt",
                reason=CheckId.EXTERNAL_AUTHORIZATION,
                decision=Decision.DENIED,
                request_id=str(uuid4()),
            )
        if row["mandate_authority"] == 2:
            raise ApprovalError(
                f"approval {approval_id} needs the mandate-layer authority's ratification "
                f"first (onedoor.guardrail.mandate.ratify); an approver can approve it only "
                f"after that"
            )
        raise ApprovalError(
            f"approval {approval_id} waits on a mandate-layer ratification (AADP -03 "
            f"§8.1); it resolves only through onedoor.guardrail.mandate.ratify, never "
            f"through an admin key"
        )


def required_approvers(
    conn: sqlite3.Connection, request: ActionRequest, *, policy_store: PolicyStore
) -> int:
    """How many distinct approvers this request's own policy needs before an
    approval resumes it, AS THE POLICY READS RIGHT NOW -- 1 unless the
    policy declares `approval.two_person_above_eur` and this request is
    above it. An amount that cannot be resolved at all never reads as the
    lower requirement: the same "unknown is never a free pass" rule
    `caps.resolve_cost`'s own docstring states for a euro cap applies here
    too.

    Public (not `_required_approvers`) since `create` now calls this too, to
    snapshot the answer at proposal time -- `cas_approve` uses this same
    function again at approval time, and takes the stricter of the two:
    a policy edited between proposal and approval
    must not let an action proposed under the stricter rule complete with
    only one approver, nor hold a proposal to a rule that was tightened
    specifically to catch it.
    """
    policy = policy_store.get(conn, request.action_type)
    if policy.approval is None or policy.approval.two_person_above_eur is None:
        return 1
    cost = resolve_cost(policy, request)
    if cost is None or cost > policy.approval.two_person_above_eur:
        return 2
    return 1


def _resolution_packet(
    conn: sqlite3.Connection,
    approval_id: int,
    request: ActionRequest,
    *,
    proposed_by: str | None,
    created_at: datetime,
    expires_at: datetime,
    channel: str | None,
    policy_store: PolicyStore,
) -> tuple[str | None, str | None, str | None]:
    """approval-packet-v1.md Sections 1-7: `(packet_digest, packet_format,
    basis)` for the approval resolving right now, or `(None, None, None)`
    if this approval has no `PROPOSED` row at all (defensive -- every
    approval this engine creates today is immediately followed by one, so
    this is never reached on a fresh database; Section 1's own values are
    never computed from a live policy lookup as a fallback).

    `tier`/`rule`/`policy_version` come from that `PROPOSED` row --
    specifically the one `proposed_audit_id()` names, the earliest, never a
    later `PROPOSED` row a resumed propose call under the same
    `approval_id` can add (spec Section 1's own new sentence). `basis` is
    derived from `channel` (Section 7): `"stated_by_caller"` iff
    `channel == "library"`, `"presented"` for `"key"`/`"link"`, and omitted
    (`None`) when `channel` itself is `None` -- a decision with no recorded
    channel asserts no basis rather than guessing `"presented"`.
    """
    proposed_id = proposed_audit_id(conn, approval_id)
    if proposed_id is None:
        return None, None, None
    proposed_row = conn.execute(
        "SELECT effective_tier, reason_code, policy_version FROM actions_audit WHERE id=?",
        (proposed_id,),
    ).fetchone()
    policy = policy_store.get(conn, request.action_type)
    resolved_params = approval_packet.resolve_sensitive_paths(
        request.params, policy.sensitive_params
    )
    packet = approval_packet.build_packet(
        approval_id=approval_id,
        action_type=request.action_type,
        tier=Tier(int(proposed_row["effective_tier"])).name.lower(),
        rule=str(proposed_row["reason_code"]),
        params=resolved_params,
        proposed_by=proposed_by,
        cost_eur=request.cost_eur,
        created_at=created_at,
        expires_at=expires_at,
        policy_version=proposed_row["policy_version"],
    )
    digest = approval_packet.packet_digest(packet)
    if channel is None:
        basis = None
    elif channel == "library":
        basis = "stated_by_caller"
    else:
        basis = "presented"
    return digest, approval_packet.FORMAT, basis


def cas_approve(
    conn: sqlite3.Connection,
    approval_id: int,
    session_id: str,
    now: datetime,
    *,
    policy_store: PolicyStore | None = None,
    channel: str | None = None,
    renderer: str | None = None,
) -> ActionRequest:
    """Flip pending -> approved iff still pending, unexpired, and (above the
    request's own policy's two-person threshold) a second, DIFFERENT
    identity has now approved too. Returns the request once truly approved.

    The principal that proposed the action can never approve it: refused here, in the
    store, so the rule holds for every caller rather than only for the enforcement
    points that choose not to offer an approve method. The same identity approving
    twice does not count as two: a repeat call from an identity already recorded in
    `approvers_json` is refused the same way -- never silently a no-op, and never
    double-counted.

    A combined approval (`mandate_authority=2`) only reaches here from
    `state='ratified'` -- stated limit, not an oversight: the mandate authority must
    ratify FIRST, before an approver can act; an approver cannot approve a combined
    approval that is still merely `pending`. The requirement this satisfies is
    narrower than "either order works" -- it is that neither authority alone resumes
    the action, which this still holds regardless of the ordering restriction.

    Below its own policy's two-person threshold -- the common case, and every
    policy before this feature existed -- this behaves exactly as before: one
    approver, any identity but the proposer, flips the state straight to
    approved. `NeedsMoreApprovers` (an `ApprovalError`, so every existing caller
    that already catches the parent class handles this the same way) is raised
    instead when this approver was validly recorded but the policy needs at
    least one more, different, identity first -- the row stays `pending`, with
    this approver now in `approvers_json`, ready for the next one.

    `channel` names which identity space this
    approver's vote was recorded through -- `"key"` for an admin key's
    fingerprint, `"link"` for a signed approval link's recipient, `"library"`
    for a vote through `executor.resume_approval` with no key or link
    involved at all. These three spaces can never be equal as strings, so
    without this a vote through one space and a vote through another from
    "the same person" counted as two different ones. Once any vote on this
    approval carries a known channel, a new vote through a DIFFERENT known
    channel is refused as a mixed pair, not counted -- see the table in
    `docs/integration-service.md` and the design note for exactly which
    pairs complete an approval and which don't. `None` (only a pre-7a4 row,
    since every caller now names its own channel) means no channel is
    tracked for this approval at all -- the check is skipped entirely, the
    same "nothing recorded, current behaviour" fallback this engine's other
    migrations already use.

    `packet_digest`/`packet_format`/`basis` (approval-packet-v1.md Section 7,
    migration `0057`) are built here, from this approval's own `PROPOSED`
    row (`_resolution_packet()`), only when this call is the one that
    actually resolves the approval (`fully_approved`); a vote that still
    leaves it pending (`NeedsMoreApprovers`) never writes them, since the
    approval has not resolved. `renderer` stays the caller's to supply --
    nothing here can derive which renderer, if any, drew a page for this
    decision; `None` (the default) omits it, since no renderer exists yet.

    Do not wrap this call in `onedoor.store.db.tx` (`with tx(conn): ...`): the
    mutation is already one atomic `UPDATE`, self-contained exactly like every
    other CAS in this module, and commits on its own under the store's
    autocommit connection the moment it runs. Wrapping it in an *explicit*
    transaction defers that commit to the `with` block's own exit -- and
    `NeedsMoreApprovers` would then roll back the very approver this call
    just recorded, along with it, which is not "not approved yet", it is
    "the vote was lost".
    """
    _refuse_if_mandate_gated(conn, approval_id, session_id=session_id, now=now)
    normalized_session_id = normalize_identity(session_id)
    row = conn.execute(
        "SELECT proposed_by, state, created_at, expires_at, request_json, mandate_authority, "
        "approvers_json, approver_channels_json, decided_at, decided_by_session, "
        "required_approvers_at_proposal "
        "FROM approvals WHERE id=?",
        (approval_id,),
    ).fetchone()
    if row is None:
        raise ApprovalError(f"approval {approval_id} not pending or already expired")
    if row["proposed_by"] is not None and normalize_identity(row["proposed_by"]) == (
        normalized_session_id
    ):
        raise ApprovalError(
            f"approval {approval_id} was proposed by {session_id!r}; the principal that "
            f"proposed an action cannot approve it"
        )
    valid_state = (row["state"] == "pending" and row["mandate_authority"] is None) or (
        row["state"] == "ratified" and row["mandate_authority"] == 2
    )
    if not valid_state or str(row["expires_at"]) <= to_iso(now):
        raise ApprovalError(f"approval {approval_id} not pending or already expired")
    current_json = row["approvers_json"] or "[]"
    current_approvers: list[str] = json.loads(current_json)
    if normalized_session_id in {normalize_identity(a) for a in current_approvers}:
        raise ApprovalError(
            f"approval {approval_id} was already approved by {session_id!r}; the same "
            f"identity approving twice does not count as two"
        )
    current_channels_json = row["approver_channels_json"] or "[]"
    current_channels: list[str | None] = json.loads(current_channels_json)
    known_channels = {c for c in current_channels if c is not None}
    if channel is not None and known_channels and channel not in known_channels:
        raise ApprovalError(
            f"approval {approval_id} already has a vote recorded through a different "
            f"channel; a vote through one identity space and a vote through another "
            "do not count as two people"
        )
    request = loads_request(row["request_json"])
    store = policy_store or PolicyStore()
    current_required = required_approvers(conn, request, policy_store=store)
    # The stricter of the two: a policy edited between
    # proposal and approval must not let an action proposed under the
    # stricter rule complete with only one approver (loosened since), nor
    # hold a proposal to a rule tightened specifically to catch it (the
    # CURRENT policy is then the stricter one). `None` -- a row from before
    # this migration, with no snapshot recorded -- falls back to the current
    # policy alone, the same behaviour this program always had.
    snapshot_required = row["required_approvers_at_proposal"]
    required = (
        current_required
        if snapshot_required is None
        else max(current_required, int(snapshot_required))
    )
    new_approvers = [*current_approvers, normalized_session_id]
    new_channels = [*current_channels, channel]
    fully_approved = len(new_approvers) >= required
    new_state = "approved" if fully_approved else row["state"]
    if fully_approved:
        resolved_digest, resolved_format, resolved_basis = _resolution_packet(
            conn,
            approval_id,
            request,
            proposed_by=row["proposed_by"],
            created_at=from_iso(row["created_at"]),
            expires_at=from_iso(row["expires_at"]),
            channel=channel,
            policy_store=store,
        )
    else:
        resolved_digest = resolved_format = resolved_basis = None
    cur = conn.execute(
        "UPDATE approvals SET approvers_json=?, approver_channels_json=?, state=?, "
        "decided_at=?, decided_by_session=?, "
        "packet_digest=?, packet_format=?, basis=?, renderer=? "
        "WHERE id=? AND expires_at > ? AND (proposed_by IS NULL OR proposed_by != ?) "
        "AND approvers_json=? "
        "AND ((state='pending' AND mandate_authority IS NULL) "
        "OR (state='ratified' AND mandate_authority=2))",
        (
            json.dumps(new_approvers),
            json.dumps(new_channels),
            new_state,
            to_iso(now) if fully_approved else row["decided_at"],
            normalized_session_id if fully_approved else row["decided_by_session"],
            resolved_digest,
            resolved_format,
            resolved_basis,
            renderer if fully_approved else None,
            approval_id,
            to_iso(now),
            session_id,
            current_json,
        ),
    )
    if cur.rowcount == 0:
        raise ApprovalError(f"approval {approval_id} not pending or already expired")
    if not fully_approved:
        raise NeedsMoreApprovers(approval_id, required=required, recorded=len(new_approvers))
    row2 = conn.execute("SELECT request_json FROM approvals WHERE id=?", (approval_id,)).fetchone()
    return loads_request(row2["request_json"])


def escalate_if_due(
    conn: sqlite3.Connection,
    approval_id: int,
    *,
    resolver: Callable[[str], str | None] | None,
    now: datetime,
) -> str | None:
    """Set `backup_approver` once the policy's own `approval.
    escalate_after_seconds` has elapsed since this still-pending approval
    was created, if it has not already been set and a resolver is
    configured. Returns the backup approver -- whether just assigned or
    already set from an earlier check -- or `None` when escalation never
    fires (no resolver, the policy sets no `escalate_after_seconds`, the
    window has not elapsed yet, or the row is no longer pending).

    This is the "new step inserted before the existing expiry" the design
    note describes: called from `approval_ref.resolve`, the same lazy,
    checked-only-when-touched way expiry already is. Nothing here ever
    flips `state` or extends `expires_at` -- the existing full-TTL expiry
    fires exactly as before, on schedule, whether or not escalation did.
    """
    if resolver is None:
        return None
    row = conn.execute(
        "SELECT state, created_at, backup_approver, action_type FROM approvals WHERE id=?",
        (approval_id,),
    ).fetchone()
    if row is None or row["state"] != "pending":
        return None
    if row["backup_approver"] is not None:
        return str(row["backup_approver"])
    policy = PolicyStore().get(conn, row["action_type"])
    if policy.approval is None or policy.approval.escalate_after_seconds is None:
        return None
    created_at = from_iso(row["created_at"])
    if (now - created_at).total_seconds() < policy.approval.escalate_after_seconds:
        return None
    backup = resolver(row["action_type"])
    if backup is None:
        return None
    conn.execute(
        "UPDATE approvals SET backup_approver=?, escalated_at=? "
        "WHERE id=? AND state='pending' AND backup_approver IS NULL",
        (backup, to_iso(now), approval_id),
    )
    return backup


def cas_resume_ratified(conn: sqlite3.Connection, approval_id: int, now: datetime) -> ActionRequest:
    """Flip ratified -> approved iff still ratified. Returns the request.

    `mandate.ratify`'s own CAS (pending -> ratified) stops a second ratification of
    the same record; it does not stop a second RESUMPTION of the one ratification
    that already succeeded, since resuming is a separate call with no state check
    of its own. This is that check, mirroring `cas_approve`'s pending -> approved
    gate exactly: 'approved' is reused rather than adding a new state, because it
    means the same thing here as it does for an admin approval -- cleared for the
    one resumption now in flight, not yet consumed. A second resumption attempt,
    however it arrives or whatever request_id it mints, finds the row no longer
    'ratified' and is refused before anything executes twice.
    """
    cur = conn.execute(
        "UPDATE approvals SET state='approved' WHERE id=? AND state='ratified' "
        "AND mandate_authority=1",
        (approval_id,),
    )
    if cur.rowcount == 0:
        combined = conn.execute(
            "SELECT 1 FROM approvals WHERE id=? AND mandate_authority=2", (approval_id,)
        ).fetchone()
        if combined is not None:
            raise ApprovalError(
                f"approval {approval_id} also needs an approver's approval; the "
                f"ratification alone does not resume it"
            )
        raise ApprovalError(f"approval {approval_id} not ratified or already resumed")
    row = conn.execute("SELECT request_json FROM approvals WHERE id=?", (approval_id,)).fetchone()
    return loads_request(row["request_json"])


def deny(
    conn: sqlite3.Connection,
    approval_id: int,
    session_id: str,
    now: datetime,
    *,
    channel: str | None = None,
    renderer: str | None = None,
    policy_store: PolicyStore | None = None,
) -> None:
    """Refuse a pending approval. An approver may refuse a combined approval (a mandate
    deferral on an action onedoor also escalates) before or after the ratification --
    either authority saying no ends it. A mandate-only approval stays the mandate
    authority's alone.

    `channel` names which identity space this refusal came through -- the
    same three values and the same meaning as `cas_approve`'s own `channel`
    (`"key" | "link" | "library"`, `:462-476` above) -- so `basis`
    (approval-packet-v1.md Section 7) is recorded the same way whichever
    verdict the approval reaches. A denial is a single, terminal decision,
    never a vote among several, so this is its own column
    (`decided_channel`) rather than a parallel JSON list like
    `approver_channels_json`. `None` (the default) means no channel is
    recorded for this decision at all -- the same "nothing recorded,
    current behaviour" fallback this engine's other migrations already use.

    `packet_digest`/`packet_format`/`basis` (migration `0057`) are built
    here, from this approval's own `PROPOSED` row (`_resolution_packet()`),
    the same way `cas_approve` does -- every call to `deny` that matches a
    row resolves it immediately (no partial-vote state the way
    `cas_approve` has), so these are always written, never conditional on
    anything but a matching row existing. `renderer` stays the caller's to
    supply -- nothing here can derive which renderer, if any, drew a page
    for this decision; `None` (the default) omits it.

    A denial is a decision row too (approval-packet-v1.md Section 2; 0.13):
    once the `approvals` row flips to `denied`, this also writes one
    `kind="decision"` row to `actions_audit`, `reason_code=CheckId.
    APPROVER_DECLINED` (never one of the engine's own checks' codes),
    carrying the same `packet_digest`/`packet_format`/`basis`/`renderer`
    just written above, `approvers=[session_id]` (the same identity, in the
    same list shape, `cas_approve`'s own resumption gives an approval), and
    no permit claim, and naming the earliest PROPOSED row via
    `resumes_audit_id` -- the same link an approved resumption's own
    `exec_intent` row already carries. Like a
    resumption, it mints its own fresh `request_id` (`uuid4()`) rather than
    reusing the PROPOSED row's: `actions_audit` enforces one row per
    `(request_id, kind)`, and the PROPOSED row already holds `kind=
    "decision"` under the original one. Both writes commit
    together, inside one explicit transaction: a failure writing the audit
    row rolls the approvals-row UPDATE back too, so a denial is never half
    recorded.
    """
    row = conn.execute(
        "SELECT mandate_authority, proposed_by, created_at, expires_at, request_json "
        "FROM approvals WHERE id=?",
        (approval_id,),
    ).fetchone()
    if row is None or row["mandate_authority"] != 2:
        _refuse_if_mandate_gated(conn, approval_id, session_id=session_id, now=now)
    resolved_digest = resolved_format = resolved_basis = None
    request: ActionRequest | None = None
    proposed_id: int | None = None
    if row is not None:
        request = loads_request(row["request_json"])
        resolved_digest, resolved_format, resolved_basis = _resolution_packet(
            conn,
            approval_id,
            request,
            proposed_by=row["proposed_by"],
            created_at=from_iso(row["created_at"]),
            expires_at=from_iso(row["expires_at"]),
            channel=channel,
            policy_store=policy_store or PolicyStore(),
        )
        proposed_id = proposed_audit_id(conn, approval_id)
    with tx(conn):
        cur = conn.execute(
            "UPDATE approvals SET state='denied', decided_at=?, decided_by_session=?, "
            "decided_channel=?, packet_digest=?, packet_format=?, basis=?, renderer=? "
            "WHERE id=? AND (state='pending' OR (state='ratified' AND mandate_authority=2))",
            (
                to_iso(now),
                session_id,
                channel,
                resolved_digest,
                resolved_format,
                resolved_basis,
                renderer,
                approval_id,
            ),
        )
        if cur.rowcount == 0:
            raise ApprovalError(f"approval {approval_id} not pending")
        if request is not None and proposed_id is not None:
            proposed_row = conn.execute(
                "SELECT nominal_tier, effective_tier FROM actions_audit WHERE id=?",
                (proposed_id,),
            ).fetchone()
            audit.append(
                conn,
                request.model_copy(update={"request_id": uuid4()}),
                PolicyDecision(
                    decision=Decision.DENIED,
                    nominal_tier=Tier(int(proposed_row["nominal_tier"])),
                    effective_tier=Tier(int(proposed_row["effective_tier"])),
                    reason_code=CheckId.APPROVER_DECLINED,
                    detail="declined through an approval channel",
                    # The same identity `session_id` already is (`decided_by_session`
                    # above), in the same list shape `cas_approve`'s own resumption
                    # gives an approval -- `PolicyDecision.approvers` names whoever
                    # decided, not only whoever approved.
                    approvers=[session_id],
                ),
                kind="decision",
                now=now,
                approval_id=approval_id,
                resumes_audit_id=proposed_id,
                packet_digest=resolved_digest,
                packet_format=resolved_format,
                basis=resolved_basis,
                renderer=renderer,
            )


def proposed_audit_id(conn: sqlite3.Connection, approval_id: int) -> int | None:
    """The audit id of the row that proposed this approval (`kind='decision'`,
    the Tier-3 `PROPOSED` verdict written when the approval was created) --
    the link a resumption's own new audit row needs to name what it resumes.
    `None` if somehow no such row exists (defensive; every approval this
    module creates is immediately followed by exactly one).

    A read against `actions_audit`, not a new column on `approvals`: the
    audit row already carries `approval_id` (set by the same `decide_and_reserve`
    call that created this approval), so the link already exists in the one
    place it can never be edited out from under a caller.
    """
    row = conn.execute(
        "SELECT id FROM actions_audit WHERE approval_id=? AND kind='decision' "
        "ORDER BY id ASC LIMIT 1",
        (approval_id,),
    ).fetchone()
    return int(row["id"]) if row is not None else None


def proposed_decide_principal(conn: sqlite3.Connection, approval_id: int) -> str | None:
    """The decide key's own fingerprint that proposed this approval, so a
    resumption can record it and `/v1/report` does not refuse the same key
    that proposed the action in the first place.

    Read from `approvals.proposed_by` -- already set at proposal time for the
    self-approval check (`cas_approve`'s own `proposed_by == session_id`
    refusal) -- rather than from the proposal's own audit row: the PROPOSED
    decision's `kind='decision'` row never writes `decide_principal` (only an
    intent that resumes all the way to step 10 does), so that column reads
    `NULL` for every proposal regardless of who made it.

    `/v1/approvals/{id}/approve` resumes `decide_and_reserve` with no
    `principal` of its own -- the admin key that called `/approve` cannot be
    that principal, since each key holds exactly one role and `/v1/report` is
    gated on `require_decide`, never `require_admin`. The decide key that
    proposed the action is the one holding the "ticket" for it, and is the
    one meant to report its outcome once approved -- so it is that key's
    fingerprint the resumed row must carry, not the admin's and not `None`.
    """
    row = conn.execute("SELECT proposed_by FROM approvals WHERE id=?", (approval_id,)).fetchone()
    return None if row is None else row["proposed_by"]


def consume(conn: sqlite3.Connection, approval_id: int) -> None:
    """Flip approved -> consumed iff still approved; refuse otherwise.

    Called first, inside the transaction of the decision that resumes the approval,
    so the approval is used up by that decision whatever its verdict -- a denied
    resumption consumes it exactly as a permitted one does. A row no longer
    `approved` (used already, or lost to a concurrent resumption) is refused before
    anything is evaluated.
    """
    cur = conn.execute(
        "UPDATE approvals SET state='consumed' WHERE id=? AND state='approved'",
        (approval_id,),
    )
    if cur.rowcount == 0:
        raise ApprovalError(f"approval {approval_id} is not approved, or has already been used")


def record_result(conn: sqlite3.Connection, approval_id: int, audit_id: int | None) -> None:
    """Link a consumed approval to the audit row of the decision that consumed it."""
    conn.execute(
        "UPDATE approvals SET resulting_audit_id=? WHERE id=? AND state='consumed'",
        (audit_id, approval_id),
    )


def sweep(conn: sqlite3.Connection, now: datetime) -> int:
    """Lazily expire overdue pending approvals. Returns count expired."""
    cur = conn.execute(
        "UPDATE approvals SET state='expired' WHERE state='pending' AND expires_at <= ?",
        (to_iso(now),),
    )
    return cur.rowcount
