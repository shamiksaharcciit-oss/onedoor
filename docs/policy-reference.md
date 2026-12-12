# Policy reference

**Superseded in place:** the prior text said
`compensating_command` "must name another registered action type." Nothing in
the loader or the engine checks that — the field is stored and never resolved
against the policy set. The corrected field note is below; the whole-file
digest of the version this replaces is recorded so the correction is
checkable rather than narrated, the same discipline `studio-constitution.md`
uses for its origin pin:

```
sha256(policy-reference.md, prior) = fa0dca42416792c9e45814d80114797add62a9b4a57a01a3fc36620ca6aa0da0
```

The missing check itself is **not built here** — this correction only brings
the doc into line with what the code already does.

Policies are data, not code: a YAML file loaded at startup (and re-loadable).
Numeric limits, tiers, undo windows — all live here. Unknown action types are
not configurable: they are denied, with reason `default_deny`, by design.

## Full schema

```yaml
policies:
  - action_type: payments.transfer   # exact match against ActionRequest.action_type
    tier: 3                          # 0 observe | 1 auto | 2 auto-capped | 3 confirm
    dry_run: true                    # default true: new action types rehearse first
    dry_run_until: 2026-09-01T00:00:00Z   # optional: rehearse until this instant
    compensating_command: payments.reverse # REQUIRED for tiers 1 and 2 (loader refuses otherwise)
    undo_window_seconds: 900         # undo availability after execution (tier 1)
    requires_step_up: false          # seam for a second factor on approval
    bounds:
      numeric:
        amount_eur: { min: 0.01, max: 500 }
      enum:
        currency: [EUR]
      required: [payee, amount_eur]
      strict_params: true            # reject params not named above (injection defense)
    known_values:                    # optional (0.15): an unlisted value is held, not denied
      payee: [IBAN-DE01, IBAN-DE02]  # exact match; [] holds every value
    caps:
      daily_rate: 20                 # max executions per local day
      eur_day: "50.00"               # tier-2 cumulative budget per day
      eur_month: "500.00"            # tier-2 cumulative budget per month
```

## Field notes

- **tier** — per action type, not per agent. Tier 0 actions are audited reads
  and never reach connectors. Tier 2 uses `cost_eur` on the request against
  the euro caps.
- **dry_run / dry_run_until** — a dry-run is resolved *before* caps: a
  rehearsal never spends budget. Standard practice: every new action type
  ships in dry-run for two weeks. **The two fields are ORed**: `dry_run: true`
  rehearses indefinitely and a `dry_run_until` date will never switch it live.
  To rehearse until a date and then go live, set `dry_run: false` and give the
  date. **An approval does not end a rehearsal.** A Tier-3 action in dry-run
  still creates a real approval request, but approving it rehearses: the resumed
  decision is `dry_run`, no connector runs, no budget is reserved, and the
  approval is used up. To have approved actions execute, set `dry_run: false`.
- **compensating_command** — the reversibility rule. A non-empty value is
  required for tiers 1 and 2. **`load_file` — the batch loader run at boot —
  refuses a policy whose compensating_command names no action type anywhere
  in the table or the same file**, naming the policy, the undeclared target,
  and the remedy (declare a policy for it, in this file or already loaded).
  A direct `upsert` call — one policy, no view of the rest of the policy set
  — does **not** check this: it has no way to know what else exists, so it
  cannot reject a policy for a fact nobody gave it the means to see. At
  decision time, if a reversal target somehow still does not exist (only
  reachable by loading through `upsert` directly, bypassing `load_file`), an
  actual undo attempt is denied exactly like any other unregistered action
  type — `default_deny` — with nothing in that denial pointing at the real
  cause being a dangling reversal rather than an ordinary unknown action.
  The undo itself is submitted through the same pipeline a real reversal
  always runs through, linked to its parent in the audit log.
  **Every auto-executing tier needs a non-empty value** — tier 1 and tier 2
  alike, since a budget does not make an irreversible action safe to
  automate. An empty or absent value fails at load; an auto action that
  loses its reversal demotes to Tier 3 at runtime.
- **bounds** — validated for *every* tier before proposals are created, so
  approvers only ever see sane requests. `strict_params: true` rejects any
  parameter not mentioned in `numeric`/`enum`/`required`.
- **caps** — `daily_rate` counts executions (reserved at decide time,
  race-free); the euro caps apply to Tier 2 and are reserved the same way.
