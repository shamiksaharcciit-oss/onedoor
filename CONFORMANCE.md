# Conformance

Per-requirement status against the AADP Internet-Draft (`draft-saha-aadp`) and
the bound-permit profile (`draft-saha-aadp-bound-permit`), stated plainly:
implemented and tested, or a disclosed gap. Nothing here is aspirational --
every vector's status is traced to a real test in `VECTOR_STATUS`
(`tests/permit/test_conformance_vectors.py`); every gap names where the open
work is tracked.

## 1. The decision pipeline

One ordered sequence, read from `onedoor.guardrail.decision.decide_and_reserve`'s
own numbered step comments, every one, in the code's own order. A test
(`tests/test_conformance_md.py`) reads both this section's step labels and
the code's and fails if either side gains, loses or reorders one.

Two steps run before the kill switch is even read, outside the deciding
transaction: the replay guard (a repeated `request_id` returns the stored
result outright, never re-evaluated) and the reclaim of any reservation
whose deadline has passed unreported. Inside the transaction:

- `1` the kill switch is READ here -- not decided here. An engaged switch
  denies only at `7`, for a fresh request (or at its own point mid-resumption,
  immediately after default-deny); every refusal reachable before that --
  `2b`'s malformed exit, `3a`'s default-deny, `4b`'s external-authorization
  denial, `5`'s observe, and `6`/`6b`/`6c`'s bounds and `present_bound` exits
  -- wins over it first. A read (`observe`) is exempt from the switch
  entirely.
- `1b` the approval reference is resolved, straight after the kill-switch
  read and before policy lookup.
- `1c` the approval a resumption resumes is consumed, in the same
  transaction, right after.
- `1d` the two-person receipt (`approvers`/`escalated_to`/`escalated_at`) is
  read once from whichever approval row this call resumes, right after it is
  consumed -- `None` on a call that does not resume an approval at all.
- `2` policy lookup, which does not itself exit.
- `2b` effect resolution (declared labels plus deterministic parameter
  rules), which exits `malformed`.
- `3/4` the effective tier is resolved, with every escalation that can raise
  it: the effect-tier floor, the opaque-host invariant, the
  no-compensating-command demotion, and the kill-switch clamp (to `CONFIRM`,
  not an exit).
- `3a` default-deny exits here -- after effect resolution, not at policy
  lookup itself.
- `3b` an unknown tool outcome holds the action (onedoor 0.12): checked only
  when the caller gives both halves of a resume key, the same key
  `approvals.find_by_resume_key` already uses. A still-unresolved
  `exec_intent` row at that key holds this call, rather than risk carrying
  the same action out a second time while the first attempt's own fate is
  unknown. Absent either half of the key, this never runs.
- `4b` external authorization: consulted only when a policy declares it and
  a resolver is configured; denies outright, or escalates a `PENDING`
  verdict to the approval step; never re-consulted on resumption.
