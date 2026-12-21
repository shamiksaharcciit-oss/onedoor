# The onedoor row preimage — `onedoor/row-preimage/9`

**Normative.** This document defines the exact bytes that `actions_audit.row_hash`
is computed over. It is written so an implementer with no access to the Python source
can reproduce every digest from this text alone, and
`tests/guardrail/test_row_preimage.py` holds a second implementation built from this
document rather than from the module.

**This document is the programme's SINGLE NORMATIVE SOURCE for the encoding.**
`ND-015` signs `row_hash` and `ND-017`'s `E` addresses these same bytes: both **cite
this document and never re-derive**. A second derivation anywhere would be two answers
to one question at the exact spot an attacker would shop for a disagreement: the
preimage. `tests/guardrail/test_row_preimage.py` enforces it structurally rather
than by promise: `onedoor/guardrail/preimage.py` is the only module permitted to build
these bytes, checked by AST, so a future ticket cannot quietly grow its own.

Frozen from the first chained row. An append-only table cannot
be re-hashed, so a defect here has no remedy — which is why the encoding is
adversarial rather than convenient: `params_json` is *received* data, and a caller may
be actively trying to make two different rows produce the same digest.

---

## 1. The dialect this follows, quoted so the citation is checkable

**Length encoding — `len8`**, the programme's ratified length-prefix convention,
adopted from an external spec rather than invented here. Quoted verbatim rather than
referenced, so this document can be checked without a cross-repo hunt:

> `uid = SHA256( len8(c) ‖ c ‖ len8(s) ‖ s ‖ len8(n) ‖ n )` — each part preceded by its
> byte length as an **8-byte big-endian integer**.

Every PRESENT field below is exactly `len8(x) ‖ x`. One `len8` programme-wide.

**Type tags — onedoor's documented extension, and stated as one.** The spec's uid
preimage has **no absent case**: all three of its parts always exist, so it never had to
say what "this field was not there" looks like. An audit row is not like that —
`budget_json` is NULL on most rows and `""` on none, and this programme treats those as
different facts. So the ABSENT/PRESENT tag layer is **new here**: an extension this
programme's own vocabulary adds, rather than a reading of the spec.

Also inherited, from the vendored `rederivable-manifest` v3 (`onedoor/_vendor`):
**SHA-256, lowercase hex** (rule 5); decimals (rule 1), datetimes (rule 2),
strings-without-normalisation (rule 3) and JSON (rule 4) wherever a *generated* field is
rendered; and rule 6's one-byte domain-separation discipline (`0x00`/`0x01`, RFC 6962
§2.1), which is the shape the type tags take.

### How this citation came to be checkable

This encoding was directed to follow *"the vendored artifact's uid-preimage
convention… read from the vendored files."* Delivery read them —
all ten files of `reference/rederivable-manifest/` and the byte-identical copy in
`onedoor/_vendor` — and **the convention is not in either**: no `to_bytes`, no `pack(`,
no `uid`, no byte-order token, and every byte literal in the artifact is `b""`, a
read-chunk sentinel, the two RFC 6962 tags, and five test fixtures.

This gap was caught rather than silently writing an unverifiable provenance into a
normative document, and the finding was confirmed in full: the claim was false, and the
dialect lives in a different artifact that onedoor does not carry. Hence the quotation
above. **A citation that carries its own content cannot rot into a pointer at nothing**,
which is the whole reason this section is written this way.

The encoding did not change: the draft written under the broken pointer already used an
8-byte big-endian length, so conforming to `len8` moved no bytes and no digest. Verified
rather than asserted — the golden vectors' digests are identical before and after this
edit.

## 2. The encoding

The preimage is the concatenation, in the order of §3, of:

```
  MAGIC                                  the ASCII bytes  onedoor/row-preimage/2
  then, for each field in declared order:
      0x00                               ABSENT   — the column is SQL NULL. No payload.
      0x01  LEN(8)  BYTES                PRESENT  — LEN is len(BYTES)
```

- **`LEN` is 8 bytes, unsigned, big-endian.** Fixed width, so there is no varint to
  disagree about and no terminator to escape. Big-endian because it is what a verifier
  in another language reaches for first. Eight bytes exceeds any value SQLite can
  store, so the width never has to change.
- **ABSENT is a tag with no payload; an empty value is `0x01` + eight zero bytes.**
  NULL and `""` therefore differ in their first byte and in their length. This is a
  load-bearing distinction: `budget_json` NULL means *no budget
  was owed*, `""` would mean *a budget was produced and it was empty*, and this
  programme treats those as different facts. Collapsing them would kill the null-versus-empty distinction
  precisely where an adversary would go looking for it.