- **cost_param** — which parameter carries the money. **Any action with a euro
  cap needs one** (or a caller that sets `cost_eur` on the request itself).
  The engine cannot guess which parameter is the amount, and an amount it
  cannot resolve is a denial with reason `cost_unknown`, never an assumed zero.
  Until v0.3.3 an unresolved amount was read as zero, which made every euro cap
  inert for callers that did not set `cost_eur` by hand -- including the
  LangGraph tool wrapper in `examples/`. The parameter must also appear under
  `bounds.required`, since a parameter that may be absent is not a source of
  truth for money.
- **requires_step_up** — recorded on the policy today; enforcement of a
  second factor at approval time is a v0.4 item.

## Effects — aliasing-resistant governance

Policy binds to action *names*, but the same real-world effect is reachable
through many tools (`send_payment` vs a generic `http_request` to the bank).
Effects give the engine a second, name-independent binding:

```yaml
effects:                       # top-level: effect-level governance
  money.egress:
    min_tier: 3                # tier floor: any action carrying this label
                               # is at least propose-and-confirm
    caps:
      daily_rate: 20           # ONE budget shared by every carrier

policies:
  - action_type: billing.charge
    tier: 1
    compensating_command: billing.refund
    effects: [money.egress]    # declared label

  - action_type: net.http      # generic tool: effect depends on params
    tier: 1
    compensating_command: onedoor.noop
    param_effects:             # deterministic rules, no model calls
      - param: cmd             # a regex, matched on the value's string form
        pattern: ".*(bank|pay)\\.example\\.com.*"
        add_effects: [money.egress]
      - param: url             # OR a URL rule, matched on the canonical target
        add_effects: [money.egress]
        url:
          hosts: [bank.example.com, pay.example.com]
          include_subdomains: false
          cidrs: [203.0.113.0/24]
          schemes: [https]
          opaque: {builtin: true, extra: [go.mycorp.example]}
```

Semantics: an action's effects are its declared labels plus every
`param_effects` match. Effect caps are reserved in the same transaction as action
caps — all or nothing, race-free, shared across every carrier. Tier floors escalate
with reason `effect_floor`.

A rule declares **exactly one** matcher, so it cannot mean two things:

- **`pattern`** — a full-match regex on the parameter's string form. The original
  form, unchanged in meaning. It is the right shape for a shell command and the wrong
  parser for a URL.
- **`url`** — matching on the **canonicalized** target, so `bank%2Eexample%2Ecom`,
  `BANK.Example.COM.` and `bank.example.com:443` all reach the rule that
  `bank.example.com` does, while `bank.example.com@evil.test` and
  `bank.example.com.evil.test` do not. `include_subdomains` is explicit rather than
  implied, because the two readings disagree exactly where an attacker lives. `cidrs`
  matches IP-literal targets, which a hostname pattern cannot express at all. A target
  the canonicalizer cannot interpret is **denied** with reason `malformed` — a parse
  differential is a denial, never a bypass — and the audit row records
  `malformed_kind` and `canon_schema` so the failure is attributable.
- **`url.opaque`** — hosts whose real target cannot be known without a network call
  (shorteners, redirectors). **A host in the declared redirector class is never
  auto-executed: a human approves it, or policy denies it.** That is the whole
  semantics, and it is an invariant rather than a consequence of your tier
  arithmetic — it holds whatever the action's tier is and whether or not the effect
  you attached declares a floor. The audit row records which class matched
  (`opaque_class`) and the `detail` says why the action was escalated, so the
  escalation is distinguishable from an ordinary tier floor. Absent means off.
  `builtin` is a shipped, versioned starter list — **not a census**: an undeclared
  shortener is not caught, which is why `extra` exists. Nothing that is not a declared
  member is ever touched, so an innocent host on the same action is unaffected.

Measured coverage of this deterministic layer, and the residue it still cannot see:
`python -m experiments.aliasing_benchmark`.

## Reason codes you will see in decisions and the audit log

`passed` · `default_deny` · `tier_confirm` · `no_compensating_command` · `bounds` ·
`dry_run` · `budget_exhausted` · `rate_exhausted` · `cost_unknown` · `kill_switch` ·
`observe` · `effect_floor` · `malformed` · `expired` · `external_authorization` ·
`present_bound` · `resume_request_mismatch` · `untrusted_input` · `unlisted_value` · `sequence_rule` ·
`sequence_no_session` · `plan_ref` · `approval_expired` · `outcome_unknown_hold` ·
`approver_declined` · `growth_node_binding_mismatch` · `growth_node_blocked` ·
`growth_node_quarantined` · `growth_node_reversed` · `growth_privilege_exceeded`