- `5c` untrusted input (onedoor 0.11): checked before step `5` itself, so a
  nominal tier-0 (observe) action is covered too, not only a tier that would
  otherwise reach bounds or caps. A caller-marked path matching the policy's
  own `untrusted_params.deny` exits `untrusted_input` here, before bounds,
  caps or `5` are ever reached; a path matching `hold` instead escalates to
  `CONFIRM` (like `3/4`'s other escalations) without exiting, so a later
  `bounds`/`caps` denial can still take precedence over merely proposing, and
  a tier-0 action it escalates no longer reaches `5` as an observe at all.
- `5d` sequence rule (onedoor 0.11): checked before step `5` for the same
  reason `5c` is. A policy's own `sequence.rules` matching this session's
  prior settled history exits `sequence_rule` here on a `deny` rule, before
  bounds, caps or `5` are ever reached; a `hold` rule instead escalates to
  `CONFIRM`, the same non-terminal way `5c` does. A policy whose own `rules`
  is non-empty, presented with no `session_id` and no `sequence.session_
  optional: true`, escalates to `CONFIRM` the same non-terminal way, with
  its own reason (`sequence_no_session`) — there is no session history to
  check a rule against, so this is held rather than silently treated as
  though no rule existed.
- `5` observe: a read, audited and returned, never a proposal or a
  reservation. Reached only when `5c`/`5d` did not themselves deny the call
  or raise its effective tier past observe; a tier-0 action that passes both
  still records its own `sequence.tag_as` here, having no later settlement
  step of its own to ride on.
- `6` bounds, which can exit `bounds`.
- `6b` `present_bound`'s audience match, which can exit `present_bound`.
- `6c` the bound permit's own issuance preconditions, which can also exit
  `present_bound`.
- `7` the approval step: a fresh request's kill-switch denial lands here if
  nothing above already exited; a resumption's own resume-key check can
  exit `resume_request_mismatch` here too; otherwise a proposal is created.
- `7a` plan match (onedoor 0.11): consulted only when `7` would otherwise
  propose for the plainest reason (the action's own nominal tier, nothing
  else having already escalated it) and the request presents a `plan_ref`.
  A match satisfies that one approval step and the auto path below proceeds
  instead of `7`'s proposal; a non-match (or no `plan_ref` at all) falls
  through to `7` unchanged.
- `8` dry-run (terminal).
- `9` caps, checked and reserved inside this same deciding transaction.
- `10` the intent is recorded, minting the bound permit's `jti` where one is
  owed.
- `10b` the reservation ledger row, if caps were actually reserved.

After the transaction commits: the bound permit itself is signed, and the
caller's consumed approvals are linked to the audit row -- neither is a
numbered step inside the pipeline; both still run before this function
returns.

Not four outcomes: a fresh evaluation's `ActionResult.decision` is one of
`executed`, `dry_run`, `proposed` or `denied`, or the function returns a
`PermittedIntent`, which carries no `Decision` value at all -- the
obligation-bearing case the caller must still report. A fifth value,
`failed`, exists on the same `Decision` enum; it is not reachable from a
fresh evaluation, but it is reachable from this same function two other
ways: the replay guard (above) can return a stored result whose `decision`
is `failed` (an executed-then-failed request, replayed), and the reclaim
step writes `failed` expiry rows of its own, though it never returns them to
the caller.

- An action type absent from the policy table is denied (`default_deny`),
  never proposed.
- A Tier-1 policy with no `compensating_command` cannot boot and cannot
  execute (runtime demotion to Tier 3).
- Bounds are validated before a proposal exists, so an approver only ever
  sees an in-bounds request.
- A dry run never consumes caps.
- Two concurrent requests cannot share a cap's last slot (AADP §6: the
  reservation and the reclaim of an unreported one are both audited events,
  never a silent timeout).
- `report_result`'s outcome vocabulary (AADP -03 §4.1) is four values, not a
  boolean; `no_effect` releases the value dimension of a reservation, never
  the rate dimension.

## 2. The audit log and its chain