- **`MAGIC` is domain separation and the authoritative version statement.** A row
  preimage can never be mistaken for `ND-017`'s `E` preimage, a Merkle leaf, or
  another version of this document — `/3` would produce different bytes for the
  same row, visibly. See §7 for how a ledger crosses a version boundary.
- **No delimiters, no separators, no terminators.** Length prefixes make them
  unnecessary, and anything a field could contain is something an attacker can choose.

## 3. Field order, and how each field's bytes are obtained

Order is fixed. **Reordering is a new preimage version, not a refactor.**

| # | Column | Discipline |
|---|---|---|
| 1 | `seq` | generated — decimal integer, ASCII, no padding, no sign for non-negative |
| 2 | `prev_hash` | generated — 64 lowercase hex ASCII, or the genesis sentinel |
| 3 | `request_id` | generated — the UUID's canonical lowercase hyphenated text |
| 4 | `kind` | generated — UTF-8 |
| 5 | `parent_id` | generated — decimal integer, ASCII |
| 6 | `action_type` | generated — UTF-8 |
| 7 | `source` | generated — UTF-8 |
| 8 | `params_json` | **received — VERBATIM bytes, exactly as frozen at ingress** |
| 9 | `decision` | generated — UTF-8 |
| 10 | `reason_code` | generated — UTF-8 |
| 11 | `nominal_tier` | generated — decimal integer, ASCII |
| 12 | `effective_tier` | generated — decimal integer, ASCII |
| 13 | `detail` | generated — UTF-8 |
| 14 | `connector_ok` | generated — `1` or `0`, ASCII |
| 15 | `error` | generated — UTF-8 |
| 16 | `payload_json` | **received-or-serialized — VERBATIM bytes as stored** |
| 17 | `approval_id` | generated — decimal integer, ASCII |
| 18 | `undo_until` | generated — the stored RFC3339 text |
| 19 | `undo_of` | generated — decimal integer, ASCII |
| 20 | `created_at` | generated — the stored RFC3339 text |
| 21 | `policy_version` | generated — 64 lowercase hex ASCII |
| 22 | `protocol` | generated — UTF-8 |
| 23 | `budget_json` | generated — the stored canonical JSON bytes |
| 24 | `outcome` | generated — UTF-8 |
| 25 | `params_provenance` | generated — UTF-8 |
| 26 | `payload_provenance` | generated — UTF-8 |
| 27 | `malformed_kind` | generated — UTF-8 |
| 28 | `canon_schema` | generated — UTF-8 |
| 29 | `opaque_class` | generated — UTF-8 |
| 30 | `approval_ref_status` | generated — UTF-8. **`/2` and later only** |
| 31 | `evaluation_trace_json` | generated — UTF-8, the JSON text as stored (deterministic per entry, not re-rendered). **`/3` and later only** |
| 32 | `resumes_audit_id` | generated — decimal integer, ASCII. **`/4` and later only** |
| 33 | `decide_principal` | generated — UTF-8, the keyed fingerprint. **`/5` and later only** |
| 34 | `resume_digest_expected` | generated — UTF-8, the digest hex. **`/6` and later only** |
| 35 | `resume_digest_actual` | generated — UTF-8, the digest hex. **`/6` and later only** |
| 36 | `permit_jti` | generated — UTF-8, the minted identifier. **`/7` and later only** |
| 37 | `resume_key_principal_mismatch` | generated — `1` or `0`, ASCII. **`/8` and later only** |
| 38 | `agent_identity_json` | generated — UTF-8, the canonical JSON as stored (copied from the key store, not re-rendered). **`/9` only, and only on a row that carries it** |

**E10 at the boundary: the preimage performs no normalisation of its own.**
It seals what the row holds, exactly. A "generated" field was already canonicalised
when it was written — `budget_json` through the canonical renderer, decimals through
`canon_decimal`, datetimes through `canon_datetime` — and the preimage does not
re-render it. A "received" field enters as the bytes E10 froze at ingress and is never
touched. The discipline column above says *where the bytes came from*, not what the
preimage does to them, because the preimage does nothing to them.

`TEXT` values are encoded UTF-8; `INTEGER` values are their ASCII decimal spelling;
`BLOB` values enter as their bytes. A verifier reading the same SQLite row obtains the
same octets.

## 4. What is excluded, and why exclusion is a decision rather than an omission