The five `growth_` codes (onedoor 0.15) refuse a component a growth workflow grew,
acting through `/v1/decide` under its own node key, before the ordinary decision runs:
`growth_node_binding_mismatch` when the key is not the one bound to the node it claims
to act for; `growth_node_reversed` when the node has been removed; `growth_node_quarantined`
when a node not yet promoted asks for anything but a tier-0 read;
`growth_privilege_exceeded` when the action needs a capability the node does not hold,
or one the workflow's policy does not map at all; `growth_node_blocked` when the kill
switch is engaged while the workflow is stopped. The node's status and privilege come
from onedoor's own growth graph, never from the request.

`external_authorization` (AADP -03 §8.1) is the reason on a `denied` or
`proposed` verdict produced by a mandate-layer authority's DENY or PENDING, for any
action type whose policy sets `requires_external_authorization`. A `proposed` one
resolves only through a verified ratification from that authority — never through the
ordinary admin approve/deny routes, and never by a timeout turning into a permit.

**Combined with one of onedoor's own checks that would already propose the same
action** (a Tier-3 policy, for example), the action still proposes **once**, and the
reason is onedoor's own (`tier_confirm`, not `external_authorization`) — the mandate
layer's PENDING is recorded in the evaluation trace, not the verdict, since a verdict
names one reason. The resulting approval now needs **both** authorities before it
resumes: the mandate authority's ratification, and an ordinary approver's approval.
Ratification alone does not resume it, and an approver's approval alone does not
either; either authority may still refuse it outright. This is the one case where an
approval gated by the mandate layer is also released through the ordinary approve
route — every other mandate-gated approval still resolves only through ratification,
as above.

**Stated limit: only one order is supported.** The mandate authority must ratify
*before* an approver can approve — an approver cannot act on a combined approval
while it is still merely `pending` (only once it reaches `ratified`). Approve-then-
ratify is not implemented. The requirement this satisfies is narrower than "both
orders work": it is that *neither authority alone* resumes the action, which holds
regardless of this restriction.

`present_bound` (AADP -03 §6) is the reason on a `denied` verdict when the
request's `presented_audience` does not match the action type's declared
`present_bound` (the audience URI a permit may be exercised only by being presented
to). An action type without `present_bound` set never carries this check at all.

`budget_exhausted` (a value budget) and `rate_exhausted` (a rate budget) replaced
`cap_value` and `cap_rate` in `0.8.0`, aligning with the draft's own registered
names: the draft's `dimension` means what onedoor's `budget` object used to call
`unit`, and the kind of budget (value vs rate) moved from the object into these
two reason codes. `cap_value` and `cap_rate` themselves replaced `cap_daily_rate` /
`cap_eur_day` / `cap_eur_month` in `0.4.0` (`aadp/0.2`), with the window and unit
moving into the `budget` object. All five retired codes are gone from this build's
vocabulary and never emitted; a row sealed under any of them keeps it, since the
audit log is append-only. `sender_mismatch` is registered but **never emitted**
until `ND-005` wires the check it belongs to.

`resume_request_mismatch` is onedoor's own extension, not a draft-registered code:
a caller resumes by the same session/call pair (`thread_id`/`tool_call_id`) a
pending proposal was created under, but the rebuilt request's canonical digest
does not match the one recorded when that proposal was first made. Refused
outright, on a `denied` verdict — the engine neither hands back the original
approval (it is not the same request) nor silently proposes a new one. Both
digests are recorded on the audit row (`resume_digest_expected`,
`resume_digest_actual`), so the evidence states what differed rather than only
that something did. An approval is for one exact request; a resume does not
widen it.