Append-only; every row carries the policy hash in force when it was decided
(AADP §10), so a verdict re-derives against the exact rules that produced it.
A row's policy hash is `NULL` exactly when no `policy_current` snapshot row
exists yet at the moment it is written (`onedoor.guardrail.audit`: the
`SELECT version_hash FROM policy_current WHERE id=1` lookup finds nothing) --
never a silently dropped value.
Each row's `row_hash` covers the previous row's hash, held in that row's own
`prev_hash` (the audit chain's own signing and hash design); the preimage --
the exact bytes `row_hash` is computed over -- is normatively defined in
[`docs/row-preimage.md`](docs/row-preimage.md),
with a second implementation in this repository,
`tests/guardrail/test_row_preimage.py`, built from that text rather than from
the code it checks.

Versioned, never silently: `onedoor/row-preimage/1` through `/7`, each
addition classified as hashed or excluded with a stated reason
(`onedoor.guardrail.preimage.FIELD_ORDER`/`EXCLUDED`), enforced by a test that
fails the moment a migration adds a column nobody classified.

## 3. Bound permits (bound-permit profile)

`onedoor.permit` is the standalone recipient-side package; `onedoor.guardrail.bound_permit`
is the issuer side. The bound-permit profile's 24 conformance vectors
(`tests/permit/vectors/manifest.json`) -- the profile text itself is not in
this repository, so no section number is claimed for them here -- traced
against real tests in `tests/permit/test_conformance_vectors.py`'s
`VECTOR_STATUS`:

| Vector | Checks | Status |
|---|---|---|
| V01 | Body changed after signing -> `content-mismatch` | Implemented |
| V02 | Path changed after signing -> `request-signature-invalid` | Implemented |
| V03 | Presented to a different recipient -> `audience-mismatch` | Implemented |
| V04 | `aud` carries two values -> `audience-mismatch` | Implemented |
| V05 | Presented after `exp` -> `expired` | Implemented |
| V06 | `exp` later than `execute_within` -> `lifetime-invalid` | Implemented |
| V07 | Same permit, same body, presented twice -> stored result returned | Implemented |
| V08 | Same `jti`, different body -> `idempotency-conflict` | Implemented |
| V09 | Signed by a key other than `cnf.jkt` -> `presenter-key-mismatch` | Implemented |
| V10 | No signature at all (bearer presentation) -> `request-signature-missing` | Implemented |
| V11 | Signature omits a covered component -> `binding-incomplete` | Implemented |
| V12 | Same meaning, different bytes -> `content-mismatch` | Implemented |
| V13 | Same bytes, `A` derived differently -> `action-mismatch` | Implemented |
| V14 | Unknown `authorization_details` type -> `unknown-authorization-type` | Implemented |
| V15 | Action type outside the issuer's scope -> `issuer-out-of-scope` | Implemented |
| V16 | Amount above the issuer's limit -> `issuer-out-of-scope` | Implemented |
| V17 | `status-checked`, policy version superseded -> `stale-policy` | Implemented |
| V18 | `status-checked`, endpoint unreachable -> `status-unavailable` (could-not-check) | Implemented |
| V19 | Mandate digest differs from the evaluated AAE -> `mandate-mismatch` | Implemented |
| V20 | Referenced AAE evaluates to `PENDING` -> `mandate-pending` | Implemented |
| V21 | Permit carries a `parent` -> `chained-permit-unsupported` | Implemented |
| V22 | The recipient confirmation (profile §10) | Implemented |
| V23 | Consume store unavailable -> could-not-check, not a denial | Implemented |
| V24 | Local policy denies -> permit not consumed | Implemented |

24 of 24 implemented; no disclosed gaps.

`jti` is minted independently of any other record onedoor keeps (at least
128 random bits), per profile -00 §3.2; the mapping back to the intent it
was issued for is recorded on the audit row (`actions_audit.permit_jti`).
The request's `Idempotency-Key` MUST equal the permit's own `jti` (profile
-00 §12), checked at `recipient.verify`'s step 8.

**The recipient confirmation** (`onedoor.permit.confirmation`, V22) closes
profile §10 per a separate, not-yet-public format note that fills the gaps
-00 leaves open there (no JWS header shape, no field table, the digest
inputs, how the recipient's key is trusted, and what a repeat returns).
onedoor 0.10.2 implements the format note's draft 4
(`tests/vectors/confirmation_vectors_4.json`, C01-C54); draft 3, which 0.10.0
and 0.10.1 implemented, added nothing draft 4 removes.
Where -00 §12 itself only says a repeat "returns the stored result," the
format note closes this as: the stored result is the original confirmation,
byte for byte. `recipient.verify`'s step 13 only reserves `(iss, jti)` and
stops; `complete_reservation` -- called once, after the caller has attempted
the effect and (for a verified result) built a confirmation with
`confirmation.build` -- is the only thing that writes a result, and a
later repeat returns that same stored token unchanged. (0.8.1's own
predecessor of this step wrote its result before the effect and kept no
token to return; this is 0.10's own change to it, not -00's.)

## 4. Open gaps, and where they are tracked

None open. The two this section listed before 0.15 -- V17 (status-checked
currentness) and the mandate reference's issuer side -- are implemented. The
issuer side is behind `EngineConfig.permit_mandate_claim`, off by default in
0.15: a 0.14 recipient refuses a permit that carries the claim.

## 5. The growth gate against the console

onedoor's growth gate is tested end to end against a stand-in for the console's
growth API 0.1.3 with its errata (`tests/growth/test_growth_end_to_end.py`), and,
opt-in, against a real console (`tests/growth/test_growth_real_console.py`, which
skips unless given an unpacked console pack, its venv's python and a folder on a
second volume).

Checked against onetrace-console 1.2.0, as released on PyPI, on 14 Dec 2026,
with a virtual second volume; 6 of 7 walks run, E2 against the stand-in only.
That check was made with onedoor 0.15.0. onedoor 0.16.0's additions to the growth
interface, `key_read` and `node_key_refused`, are tested against the stand-in only.
In 1.2.0 a person's answers were given from the command line (`onetrace-console
admin growth decide`); console 1.3 adds screen B for them.
