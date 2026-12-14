"""Guardrail data models and enums — the contract every other module depends on.

Pure data: no I/O, no DB. Requests are frozen; only persisted approval rows carry
mutable lifecycle state.
"""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Literal, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from onedoor._vendor.canonical import canon_decimal

# A constrained recursive JSON value — keeps params typed under mypy --strict and
# makes the (untrusted) params surface explicit.
#
# `Decimal` is here because E10 rules that JSON numbers are parsed with
# `parse_float=Decimal`: nothing on the evaluation path may become an IEEE double, so
# a number that arrives over the wire arrives as a Decimal and must be representable
# in the envelope that records it. `float` remains accepted for the in-process
# binding, whose callers hand Python objects directly rather than bytes -- settled in
# 0.12.1, not left open: `ActionRequest._params_are_json` normalises
# every float in `params`, AT ANY DEPTH, to `Decimal(repr(value))` when the request is
# built, before any decision runs, so nothing past that point -- a digest, a bound, a
# cap check -- ever sees a raw float again. NaN and infinity have no finite decimal
# text and refuse outright, naming the key.
type JsonValue = (
    str | int | float | Decimal | bool | None | list["JsonValue"] | dict[str, "JsonValue"]
)


class Tier(IntEnum):
    """Autonomy tier per action type. IntEnum so the kill switch can clamp via min()."""

    OBSERVE = 0
    AUTO = 1
    AUTO_CAPPED = 2
    CONFIRM = 3


class Source(StrEnum):
    """Who built the request. Informational only — never affects the decision."""

    SCHEDULER = "scheduler"
    RULE = "rule"
    LLM = "llm"
    UI = "ui"
    UNDO = "undo"
    SYSTEM = "system"


class Decision(StrEnum):
    EXECUTED = "executed"
    DRY_RUN = "dry_run"
    PROPOSED = "proposed"
    DENIED = "denied"
    FAILED = "failed"


class Outcome(StrEnum):
    """What the enforcement point reports actually happened (ND-039, AADP A4b).

    A SEPARATE vocabulary from :class:`Decision`. `Decision` is the PDP's verdict --
    what was authorized; `Outcome` is the PEP's report -- what occurred. Overloading
    one with the other is how they got conflated in the first place: `report_result`
    took `ok: bool`, so `not_attempted` and `timeout` both collapsed into `failed`,
    the audit asserted an attempt that never happened, and the reservation settled
    before anything looked at the outcome -- **permanently charging budget for an
    action that never occurred**. That was a live conformance defect against `-00`,
    disclosed against `<=0.3.6`.

    Disposition, enforced in `report_result`:

        success        -> SETTLE   the action happened
        failure        -> SETTLE   it was attempted and did not succeed
        timeout        -> SETTLE   it may have happened; assume it did
        not_attempted  -> RELEASE  a positive assertion that it did not happen

    **Settle on doubt.** Release requires a positive assertion of non-occurrence,
    never an absence of information -- a timeout is doubt, not evidence. And the
    release is an AUDITED event, symmetric with reclamation expiry, never a silent
    adjustment: the audit's job is to make a false report attributable, not to
    prevent a trusted reporter from lying.
    """

    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    NOT_ATTEMPTED = "not_attempted"