`untrusted_input` (onedoor 0.11, onedoor's own extension) is the reason on a
`denied` or `proposed` verdict produced by `Policy.untrusted_params`: a path
the caller marked `untrusted` matched the action type's own `deny` or `hold`
list. Checked before bounds and caps — a refusal here is about where a value
came from, not what it is. A path named in `deny` wins over the same path
named in `hold`; a path named in neither has no effect, whether or not the
caller marked it. An action type with no `untrusted_params` set never carries
this check at all, and nothing about `untrusted` on the request changes its
decision.

`unlisted_value` (onedoor 0.15, onedoor's own extension) is the reason on a
`proposed` verdict -- never a denial -- produced by `Policy.known_values`: a
param the policy names carried a value outside its list (or was absent, or, for a
list-valued param, had any member outside it). An empty list holds every value of
that param; a param not named is unaffected. Matching is exact string equality,
with no normalisation (an email address's case, a URL's canonical form) -- a stated
limit. No caller marking is involved, unlike `untrusted_input`. A person granting
the held action does not add its value to the list; only a policy edit does. A
policy that names the same param in both `known_values` and `bounds.enum`, or
declares a blank value, is refused at load. When the action is already held for
another reason, the match is recorded (`unlisted_matched`) and that reason stays.

`sequence_rule` (onedoor 0.11, onedoor's own extension) is the reason on a
`denied` or `proposed` verdict produced by `Policy.sequence.rules`: an
`after_tag` rule found a matching tagged read earlier in this session within
its own window, or a `count_over` rule found this session's own history
already holding as many prior over-threshold actions of some action type as
its own `max_count` tolerates. Checked before bounds and caps, the same
placement as `untrusted_input` — a stop here is about what already happened
in this session, not about this action's own value. An action type with no
`sequence` block set never carries this check at all. When the rule's own
window reaches further back than this session's history still holds, the
rule's configured effect still fires (fail closed) and the receipt's
`sequence_history_incomplete` says the answer was not a complete one.

`sequence_no_session` (onedoor 0.11, onedoor's own extension) is the reason
on a `proposed` verdict when a policy's own `sequence.rules` is non-empty
and the request carries no `session_id` — there is no session history to
check a rule against, so the call is held for a human rather than silently
let through as though no rule existed (a caller could otherwise avoid every
sequence rule just by leaving `session_id` out). A policy that declares
`sequence.session_optional: true` is exempt; a policy whose `sequence` block
carries only `tag_as` (no `rules`) never carries this check at all, since
there is nothing to evaluate a session against.

`plan_ref` (onedoor 0.11, onedoor's own extension) names the internal
check that matched a presented `ActionRequest.plan_ref` against an active
plan (see "Approving a plan once") and satisfied the approval step this
action's own nominal tier would otherwise have required. Every other
check still decided fully on its own merits beforehand — a plan replaces
exactly the approval step, nothing else. A bad, expired, exhausted or
mismatched `plan_ref` evaluates as absent, never as an error; the action
then decides exactly as if no plan had been presented.

**This is not the `reason` a caller
actually receives.** A matched plan does not change what the HTTP
service or the library report back: `/v1/decide`'s own reply names its
`reason` literally `"passed"` for a permitted call either way, whether or
not a plan matched it. Where `plan_ref` IS recorded is a separate field,
present alongside that reason wherever the call matched one: the
decision row (`actions_audit.plan_ref`), on the outcome object a library
caller gets back (`PermittedIntent.plan_ref`, or `PolicyDecision.plan_ref`
on an `ActionResult.decision` for a call that needed a report), and on
`DecideReply.plan_ref` for an HTTP caller. A caller that wants to know
whether a plan satisfied this call reads that field, not `reason`.

`approval_expired` (onedoor 0.12, onedoor's own extension) is the reason on a
`denied` verdict for a resume (matched by `thread_id`/`tool_call_id`) whose
OWN in-flight approval at that key was found past its own `expires_at`.
Before this, an expired own row was indistinguishable from a key nobody had
ever used, so a resume just created a second, unrelated approval — an
unanswered approval could be retried forever by resuming again. Scoped to
the resume-key path only: a presented `approval_ref` to an expired approval
still answers through the ordinary unknown-ref path, unchanged, and a
different principal's row expiring at the same key is still just expired,
with nothing new disclosed about it.

`outcome_unknown_hold` (onedoor 0.12, onedoor's own extension) is the reason
on a `proposed` verdict for a resume (matched by `thread_id`/`tool_call_id`)
that already names an `exec_intent` whose outcome is unknown — no matching
`exec_result` has been reported yet. Held for a person to settle, rather than
decided afresh and never re-executed automatically: a naive retry after a
timeout could otherwise carry out the same action a second time while the
first attempt's own fate is still unresolved.

`approver_declined` (onedoor 0.13, onedoor's own extension) is the reason on
a `denied` verdict written when a person with authority over a proposed
action declines it through an approval channel — an admin key, a signed
link, or the library's own vote interface. Never emitted by any of onedoor's
own checks, which keep their own codes (`budget_exhausted`, `kill_switch`, a
plan limit); `external_authorization` stays the mandate layer's alone. Which
channel declined it is on the `approvals` row this decision resolves
(`decided_channel`), not on this reason code; which `PROPOSED` row it
resolves is on the decision row itself (`actions_audit.resumes_audit_id`).