| Column | Why it cannot be in the preimage |
|---|---|
| `id` | Assigned by the `INSERT`. The append-only triggers forbid `UPDATE`, so `row_hash` must exist *before* the row does. `seq` is the chain's ordinal for exactly this reason. |
| `row_hash` | It is the output. |
| `sig`, `key_id`, `alg` | `ND-015` signs the row hash. A signature inside its own preimage is circular. |
| `e_digest`, `i_digest`, `t_digest`, `v_digest` | `ND-017` computes these *from* the row. |
| `preimage_version` | A **hint**, not the authority — §7. A hashed version field would have to be known before choosing the version that hashes it. Self-authenticating: a row whose hint disagrees with how it was sealed fails verification under the version it names, which is detection rather than confusion. |
| `anchor_ref` | Assigned after anchoring, which by design happens only after verification — so it is later than the hash by construction. |
| `untrusted_matched_json` | Outside the preimage; inside the decision digest when set. Deliberately outside the frozen preimage this version seals, the same reason every 0.11 feature's new columns stay out of it: each is an addition a 0.10.x reader already ignores, not a new obligation on a verifier that has never heard of it. Bumping the preimage version per feature round would make every one of them a breaking change instead of the additive one each is meant to be. Not therefore unprotected: `decision_digest.OMIT_WHEN_NONE` (the same list `decide_principal`, `resume_digest_expected`/`resume_digest_actual` and `permit_jti` are already on) only skips it while it is `None` — every row before migration `0034`, and every row whose policy carries no `untrusted_params` block at all. A row whose policy DOES declare one has a real value included (even an empty list, when nothing matched), and tampering with it moves the digest like any other column. |
| `unlisted_matched_json` | Outside the preimage; inside the decision digest when set — the same treatment and the same reason as `untrusted_matched_json` above. `decision_digest.OMIT_WHEN_NONE` skips it only while it is `None` — every row before migration `0061`, every row whose policy declares no `known_values`, and every decision that stopped before that check ran. A row whose policy DOES declare them has a real value included (even an empty list, when every value was listed), and tampering with it moves the digest like any other column. |
| `sequence_events_considered`, `sequence_rule_matched`, `sequence_history_incomplete` | Outside the preimage; inside the decision digest when set — the same treatment as `untrusted_matched_json` just above, for the same reason. `decision_digest.OMIT_WHEN_NONE` skips each only while it is `None` — every row before migration `0037`, and every row whose policy carries no `sequence` block. A row whose policy DOES declare one has real values included (even zero/False, when nothing matched), and tampering with any of them moves the digest like any other column. |
| `plan_ref`, `plan_consumed_count_after`, `plan_consumed_amount_after` | Outside the preimage; inside the decision digest when set — the same treatment and the same reason as `untrusted_matched_json` above. `decision_digest.OMIT_WHEN_NONE` skips each only while it is `None` — every row before migration `0039`, and every decision a plan did not satisfy. A row a plan match actually produced has real values included, and tampering with any of them moves the digest like any other column. |
| `approvers_json`, `escalated_to`, `escalated_at` | Outside the preimage; inside the decision digest when set — the same treatment and the same reason as `untrusted_matched_json` above. `decision_digest.OMIT_WHEN_NONE` skips each only while it is `None` — every row before migration `0041`, and every decision that did not resume an approval at all. A decision that DID resume one has a real value for `approvers_json` (even `[]`, for a mandate-only resumption with no approver) — including a denial (`approvals.deny`, 0.13): the same identity recorded as having decided, approved or denied, in the same list shape; through the link route, the link's own addressee, not necessarily a signed-in person. Tampering with any of the three moves the digest like any other column. |
| `resume_thread_id`, `resume_tool_call_id` | Outside the preimage; inside the decision digest when set — the same treatment and the same reason as `untrusted_matched_json` above. `decision_digest.OMIT_WHEN_NONE` skips each only while it is `None` — every row before migration `0054`, and every `exec_intent` row no caller gave a resume key for. A row a caller DID give one for has real values included, and tampering with either moves the digest like any other column. Not tamper-evidence of a security violation the way `resume_key_principal_mismatch` is: once an `exec_intent` row's outcome is settled (a matching `exec_result` exists), neither column is consulted again, so editing either on a settled row changes nothing a future lookup would ever read. |
| `packet_digest`, `packet_format`, `basis`, `renderer` | Outside the preimage; inside the decision digest when set — the same treatment and the same reason as `untrusted_matched_json` above. `decision_digest.OMIT_WHEN_NONE` skips each only while it is `None` — every row before migration `0056`, and every decision that never resolves an approval at all (`onedoor-approval-packet/1` §7). A decision that DOES resolve one (approve or deny) has real values for the first three (`renderer` stays unset even then, unless something actually drew a page), and tampering with any of the four moves the digest like any other column. |

`tests/guardrail/test_row_preimage.py` asserts that **every column of `actions_audit`
is either in §3 or in this table**. A future migration that adds a column fails that
test until someone classifies it deliberately. A column that silently fell outside the
hash would be a field an attacker could edit without breaking the chain, and it would
be invisible in review — the schema would look complete and the hash would not cover
it.