class CheckId(StrEnum):
    """Which check produced the decision — recorded for full explainability."""

    KILL_SWITCH = "kill_switch"
    DEFAULT_DENY = "default_deny"
    BOUNDS = "bounds"
    # aadp/0.2 (ND-002, E1). Unit-neutral: the window and the unit belong in the
    # `budget` object (ND-003), not in the reason code. cap_daily_rate -> cap_rate;
    # cap_eur_day AND cap_eur_month both -> cap_value, which is why ND-003's
    # budget_json is not optional -- without it the evidence store can no longer
    # tell a day-cap breach from a month-cap one, a granularity regression on 0.3.5.
    #
    # Second clean break, 0.8.0: the draft's own registered names are
    # `budget_exhausted` / `rate_exhausted`, not `cap_value` / `cap_rate` -- the
    # same field name meant two different things (onedoor's `unit` carried what
    # the draft's `dimension` means), so a reader following the draft would get
    # the wrong meaning with no error. Same rule as the first break: gone from
    # this enum, not merely unused -- nothing constructs a `CheckId` from a
    # stored `reason_code` string (it is compared as a plain string throughout
    # the reading path), so a deprecated code needs no seat here to stay
    # readable. `onedoor.guardrail.receipt.CAP_REASONS` and `LegacyBudget` are
    # where a row sealed before 0.8.0 is still recognized, by its own literal
    # string, since the audit log is append-only and that row is never
    # rewritten.
    #
    # Clean break, no dual emission, each time: a PEP's behaviour is fixed by
    # the verdict, never by the reason string, so one that has never heard of
    # either name still denies correctly. The deprecated codes are retained
    # permanently in the IANA registry and MUST NOT be emitted by a PDP
    # advertising this reason vocabulary or later.
    RATE_EXHAUSTED = "rate_exhausted"
    BUDGET_EXHAUSTED = "budget_exhausted"
    DRY_RUN = "dry_run"
    TIER_CONFIRM = "tier_confirm"
    NO_COMPENSATION = "no_compensating_command"
    OBSERVE = "observe"
    PASSED = "passed"
    EFFECT_FLOOR = "effect_floor"
    MALFORMED = "malformed"
    COST_UNKNOWN = "cost_unknown"
    EXPIRED = "expired"  # a permit's reservation was reclaimed past its deadline
    # RESERVED, NEVER EMITTED until ND-005 wires the sender-binding check (E5). The
    # code lands now so the vocabulary change is complete in ONE breaking increment;
    # emitting it before the check exists would be a reason code for a check that
    # never ran. tests/guardrail/test_reason_vocabulary.py holds it unemitted.
    SENDER_MISMATCH = "sender_mismatch"
    # AADP -03 §8.1: a mandate-layer authority denied or deferred the
    # action. One code for both a mandate DENY and a mandate PENDING escalation --
    # the verdict (`denied` vs `proposed`) already distinguishes them; a second code
    # per outcome would be two answers to "why did the mandate layer act".
    EXTERNAL_AUTHORIZATION = "external_authorization"
    # AADP -03 §6: the request's presented_audience does not match
    # the action type's declared present_bound.
    PRESENT_BOUND = "present_bound"
    # onedoor's own extension, not an AADP-registered code: a resume (matched by
    # thread_id/tool_call_id) rebuilt a request whose canonical digest does not
    # match the one recorded on the approval row it would have reused. Refused
    # outright rather than silently reusing that row or silently proposing a new
    # one -- an approval is for one exact request, and a resume does not widen it.
    RESUME_REQUEST_MISMATCH = "resume_request_mismatch"
    # onedoor's own extension: a caller-marked `untrusted` path matched a
    # policy's own `untrusted_params.deny`/`hold` list. Checked before bounds
    # and caps -- a refusal here is about where a value came from, not what
    # it is.
    UNTRUSTED_INPUT = "untrusted_input"
    # onedoor's own extension (0.15): a param this policy names in its own
    # `known_values` carried a value outside its list. Only ever the reason on
    # a HELD decision (proposed for a person), never on a denial -- an
    # unlisted value is news for a person, not a refusal.
    UNLISTED_VALUE = "unlisted_value"
    # onedoor's own extension: a policy's own `sequence.rules` matched this
    # session's prior settled history -- an `after_tag` rule (a read tagged
    # earlier in this session) or a `count_over` rule (too many prior matching
    # actions already over a threshold). Checked before bounds and caps, the
    # same placement as untrusted-input, for the same reason: a stop here is
    # about what already happened, not about this action's own value.
    SEQUENCE_RULE = "sequence_rule"
    # onedoor's own extension: a policy's own `sequence.rules` is non-empty, and
    # the request carries no `session_id` -- there is no session history to check
    # a rule against, so the call is held for a human rather than silently let
    # through as though no rule existed. A policy that declares
    # `sequence.session_optional: true` is exempt.
    SEQUENCE_NO_SESSION = "sequence_no_session"
    # onedoor's own extension: a presented `ActionRequest.plan_ref` matched an
    # active plan (onedoor 0.11) and satisfied the approval
    # step that action's own nominal tier would otherwise have required. Every
    # other check still ran and still decided on its own merits -- a plan
    # replaces exactly the approval step, nothing else.
    PLAN_REF = "plan_ref"
    # onedoor's own extension: a resume (matched by thread_id/tool_call_id) found
    # its OWN in-flight approval at that key already past its own expires_at.
    # Denied outright, never silently re-proposed -- the caller already has one
    # answer for this exact request (none, since it never got one in time); a
    # fresh proposal would let an unanswered approval be retried indefinitely by
    # just resuming again. Scoped to the resume-key path only: a presented
    # `approval_ref` to an expired approval still answers through the ordinary
    # unknown-ref path (CheckId elsewhere), unchanged, keeping its enumeration
    # resistance.
    APPROVAL_EXPIRED = "approval_expired"
    # onedoor's own extension (onedoor 0.12, README Roadmap: "an unknown tool
    # outcome holds the action"): a caller's resume key (thread_id/tool_call_id)
    # already names an `exec_intent` row whose outcome is unknown -- no matching
    # `exec_result` has been reported yet. Proposed (held for a person) rather
    # than decided afresh and never re-executed automatically: a naive retry
    # after a timeout can carry out the same action twice while the first
    # attempt's own fate is still unresolved, so this is settled by a person
    # (who can check whether the first attempt actually happened), not by
    # onedoor guessing either way.
    OUTCOME_UNKNOWN_HOLD = "outcome_unknown_hold"
    # onedoor's own extension (0.13, approval-packet-v1.md Section 8): a
    # person with authority over a proposed action declined it through an
    # approval channel -- admin key, link, or library -- never the engine's
    # own checks, which keep their own codes (budget, kill switch, a plan
    # limit). Which channel declined it is on the approvals row this
    # decision resolves (`approvals.decided_channel`), not on this row;
    # which PROPOSED row it resolves is (`resumes_audit_id`).
    APPROVER_DECLINED = "approver_declined"
    # onedoor 0.15, the growth gate: a grown node acting through /v1/decide under its own
    # node key, refused before the ordinary decision. Status and privilege are read from
    # onedoor's growth graph, never from the caller.
    GROWTH_NODE_BINDING_MISMATCH = "growth_node_binding_mismatch"
    GROWTH_NODE_BLOCKED = "growth_node_blocked"
    GROWTH_NODE_QUARANTINED = "growth_node_quarantined"
    GROWTH_NODE_REVERSED = "growth_node_reversed"
    GROWTH_PRIVILEGE_EXCEEDED = "growth_privilege_exceeded"


class ApprovalState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    EXECUTED = "executed"
    """Written before approvals were consumed on every verdict; read, never written."""
    RATIFIED = "ratified"
    """A mandate-pending approval resolved by the mandate authority's
    own ratification (AADP -03 §8.1). A distinct state from `approved` on purpose --
    the two paths must never be structurally confusable, since only the mandate
    authority may produce this one (`approvals.cas_approve` never writes it)."""
    CONSUMED = "consumed"
    """A resumption was decided against this approval, whatever the verdict. Terminal:
    one human decision authorises one decision, never a standing permission."""


class NumericBound(BaseModel):
    """An inclusive numeric range for a parameter.

    `Decimal`, not `float`. These bounds are compared against parameter values that
    arrive over the wire, and E10 forbids an IEEE double anywhere on the evaluation
    path: a float bound admits any value that rounds onto it, so a request could
    exceed the policy maximum by up to half an ulp and be allowed (disclosed
    against <=0.3.6). Pydantic coerces int/float/str literals in policy YAML to
    Decimal here, so a policy written `max: 500.10` gets exactly 500.10.
    """

    model_config = ConfigDict(extra="forbid")
    min: Decimal | None = None
    max: Decimal | None = None

    @field_serializer("min", "max")
    def _canonical(self, value: Decimal | None) -> str | None:
        """Serialize through the canonical renderer, never `str(Decimal)`.

        `bounds_json` is part of the policy snapshot, and the snapshot is hashed into
        `version_hash`. Pydantic's default for Decimal is `str()`, which preserves
        authored scale -- so `max: 100.00` and `max: 100` would hash differently while
        meaning the same rule (E8's named trap, in the policy hash). One form, or
        the content-hash stops meaning "the rules changed".
        """
        return None if value is None else canon_decimal(value)


class Bounds(BaseModel):
    """Parameter bounds for an action type. Lives in the policy table (invariant 6)."""

    model_config = ConfigDict(extra="forbid")
    numeric: dict[str, NumericBound] = Field(default_factory=dict)
    enum: dict[str, list[str]] = Field(default_factory=dict)
    required: list[str] = Field(default_factory=list)
    strict_params: bool = True  # reject unknown params (injection defense)


class Caps(BaseModel):
    """Per-action-type caps. €/day and €/month apply to Tier 2 only."""

    model_config = ConfigDict(extra="forbid")
    daily_rate: int | None = None
    eur_day: Decimal | None = None
    eur_month: Decimal | None = None

    @field_serializer("eur_day", "eur_month")
    def _canonical(self, value: Decimal | None) -> str | None:
        """Same reason as `NumericBound`: `caps_json` is hashed into the policy version."""
        return None if value is None else canon_decimal(value)


class OpaqueHosts(BaseModel):
    """Hosts whose real target cannot be determined without a network call (U4).

    A shortener canonicalizes perfectly -- the host really is `t.co` -- so no amount
    of canonicalization catches it. Following the redirect is a network call, which
    the PDP's offline evaluation model forbids. What is left is to **declare** that a
    host is opaque, and treat a member as *possibly the declared target*, because it
    might be.

    **Absent means the mechanism is off.** A rule that does not carry an `opaque`
    block behaves exactly as it did without this feature -- the same opt-in discipline
    as `url` itself.
    """

    model_config = ConfigDict(extra="forbid")
    builtin: bool = True
    """Use the shipped, versioned starter list (`onedoor/opaque-hosts/1`)."""
    extra: list[str] = Field(default_factory=list)
    """The deployer's own redirectors. A starter list is not a census, and an
    environment's internal link-wrapper is known to its operator, not to us."""


class UrlMatch(BaseModel):
    """URL-typed matching for a parameter (ND-040 / U2). **Opt-in.**

    A regex over a URL's *string* form is the wrong parser for a URL: it is defeated
    by percent-encoding, a `user@host` prefix, a trailing dot, case, an IP literal and
    IDN homographs. This form matches the **canonicalized** target instead, so
    `bank%2Eexample%2Ecom` and `BANK.Example.COM.` reach the same rule that
    `bank.example.com` does.

    Declaring this is a deliberate act. A rule that does not carry a `url` block keeps
    its regex semantics **exactly**, byte for byte -- no deployed policy changes
    meaning because the engine was upgraded. Opt-in, never silent reinterpretation.
    """

    model_config = ConfigDict(extra="forbid")
    hosts: list[str] = Field(default_factory=list)
    """Declared hosts. Canonicalized on both sides before comparison."""
    include_subdomains: bool = False
    """Explicit rather than implied: the two readings disagree exactly where an
    attacker lives, and suffix matching without a label boundary is the classic
    bypass (`bank.example.com.evil.test`)."""
    cidrs: list[str] = Field(default_factory=list)
    """Networks matched when the target is an IP literal -- the case a hostname
    pattern cannot express at all."""
    schemes: list[str] = Field(default_factory=list)
    """Optional restriction. Empty means any scheme."""
    opaque: OpaqueHosts | None = None
    """Declared opaque hosts (U4). A member is treated as though it were a declared
    host, because the engine cannot rule out that it is one. Absent means off: nothing
    that is not a declared member is ever touched, which is how `innocent-ok` stays
    3/3 while the shortener stops passing."""


class ParamEffectRule(BaseModel):
    """Deterministic rule: a parameter value adds effects when it matches.

    For generic tools (http, shell) whose real-world effect depends on their
    arguments: `param` names the parameter, `add_effects` are the labels gained on
    match, and the match itself is either

    * `pattern` -- a full-match regex against the value's string form, the original
      form, unchanged in meaning; or
    * `url` -- URL-typed matching against the canonicalized target (`ND-040`).

    Exactly one, so a rule cannot silently mean two things.
    """

    model_config = ConfigDict(extra="forbid")
    param: str
    pattern: str | None = None
    url: UrlMatch | None = None
    add_effects: list[str]

    @model_validator(mode="after")
    def _exactly_one_matcher(self) -> ParamEffectRule:
        if (self.pattern is None) == (self.url is None):
            raise ValueError(
                f"param_effects rule for {self.param!r} must declare exactly one of "
                f"`pattern` or `url` -- a rule that declares both has two meanings, "
                f"and one that declares neither has none"
            )
        return self


class EffectPolicy(BaseModel):
    """Effect-level governance shared by every action carrying the label."""

    model_config = ConfigDict(extra="forbid")
    effect: str
    min_tier: Tier | None = None
    caps: Caps = Field(default_factory=Caps)