## 5. Golden vectors

Held in `tests/guardrail/test_row_preimage.py`, each named for the attack it refuses.

1. **Shift collision.** Fields `("a", "bc")` and `("ab", "c")` must not produce the
   same preimage. This is the classic failure of naive concatenation, and it is why
   the length prefix exists at all.
2. **Absent versus empty.** A row with `detail` NULL and the same row with `detail =
   ""` must differ. The absent-versus-empty clause above, as a vector.
3. **Header bytes inside a value.** A field whose *content* is the byte sequence
   `0x01` followed by eight bytes must not be confusable with a tag-plus-length
   header. Fixed-width prefixes make this structurally impossible; the vector proves
   it rather than asserting it.
4. **One-byte perturbation.** Changing a single byte of any field changes the digest.

## 6. Verifying a chain

`row_hash = sha256(preimage)`, lowercase hex. Row *n*'s `prev_hash` is row *n−1*'s
`row_hash`; the first chained row (**genesis**) carries `prev_hash` = 64 ASCII zeros
(an affirmative in-band statement that no predecessor exists, leaving NULL
exactly one meaning).

A walker reports **four** outcomes and never collapses them:

| Outcome | When |
|---|---|
| `verified` | every chained row's digest matches, and each links to its predecessor |
| `absent` | the row precedes genesis: never chained, because `ND-001` had not run |
| `unverifiable` | the chain fields are partly written — it ran and did not finish |
| `failed` | a digest does not match, or a link points at the wrong predecessor |

A log with an unchained prefix and an intact chain after genesis is **not** "verified"
and **not** "failed". It is both, stated per region.

## 7. Versions, and how a ledger crosses a boundary

| Version | Field order | Added |
|---|---|---|
| `onedoor/row-preimage/1` | §3 rows 1–29 | the original (`ND-001`) |
| `onedoor/row-preimage/2` | §3 rows 1–30 | `approval_ref_status` (`ND-009`) |
| `onedoor/row-preimage/3` | §3 rows 1–31 | `evaluation_trace_json` (see the design note for this version) |
| `onedoor/row-preimage/4` | §3 rows 1–32 | `resumes_audit_id` (migration `0025`) |
| `onedoor/row-preimage/5` | §3 rows 1–33 | `decide_principal` (migration `0029`) |
| `onedoor/row-preimage/6` | §3 rows 1–35 | `resume_digest_expected`, `resume_digest_actual` (migration `0031`) |
| `onedoor/row-preimage/7` | §3 rows 1–36 | `permit_jti` (migration `0032`) |
| `onedoor/row-preimage/8` | §3 rows 1–37 | `resume_key_principal_mismatch` (migration `0051`) |
| `onedoor/row-preimage/9` | §3 rows 1–38 | `agent_identity_json` (migration `0065`) |

**A version is chosen per row, recorded in the row, and stated inside the hash.** The
`preimage_version` column is a hint that lets a verifier pick the right field order
without guessing; the magic string inside the preimage is the authority. A row claiming
`/1` in its hint but sealed under `/2` fails verification under `/1`, which is the
correct outcome — a lying hint produces detection.

**Since `/9`, the writer chooses the version from the row's own fields.** A row
carrying `agent_identity_json` is sealed `/9`; a row without it is sealed `/8`, byte for
byte as before `/9` existed, so a deployment that binds no agent identity keeps writing
exactly the rows, hashes and `decision_digest`s it wrote before. A `/9` row never has
field 38 absent, and an `/8` row never has it set. A verifier needs nothing new for
this: it reads each row's version from its hint, as it always has.

**An absent hint means `/1`**, by the same absent-means-the-earlier-thing rule as an
unstamped `protocol` column meaning `aadp/0.1`.

**`prev_hash` links are unaffected by a version change.** Each row hashes the *previous
row's `row_hash`*, whatever version produced it, so a chain whose rows transition
`/2 → /3` at a recorded point re-derives end to end with no special handling at the
seam. That is what makes future versions possible **on live chains**: before the hint
existed, a new hashed column was possible only while chaining was off everywhere and
impossible for any deployer who had switched it on, because the table forbids `UPDATE`
and sealed rows can never be re-hashed.

`/2` was the last bump that needed the everything-off window — the hint
mechanism it introduced is exactly what made `/3` possible on a live chain without one.
`tests/guardrail/test_chain.py` verifies both boundary cases directly: a chain
carrying rows of `/1` and `/2`, and one carrying `/2` and `/3`, each verify end to end,
and tampering with either side of either seam still localises.