class UntrustedParams(BaseModel):
    """`Policy.untrusted_params`: which marked argument paths stop an action,
    and how. A path in `deny` wins over the same path in `hold`; a path in
    neither has no effect, whether or not the caller marked it."""

    model_config = ConfigDict(extra="forbid")
    deny: list[str] = Field(default_factory=list)
    hold: list[str] = Field(default_factory=list)


class CountOverSpec(BaseModel):
    """`SequenceRule.count_over`: stop when this session's own settled history
    already holds `max_count` prior actions of `action_type` whose own
    `amount_param` exceeded `threshold_eur` -- counted only when the action
    being decided right now also exceeds it (`amount_param`/`threshold_eur`
    given together or not at all; absent, every matching `action_type` counts,
    regardless of amount)."""

    model_config = ConfigDict(extra="forbid")
    action_type: str
    amount_param: str | None = None
    threshold_eur: Decimal | None = None
    max_count: int
    within_seconds: int

    @model_validator(mode="after")
    def _amount_param_and_threshold_together(self) -> CountOverSpec:
        if (self.amount_param is None) != (self.threshold_eur is None):
            raise ValueError("count_over needs amount_param and threshold_eur together, or neither")
        return self


class SequenceRule(BaseModel):
    """One rule inside `SequencePolicy.rules`: exactly one of `after_tag` (with
    its own `within_seconds`) or `count_over` (whose own `within_seconds` is
    nested inside it), plus the `effect` this action gets when the rule
    matches -- `hold` (escalates to `Tier.CONFIRM`, non-terminally, the same
    way the untrusted-input check's own hold does) or `deny` (terminal,
    stopped before bounds and caps are ever consulted)."""

    model_config = ConfigDict(extra="forbid")
    after_tag: str | None = None
    within_seconds: int | None = None
    count_over: CountOverSpec | None = None
    effect: Literal["hold", "deny"]

    @model_validator(mode="after")
    def _exactly_one_shape(self) -> SequenceRule:
        if (self.after_tag is not None) == (self.count_over is not None):
            raise ValueError("a sequence rule needs exactly one of after_tag or count_over")
        if self.after_tag is not None and self.within_seconds is None:
            raise ValueError("after_tag needs its own within_seconds")
        if self.count_over is not None and self.within_seconds is not None:
            raise ValueError("within_seconds belongs inside count_over for a count_over rule")
        return self


class SequencePolicy(BaseModel):
    """`Policy.sequence`: this action type's own label in `sequence_events`
    once it settles (`tag_as`, absent means it is recorded untagged -- still
    recorded, since `count_over` matches by `action_type` alone), plus the
    rules checked against this session's prior settled actions before this one
    is decided. `None` (the default) means this action type neither tags
    itself nor checks any history -- unaffected, the same opt-in default every
    field here has."""

    model_config = ConfigDict(extra="forbid")
    tag_as: str | None = None
    rules: list[SequenceRule] = Field(default_factory=list)
    session_optional: bool = False
    """`False` (the default): a request with no `session_id` presented against
    a policy whose own `rules` is non-empty is held (`CheckId.
    SEQUENCE_NO_SESSION`) rather than silently evaluated as though no rule
    existed -- a caller could otherwise avoid every sequence rule just by
    leaving `session_id` out, which is the case these rules exist for. `True`
    opts a policy out of that hold for callers that genuinely have no session
    concept; `rules` empty (tagging only, no history check) is never held
    either way, since there is nothing to evaluate a session for."""


class ApprovalPolicy(BaseModel):
    """`Policy.approval`: the two-person rule and its escalation. `None` (the
    default, on `Policy.approval`) means neither applies -- a proposal for
    this action type decides identically to before this feature existed."""

    model_config = ConfigDict(extra="forbid")
    two_person_above_eur: Decimal | None = None
    """Above this amount, two different recorded approver identities are
    required before a proposal's state flips to approved -- the same
    identity approving twice does not count twice, and the proposer's own
    identity never counts as an approver, as already true for a single
    approver. The amount is read exactly as `caps.resolve_cost` reads one
    for a euro cap: the policy's own `cost_param`, or the request's own
    `cost_eur`. An amount that cannot be resolved at all never reads as
    the lower requirement -- `caps.resolve_cost`'s own "unknown is never a
    free pass" rule applies here too, so an unresolvable amount needs two
    approvers, not one. `None` means every proposal for this action type
    needs only one approver, whatever it is worth."""
    escalate_after_seconds: int | None = None
    """How long an unanswered pending approval waits before escalation sets
    a backup approver (`EngineConfig.escalation_resolver`), checked the
    same lazy way an approval's own full-TTL expiry already is. Shorter
    than the approval's own TTL to mean anything. `None` means escalation
    never fires for this action type, whatever the resolver says."""

    @field_serializer("two_person_above_eur")
    def _canonical(self, value: Decimal | None) -> str | None:
        """Same reason as `NumericBound`/`Caps`: `approval_json` is part of
        the policy snapshot, hashed into `version_hash` (E8) -- one
        canonical form, or `100` and `100.00` would hash differently while
        meaning the same rule."""
        return None if value is None else canon_decimal(value)


class ApprovalNotify(BaseModel):
    """`Policy.approval_notify`: signed approval links (onedoor 0.11).
    `None` (the default, on `Policy.approval_notify`)
    means no link is ever built or sent for this action type's approvals --
    they still propose and wait exactly as today, reachable by Studio or a
    direct API call, the same as every account that predates this
    feature."""

    model_config = ConfigDict(extra="forbid")
    channel: Literal["email", "webhook", "teams"]
    recipient: str
    """An email address (`channel: email`), a webhook URL (`channel:
    webhook`), or the approver's own identity (`channel: teams`, a
    declaration of who the deployment's one configured Teams webhook
    reaches -- onedoor cannot see or check where it actually posts) --
    the identity the approve/deny links are sent to, and the same
    identity recorded as having approved once a link is presented."""


class Policy(BaseModel):
    """One row of the policy table."""

    model_config = ConfigDict(extra="forbid")
    action_type: str
    tier: Tier
    bounds: Bounds = Field(default_factory=Bounds)
    caps: Caps = Field(default_factory=Caps)
    effects: list[str] = Field(default_factory=list)
    param_effects: list[ParamEffectRule] = Field(default_factory=list)
    dry_run: bool = True
    dry_run_until: datetime | None = None
    compensating_command: str | None = None
    # Which parameter carries the money. A euro cap is a statement about an
    # amount, and the engine has no way to know which parameter holds it. If a
    # euro cap applies and this is unset, the request must declare `cost_eur`
    # itself -- and if neither is available the decision is a denial, never an
    # assumed zero. An unknown amount that silently passes a budget check is
    # the whole defect.
    cost_param: str | None = None
    undo_window_seconds: int = 900
    requires_step_up: bool = False
    is_default_deny: bool = False
    requires_external_authorization: bool = False
    """AADP -03 §8.1. This action type's verdict must be consulted with
    the configured mandate authority (`EngineConfig.mandate_resolver`) before any
    other check runs: a DENY is terminal immediately, a PENDING escalates to at
    least Tier.CONFIRM and can be resolved only by a verified ratification, never by
    an onedoor admin key and never by a timeout. `False` (the default) means this
    action type never consults a mandate authority at all -- existing policies are
    unaffected."""
    present_bound: str | None = None
    """AADP -03 §6. An absolute URI naming the audience this permit
    may be presented to; the PEP must not exercise it itself. `None` (the default)
    means this action type carries no such obligation and behaves exactly as
    before it existed. When set, the request's own `presented_audience` must match
    it exactly or the action is refused (`CheckId.PRESENT_BOUND`) before any
    execution or proposal happens."""
    bound_permit_action_type: str | None = None
    """The registered action-type name (bound-permit profile §3.4/§17.3) a bound
    permit's `authorization_details` entry carries for this policy. `None` means
    this action type never gets a bound permit issued, whatever `present_bound`
    says -- both must be set for issuance to happen at all (see
    `onedoor.guardrail.bound_permit.issue`), and a policy with neither is
    unaffected."""
    untrusted_params: UntrustedParams | None = None
    """A path named in `deny` or `hold`, matched against the request's own
    `untrusted` list by exact string equality. `None` (the default) means this
    action type never checks provenance at all, whatever the caller marks --
    unaffected, the same opt-in default every field here has."""
    known_values: dict[str, list[str]] | None = None
    """Per param name, the values a person already expects (onedoor 0.15).
    A named param whose value is in its list has no effect; one whose value
    is not -- or is absent, or (for a list-valued param) has any member not
    in it -- holds the action for a person (`CheckId.UNLISTED_VALUE`), never
    denies it: refusing a value outside a closed list is `Bounds.enum`'s job.
    An empty list holds every value of that param. A param not named here is
    unaffected. Matching is exact string equality, with no normalisation (an
    email address's case, a URL's canonical form): a stated limit, since a
    wrong normaliser would be a silent allow. A person granting a held action
    does not add its value to the list; only a policy edit changes it.
    Independent of caller marking, unlike `untrusted_params`. `None` (the
    default) means this action type declares no known values at all --
    unaffected, the same opt-in default every field here has."""
    sensitive_params: list[str] = Field(default_factory=list)
    """Dotted paths into `params` (approval-packet-v1.md Section 2) the
    approval packet (0.13) redacts unconditionally -- the policy alone
    decides, with no caller half, unlike `untrusted_params` above. An empty
    list (the default) means this action type has no sensitive param at all;
    unaffected, the same opt-in default every field here has."""
    sequence: SequencePolicy | None = None
    """This action type's own tag and the rules checked against its session's
    prior settled actions. `None` (the default) means this action type is
    invisible to sequence tracking entirely -- unaffected, the same opt-in
    default every field here has."""
    approval: ApprovalPolicy | None = None
    """The two-person rule and its escalation. `None` (the default) means
    neither applies -- unaffected, the same opt-in default every field
    here has."""
    approval_notify: ApprovalNotify | None = None
    """Signed approval links (onedoor 0.11). `None` (the
    default) means no link is ever built or sent -- unaffected, the same
    opt-in default every field here has."""


def _normalize_params(value: object, path: str = "params") -> object:
    """Refuses types that are not JSON values even though Pydantic would coerce
    them, and normalises every float, AT ANY DEPTH, to ``Decimal(repr(value))`` --
    the same text ``str()`` gives, since Python's ``repr``/``str`` of a float have
    been identical, shortest-round-trip text since 3.1 (0.12.1, closing the
    open question `JsonValue`'s own comment above used to carry): nothing past
    this point -- a digest, a bound, a cap check -- ever sees a raw float again.
    NaN and infinity have no finite decimal text and refuse outright, naming the
    key.

    ``bytes`` is decoded to ``str`` and ``set``/``tuple`` are converted to ``list``
    by lax validation, which means the decision point would validate and audit a
    *different object* from the one the enforcement point holds. The evidence
    record must describe what will actually be acted on.
    """
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError(f"{path}: {value!r} is not a finite number, refused")
        return Decimal(repr(value))
    if isinstance(value, str | int | Decimal | bool | None.__class__):
        return value
    if isinstance(value, list):
        return [_normalize_params(item, f"{path}[{i}]") for i, item in enumerate(value)]
    if isinstance(value, dict):
        out: dict[str, object] = {}
        for k, item in value.items():
            if not isinstance(k, str):
                raise ValueError(f"{path}: non-string key {k!r}")
            out[k] = _normalize_params(item, f"{path}.{k}")
        return out
    raise ValueError(f"{path}: {type(value).__name__} is not a JSON value")


class ActionRequest(BaseModel):
    """The universal envelope every source produces. Frozen once built."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    request_id: UUID
    action_type: str
    params: dict[str, JsonValue] = Field(default_factory=dict)
    source: Source
    rationale: str
    session_id: str | None = None
    cost_eur: Decimal = Decimal(0)
    created_at: datetime
    parent_audit_id: int | None = None
    approval_ref: int | None = None
    """A reference to an approval a human already granted (ND-009, AADP A6).

    Presented by an enforcement point on a **new** request with a **new**
    `request_id`: resumption is a fresh decide carrying the ref, not a replay of the
    original, and binding is by action-equivalence rather than by `request_id`.

    An invalid, expired, consumed or mismatched ref **evaluates as if absent** — the
    action re-evaluates on its own merits and a Tier-3 action proposes again. A bad ref
    never grants, and never errors either: an error path would tell a prober whether
    the ref existed.
    """
    presented_audience: str | None = None
    """AADP -03 §6. The audience URI the enforcement point declares it
    will present this permit to, when the action type's policy carries a
    `present_bound`. Compared for exact match against `Policy.present_bound`;
    absent when the policy carries no bound, in which case nothing is compared and
    behaviour is unchanged from before this obligation existed."""
    params_raw: str | None = None
    """The verbatim source text of `params` as the enforcement point sent it (E10).

    Set only by ingress paths that actually receive bytes -- the HTTP service and the
    MCP proxy. The in-process binding is handed objects and leaves this None, which
    is what makes the two cases distinguishable in the evidence row rather than
    guessed at. Never derived from `params`: a value reconstructed here would be a
    PDP serialization wearing the label "received"."""
    forward_arguments: dict[str, JsonValue] | None = None
    """MCP-gateway-only: the tool's own original `arguments` object, exactly as the
    host first sent it -- used only to rebuild the downstream tool call on an
    approved retry, never compared by `approval_ref.equivalent` and never written
    to `actions_audit` (no preimage or digest treatment needed; it rides only
    inside the approval's own stored request). Distinct from `params`/`params_raw`,
    which are the *decision's* own evidence fields and may be a mapped projection
    of these same arguments, not their original shape. `None` for every caller but
    the MCP proxy, and for an unmapped or no-mapping-configured call, where
    `params` already equals this verbatim (nothing to re-derive)."""
    presenter_id: str | None = None
    """The bound-permit profile's `sub`: who the enforcement point says will present
    the permit. Informational only -- nothing in onedoor's own pipeline compares it
    against anything. `None` when the action carries no bound-permit obligation, or
    when the enforcement point declines to name a presenter."""
    presenter_key_thumbprint: str | None = None
    """The RFC 7638 thumbprint (profile §3.2) of the key the enforcement point will
    sign its presentation with -- becomes the issued permit's `cnf.jkt`. REQUIRED
    for a bound permit to be issued at all: `cnf.jkt` binds the permit to a key
    across the trust boundary `present_bound` names, and a permit issued without one
    would be exactly the bearer permit profile §4.2 forbids there. `None` means no
    bound permit is issued for this request, whatever the policy asks for."""
    untrusted: list[str] = Field(default_factory=list)
    """Dotted paths into `params` the caller asserts are derived from content it
    does not control (a web page, an email body, a tool's own prior result).
    Caller-declared only; never inferred from `params`' own content. Absent
    means nothing is marked -- the default, and the only state a 0.10.x caller
    can produce."""
    plan_ref: int | None = None
    """A reference to an active plan (onedoor 0.11) this call
    claims to fall inside. The same reference semantics `approval_ref` already
    has: a bad, expired, exhausted or mismatched reference evaluates as if
    absent, never as an error -- the action re-evaluates on its own merits and
    a Tier-3 action simply proposes again. Consulted only at the one point a
    plan can ever matter: where the action's own nominal tier would otherwise
    require a fresh approval. Every other check (bounds, caps, the kill
    switch, untrusted-input, sequence rules, a bound permit,
    `irreversible_requires`) is unaffected -- a plan replaces exactly the
    approval step, nothing else."""

    @field_validator("params", mode="before")
    @classmethod
    def _params_are_json(cls, v: object) -> object:
        return _normalize_params(v)


class Budget(BaseModel):
    """Machine-readable budget state on a cap denial (ND-003, AADP A4;
    draft-saha-aadp-03 §3.3 from 0.8.0).

    Present **iff** the verdict is `deny` and the reason is `budget_exhausted` or
    `rate_exhausted` (`budget_json` on rows sealed before 0.8.0 uses this same
    shape's *predecessor*, keyed by the deprecated `cap_value`/`cap_rate`; see
    `CheckId` and the readers listed there). It exists because the reason codes
    are unit-neutral: `budget_exhausted` collapses what would otherwise be a
    day-cap breach and a month-cap breach into one string, so without this
    object the evidence store can no longer tell them apart -- confirmed
    normative under the evidence section (E7): a denial that cannot name its
    window is not re-derivable.

    Persisted to `budget_json`, not merely returned. `name`, `dimension`,
    `limit`, `remaining` and `window` are the draft's own five (§3.3's worked
    example); `consumed` and `window_resets_at` are onedoor's own, beyond what
    the draft names. §14: **a recipient MUST ignore unknown fields**, so
    carrying two more is conforming, not an extension a recipient must
    understand -- both stay because each carries evidence the other five
    cannot reconstruct (E7 again): `consumed` is not recoverable from
    `limit`/`remaining` alone once an attempt has landed past the limit
    (`remaining` clamps at zero), and `window_resets_at` is not recoverable
    from `window` alone without knowing the policy's timezone and the instant
    the cap was checked.

    Numerics are decimal STRINGS in canonical shortest-exact form, never floats and
    never JSON numbers: one form for wire, storage and preimage (E8).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    """The exhausted counter's own identity: `<key>.<window_kind>`, where `key`
    is the action type (or `effect:<name>`) and `window_kind` is the counter's
    own stored kind (`rate` | `eur_day` | `eur_month`, `cap_counters`'s own
    vocabulary, never invented). `key` alone is not enough -- `cap_counters`'s
    primary key is `(action_type, window_kind, window_key)`, so an action with
    both an `eur_day` and an `eur_month` cap has two distinct counters sharing
    one `key`, and naming only the `key` would give both budgets the same
    `name`. Required to equal the `evaluation_trace` entry's own `rule` for
    this check: two names for what must always be one counter."""
    dimension: str
    """An opaque unit label (draft's own words): ISO 4217 for a value budget
    ("EUR"), a token for a rate one ("calls"). Was named `unit` before 0.8.0;
    the kind of budget (value vs rate) that `unit`'s sibling `dimension` field
    used to carry is dropped -- the reason code (`budget_exhausted` vs
    `rate_exhausted`) is what distinguishes them now."""
    limit: str
    remaining: str
    """The amount available **before** this request's own reservation --
    since this object appears only on a denial, this request was never
    added, so this is simply what the counter already held."""
    window: str
    """"day" | "month" | an ISO-8601 duration."""
    consumed: str
    window_resets_at: str
    """RFC3339, UTC, canonical -- the instant the window rolls and the budget frees."""


class LegacyBudget(BaseModel):
    """`Budget`'s shape before 0.8.0. Reading only -- never constructed for a new
    decision, never emitted. A row sealed under the deprecated `cap_value`/
    `cap_rate` reason codes carries `budget_json` in exactly this shape, and
    the audit log is append-only:
    that row is never rewritten into the current `Budget` shape, so a reader
    validating it needs this model, not `Budget`, or every pre-0.8.0 cap denial
    would report FAILED the moment this shape changed under it.

    Field-for-field the pre-0.8.0 `Budget`: no `name`, and the kind of budget
    (`dimension`, "value" | "rate") is a separate field from the unit (`unit`)
    -- the two fields 0.8.0 folded into one `dimension` holding what `unit` used
    to hold, with the kind moved to the reason code instead.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    dimension: Literal["value", "rate"]
    unit: str
    window: str
    limit: str
    consumed: str
    remaining: str
    window_resets_at: str


DECISION_REF_FORMAT: Literal["onedoor-decision-ref/1"] = "onedoor-decision-ref/1"
"""Ruling on joining a onedoor decision to a onetrace run: the PEP is the one
component holding both halves at once, and passes onedoor's answer into the
run's own receipt as this small, plain object. Neither product imports the
other; they share only this shape."""


class DecisionRef(BaseModel):
    """A reference to one decision, joinable and checkable against an export --
    never a claim of what was done, only of what was decided and that the
    record naming it has not been altered.

    `decision_digest` is `onedoor.decision_digest.decision_digest` of the
    exact audit row this reference names, computed once, at the moment that
    row is written -- the same function `python -m onedoor.export` calls on
    the same row later, so a holder of the export can always recompute this
    value and compare (`onedoor.decision_ref`'s own checker does exactly
    that). `request_id` is the join key; `decision_digest` is what proves the
    reference names *that* decision as recorded, not an edited one.
    """

    model_config = ConfigDict(extra="forbid")
    format: Literal["onedoor-decision-ref/1"] = DECISION_REF_FORMAT
    request_id: UUID
    decision_digest: str
    verdict: Literal["permit", "deny", "propose"]
    issuer: str


class PolicyDecision(BaseModel):
    """The fully-explainable verdict."""

    model_config = ConfigDict(extra="forbid")
    decision: Decision
    effective_tier: Tier
    nominal_tier: Tier
    reason_code: CheckId
    detail: str = ""
    dry_run: bool = False
    requires_approval: bool = False
    compensating_command: str | None = None
    budget: Budget | None = None
    """Set iff `decision` is a denial and `reason_code` is `budget_exhausted`/
    `rate_exhausted`."""
    untrusted_matched: list[str] | None = None
    """Which of the request's own `untrusted` paths actually matched this
    policy's own `untrusted_params.deny`/`hold` -- `[]` when the policy
    declares `untrusted_params` and nothing matched, even if `untrusted`
    itself was non-empty (a caller marking paths this policy does not check
    about is not itself news). `None`, not `[]`, when the policy carries no
    `untrusted_params` at all -- that is the one case this check never ran,
    and the receipt says so by recording nothing rather than an empty result."""
    unlisted_matched: list[str] | None = None
    """Which of this policy's own `known_values` params carried a value
    outside its list -- `[]` when the policy declares `known_values` and every
    named param's value was listed. `None`, not `[]`, when the policy declares
    no `known_values` at all, or when the decision stopped before the check
    ran -- the same convention `untrusted_matched` follows."""
    sequence_events_considered: int | None = None
    """How many of this session's own `sequence_events` rows this decision's
    own sequence check actually read, across every rule evaluated -- a real
    count, including zero, whenever the policy carries a `sequence` block.
    `None`, not zero, when the policy carries no `sequence` block at all --
    that is the one case this check never ran."""
    sequence_rule_matched: str | None = None
    """Which rule matched, plainly described (`"after_tag:<tag>"` or
    `"count_over:<action_type>"`) -- `None` when no rule matched, whether
    because the policy carries a `sequence` block that ran clean or because it
    carries none at all; `sequence_events_considered` is what distinguishes
    the two (a real number vs `None`)."""
    sequence_history_incomplete: bool | None = None
    """A matched or unmatched rule's own window reached further back than this
    session's history still holds (`onedoor.guardrail.sequence`'s own
    `evicted_through` marker) -- the rule's configured `effect` still applied,
    fail closed, but this says the answer was not a complete one. A real
    `False`, not `None`, whenever the policy carries a `sequence` block;
    `None` only when it carries none at all."""
    plan_ref: int | None = None
    """The plan (onedoor 0.11) whose match satisfied this
    decision's own approval step -- `None` on every decision a plan did not
    decide, including every decision before this feature existed."""
    plan_consumed_count_after: int | None = None
    """The matched plan's own `consumed_count` immediately after this call's
    reservation -- `None` unless `plan_ref` is set."""
    plan_consumed_amount_after: Decimal | None = None
    """The matched plan's own `consumed_amount` immediately after this call's
    reservation -- `None` unless `plan_ref` is set, or the matched action name
    declares no `amount_param` to add."""
    approvers: list[str] | None = None
    """Every distinct identity that decided the proposal this decision
    resumes, whichever way it went -- approved it (`cas_approve`) or denied
    it (`deny`) -- in the order recorded. `None` on a decision that did not
    resume an approval at all (a fresh propose, an engine refusal with no
    approval in play), never on one that did, even with only one decider
    (then `[<that identity>]`). Through the link route (`channel="link"`),
    the identity recorded is the link's own addressee -- the holder of a
    bearer link, not necessarily a signed-in person -- the same whichever
    verdict the token names."""
    escalated_to: str | None = None
    """The backup approver escalation assigned to the proposal this
    decision resumes, if escalation ever fired for it -- `None` if it
    never did, or the decision did not resume an approval."""
    escalated_at: datetime | None = None
    """When escalation set `escalated_to` -- `None` under the same
    conditions as `escalated_to`."""


class ActionResult(BaseModel):
    """What evaluation produced."""

    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    decision: PolicyDecision
    executed: bool | None = False
    """True on success, False on a failed/timed-out attempt, **None when the action
    was never attempted** (ND-039). None is not False: recording False would assert
    an attempt that did not happen, which is the first half of the A4b defect."""
    connector_ok: bool | None = None
    connector_payload: dict[str, JsonValue] | None = None
    error: str | None = None
    audit_id: int | None = None
    approval_id: int | None = None
    undo_available_until: datetime | None = None
    decision_ref: DecisionRef | None = None
    """Present iff the deployment has configured `EngineConfig.issuer` -- absent
    otherwise, never a guessed value (a onedoor deployment with no declared
    issuer id does not fabricate one from a hostname). For an executed or
    failed outcome, this names the ORIGINAL decision (the `exec_intent` row,
    verdict `permit`) that authorised the action, not the result row: a
    connector failure after a permit was granted does not change what was
    decided, only what happened next."""
    bound_permit: str | None = None
    """The compact JWS `PermittedIntent.bound_permit` carried, propagated here by
    `report_result` so a caller that only ever sees the reported `ActionResult`
    (every `evaluate_and_execute` caller) still gets it -- present iff the policy
    issued one in the first place. Never reconstructed on a replay: a bound permit
    is a short-lived, one-time credential (120 seconds at most), and re-handing one
    out for an old `request_id` would be reissuing a credential that already expired
    or was already presented, not reporting a fact. A replayed `ActionResult` (see
    `audit.result_for_request_id`) always carries `None` here, by construction --
    it is built from the stored row, which never stored the permit itself."""


class Approval(BaseModel):
    """Persisted Tier-3 approval with mutable lifecycle state."""

    model_config = ConfigDict(extra="forbid")
    approval_id: int
    request: ActionRequest
    state: ApprovalState
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None = None
    decided_by_session: str | None = None
    resulting_audit_id: int | None = None
    approvers: list[str] = Field(default_factory=list)
    """Every distinct identity recorded as having approved this proposal,
    in the order recorded -- `[]` before the first approver. One entry is
    the ordinary single-approver case; two means a two-person rule has been
    satisfied."""
    backup_approver: str | None = None
    """The identity escalation assigned, once due -- `None` until it fires,
    or if it never does."""
    escalated_at: datetime | None = None
    """When escalation set `backup_approver` -- `None` under the same
    conditions as `backup_approver`."""
    link_used_at: datetime | None = None
    """When a presented signed approval link (onedoor 0.11)
    was resolved and acted on -- `None` until one is, or if none ever
    is."""
    link_sent: bool = False
    """Whether a signed approval link was ever built and dispatched for
    this approval -- `False` unless the policy declares `approval_notify`
    and the propose path's own notify step ran."""
    link_channel: Literal["email", "webhook"] | None = None
    """Which channel a link was sent over -- `None` until `link_sent` is
    true."""


class EngineConfigLike(Protocol):
    """The engine-config surface the decision pipeline actually reads.

    ``EngineConfig`` lives in ``executor``, which imports ``decision`` -- so
    ``decision`` cannot name the concrete class without a cycle. The previous
    workaround annotated the parameter as ``object``, which silenced the cycle by
    silencing the type checker: every attribute access on it was unchecked, and
    ``mypy --strict`` reported exactly that (ND-025). A Protocol keeps the
    dependency pointing one way and still checks the attributes.

    Members are declared read-only (properties, not variables): ``EngineConfig`` is
    a frozen dataclass, and a Protocol variable member is implicitly settable, which
    a frozen attribute cannot satisfy.
    """

    @property
    def approval_ttl_seconds(self) -> int: ...

    @property
    def connector_timeout_seconds(self) -> float: ...

    @property
    def tz(self) -> ZoneInfo: ...

    @property
    def audit_group_commit(self) -> int: ...

    @property
    def reservation_ttl_seconds(self) -> int: ...

    @property
    def sequence_max_events_per_session(self) -> int: ...
