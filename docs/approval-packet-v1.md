# The approval packet, format `onedoor-approval-packet/1`

Frozen. This file describes exactly one format, `onedoor-approval-packet/1`,
and does not change once accepted — see "Versioning" at the end for how a
later format is added instead. It follows from the accepted design note,
[`docs/design/approval-packet.md`](design/approval-packet.md); read that
first for the *why*. This file is the *what*: the member table, the exact
bytes a digest is taken over, and what travels where. No code yet — this and
its vectors file,
[`approval-packet-v1.vectors.json`](approval-packet-v1.vectors.json), are the
frozen target the code is written against.

## 1. The packet: member table

A packet is a JSON object with exactly these eleven members. "Source"
names where today's code already holds the value; `(0.13 schema change)`
marks a value that needs a new field to exist at all.

| Member | Type | Required | Source |
|---|---|---|---|
| `format` | string | yes | Constant `"onedoor-approval-packet/1"`. |
| `approval_id` | integer | yes | The `approvals` table's own row id (`cur.lastrowid`, `approvals.py:214`). |
| `action_type` | string | yes | `ActionRequest.action_type` (`models.py:609`), stored as `approvals.action_type`. |
| `tier` | string | yes | The lowercase member name of the `Tier` value recorded as `effective_tier` on this approval's own `PROPOSED` decision row (`actions_audit.effective_tier`, `audit.py:303`), reached via `approvals.proposed_audit_id()` (`approvals.py:672-689`). Every approval today reaches this tier as `Tier.CONFIRM` (`decision.py:573`, `:1437`), rendered `"confirm"` — never the enum's integer value, so the packet's bytes do not depend on `Tier`'s own ordinal. |
| `rule` | string | yes | The `reason_code` (a `CheckId` value, e.g. `"bounds"`, `"cap_value"`) on that same `PROPOSED` row (`actions_audit.reason_code`, `audit.py:301`). |
| `params` | object | yes | `ActionRequest.params` (`models.py:610`), with every path named in `Policy.sensitive_params` (new, §2) replaced per §3, and every number rendered per §4. |
| `proposed_by` | string or null | yes (key always present) | `approvals.proposed_by` (`approvals.py:153,207`). |
| `cost_eur` | string | yes | `ActionRequest.cost_eur` (`Decimal`, `models.py:614`), rendered per §4 — never omitted: the field's own default is `Decimal(0)`, rendered `"0"`. |
| `created_at` | string | yes | `approvals.created_at` (`approvals.py:203`), re-rendered per §5. |
| `expires_at` | string | yes | `approvals.expires_at` (`approvals.py:204`), re-rendered per §5. |
| `policy_version` | string | yes | The same `PROPOSED` row's `actions_audit.policy_version` (`audit.py:312`, stamped from `policy_current` at decision time, `audit.py:551,707`) — the same value already carried as a bound-permit claim (`bound_permit.py:112-113`), not a second scheme. |

Every `PROPOSED` row cited above is the PROPOSED row written when the approval was created — `approvals.proposed_audit_id()`'s own earliest-row read (`approvals.py:672-689`), never a later `PROPOSED` row a resumed propose call under the same `approval_id` can add (`decision.py:1340-1454`).

No other member. A field not listed here never appears in a packet, in
`/1` or in any later format that keeps calling itself `/1` — see
"Versioning".

## 2. `sensitive_params` (0.13 schema change)

`Policy` gains `sensitive_params: list[str] = []`, the same dotted-path
*shape* as `UntrustedParams` (`models.py:376-384`) — each entry a
`.`-separated path of JSON object keys into `params` — but a different
*rule*: `untrusted_params` only ever matters when the caller also marks the
path in `ActionRequest.untrusted` (`decision.py:852-857`); `sensitive_params`
has no caller half. The policy alone decides which paths are sensitive for
this action type, unconditionally — the same param path is sensitive on
every request, not only on a request the caller happens to flag.

Path resolution, stated here because nothing in this codebase resolves a
dotted path into a value today (`untrusted_params` only ever compares path
*strings*, never walks one): each `.`-separated segment is an exact object
key, applied to `params` left to right. Arrays are out of scope for `/1` — a
path whose resolution would have to pass through a list segment simply does
not match. A path that does not resolve (a missing key, or a non-object
value at a non-final segment) matches nothing, and nothing is replaced —
never an error, never a reason to drop the member or the packet: there is no
value there to protect, so there is nothing to leak either.

## 3. Redacting a sensitive value

Where a `sensitive_params` path resolves, the packet's own copy of `params`
carries, at that path, an object with exactly these two members instead of
the real value:

| Member | Type | Required |
|---|---|---|
| `onedoor_redacted` | boolean | yes, literal `true` |
| `digest` | string | yes |

`digest` is `"sha-256=:" + BASE64(SHA256(domain_tag \|\| 0x00 \|\| JCS(value))) + ":"`
— the same recipe `action_digest` already uses (`permit/action.py:12-25`),
with domain tag `aadp:approval-param:v1` (new; parallel to and distinct from
`action_digest`'s own `aadp:action:v1`) and `value` the exact JSON value that
would otherwise sit at that path, already rendered per §4 if it is a number.
`JCS` is `onedoor.permit.jcs.canonical_bytes`, unchanged — it accepts any of
its allowed top-level types, not only an object, so a bare string or integer
digests directly. When the sensitive value itself is an object or array, every
number anywhere inside it — at any depth — is rendered per §4 first, the same
as everywhere else in the packet; the digest is then taken over that fully
rendered structure, never over one holding an un-rendered `Decimal` or a float.
A verifier who is independently told the plaintext recomputes this digest over
that same rendering and compares.

## 4. Numbers

`permit/jcs.py` refuses a float outright (`NotCanonicalizable`,
`jcs.py:73-78`) and has no concept of a `Decimal` at all — every number that
reaches it must already be a JSON integer or a string. This format carries
the same rule `permit/jcs.py`'s own module docstring states for a bound
permit's action object, consistent with 0.13's `parse_float=Decimal`
(`approvals.py:142`, `models.py:586-588`): **every integer stays a JSON
integer; every non-integer quantity — anything that was ever a `Decimal` —
is a JSON string holding its exact decimal text**, rendered by
`onedoor._vendor.canonical.canon_decimal()` (`_vendor/canonical.py:40-58`,
e.g. `Decimal("1234.50")` → `"1234.5"`). Reusing `canon_decimal` here is
reusing a value-rendering helper, not the ACJ v2 canonicalization or digest
scheme it lives beside — the packet's own digest (§6) never calls
`_vendor.canonical.digest_obj`. A float never reaches this format at all:
every ingress path that could produce one already converts it to `Decimal`
before `ActionRequest` accepts it (`models.py:586-588`).

`canon_decimal` exists precisely to erase authored-scale differences
(`_vendor/canonical.py:43-46`): two decimal texts of the same magnitude but
different scale — `Decimal("250.00")` and `Decimal("250")` alike — render to
the identical string `"250"` and so digest identically, **by design**. The
packet's bytes depend only on a quantity's magnitude, never on how many
trailing zeros the caller happened to type.

**Within `params`, this rule only ever touches a value that was ingested as
a number.** 0.13's `parse_float=Decimal` hook applies to the whole incoming
request body, so a bare JSON number anywhere in `params` is already a
`Decimal` by the time `ActionRequest` holds it, and is rendered per this
rule like every other quantity in the packet. A JSON **string** in `params`
is not a quantity at all from this format's point of view, whatever text it
holds: it is never parsed, never run through `canon_decimal`, and travels
into the packet exactly as authored. The same two characters, `"1234.50"`,
are two different format inputs depending on which the caller sent: a bare
number renders to `"1234.5"`; a quoted string stays `"1234.50"`. The packet
carries no marker of which happened — a reader who needs to know must
already know the action's own parameter schema, same as for any other
`params` entry. `cost_eur` has no such ambiguity: the model field is always
`Decimal` (`models.py:614`), never a free-form caller-chosen JSON type, so
it is unconditionally rendered per this rule in every packet, including a
whole-number cost — `cost_eur: Decimal("250.00")` renders `"250"`, never
`"250.00"`.

**Integer range.** `permit/jcs.py` places no bound on an integer at all: its
`int` branch (`jcs.py:66-67`) is a bare `return value`, and `json.dumps`
then renders whatever Python `int` it is given as that int's exact decimal
digits — arbitrary precision, no range check, no error — for any integer
member (`approval_id`, or an integer-valued `params` entry) of any magnitude,
including one outside ±(2^53-1) (the largest integer an IEEE-754 double, and
so a JSON number parsed by `JSON.parse` in JavaScript, still represents
exactly). The spec follows the code: this format places no range limit on an
integer member either. A verifier built on a JSON-number-as-double parser
cannot represent such a value exactly even though the canonical bytes
themselves are well-formed; onedoor's own producer and verifier, both
Python, are unaffected since Python's `int` is itself arbitrary precision.

## 5. Times

Every packet timestamp is RFC 3339, UTC, the `Z` designator, full seconds,
with shortest-exact fractional seconds when the underlying instant actually
carries them — `onedoor._vendor.canonical.canon_datetime()`'s own rendering
rule (`_vendor/canonical.py:61-70`), reused as a value-renderer only, same as
§4. This is **not** the same text `onedoor.store.clock.to_iso()` stores
(`clock.py:18-20`): that form keeps microseconds and a numeric `+00:00`
offset. `created_at`/`expires_at` are read from the stored column via
`from_iso()` and re-rendered through `canon_datetime()` before they enter the
packet, so the packet's bytes depend only on the instant, never on which of
two equivalent textual forms the database happened to store.

## 6. The digest

```
packet_digest = "sha-256=:" + BASE64(SHA256(domain_tag || 0x00 || JCS(packet))) + ":"
domain_tag    = b"aadp:approval-packet:v1"
JCS           = onedoor.permit.jcs.canonical_bytes
```

Over the eleven-member object of §1 as a whole, values already rendered per
§§2-5. The same structural recipe as `action_digest`
(`permit/action.py:12-25`), a new, separate domain tag so the two can never
collide on a similar-shaped object — never `_vendor.canonical.digest_obj`
(ACJ v2), which backs `resume_digest`, `mandate.core_digest` and receipts, an
internal convention this format does not use.

`JCS` sorts object keys by code point and refuses outright, rather than
canonicalizing, any packet holding a key with a character outside the Basic
Multilingual Plane: such a key would sort differently under RFC 8785's own
UTF-16-code-unit rule (§3.2.3) than under code point order, and this
implementation does not reproduce that rule for surrogate pairs. A second
implementation must refuse the same packets, not silently sort them by code
point.

`JCS` names RFC 8785 as this format's canonicalization, and RFC 8785 itself
requires its input to already be I-JSON (RFC 7493) — whose section 2.3
forbids a duplicate member name outright. A packet whose JSON holds a
duplicate member name, at any depth, is refused; not a gap this format
leaves open, but RFC 8785's own precondition, unmet.

## 7. What travels beside the digest, never inside the packet

Four values, carried on the decision that resolves the approval (approve or
deny), never as packet members:

- **`packet_format`** — string, always `"onedoor-approval-packet/1"` when
  `packet_digest` is set. Duplicates the packet's own `format` member
  on purpose: a verifier holding only the digest and this value knows which
  schema to check against without first trusting or even having the packet
  bytes.
- **`basis`** — exactly `"presented"` or `"stated_by_caller"`, or omitted
  entirely. Derived from `channel`, never asserted independently:
  `"stated_by_caller"` wherever `channel == "library"`, `"presented"` for
  `"key"`/`"link"`, and omitted when `channel` itself is `None` -- a
  decision with no recorded channel asserts no basis rather than
  defaulting to `"presented"` (`approvals.py:462-481`; design note §6).
  `"presented"` attests only that the approving decision came through a
  channel that presents (`key`/`link`); it does not attest that the
  packet's own content reached the approver's eyes, which nothing asserts
  until something draws a page and names itself in `renderer`.
- **`renderer`** — string, `"<name>/<version>"` (the same `name/version`
  shape as `format` itself, `SNAPSHOT_SCHEMA`, and `RESUME_DIGEST_KIND`),
  naming whatever actually drew the page the approver saw, e.g.
  `"onedoor-studio-approval-view/1"`. Present only when something drew a
  page; a `"stated_by_caller"` decision has none and omits it (next point).
- **`packet_digest`** itself.

**Export, decision rows, the permit claim.** All four live beside
`request_digest`/`approval_ref_status` wherever those already travel:
the `approvals` row, each decision row the approval reaches
(`guardrail/audit.py`), the signed permit as a new claim named
`packet_digest` (parallel to `action_digest`; `policy_version` and `tier`
already exist as claims and are not re-asserted a second time there,
`bound_permit.py`), and the export (`onedoor/export.py`,
`docs/EXPORT.md`). **Each of the four is omitted from the export line
entirely, never written as `null`, whenever it is unset** — exactly
`resumes_audit_id`'s own stated rule (`docs/EXPORT.md:79`): an unqualified
inclusion would change every existing row's `decision_digest` the moment
the column existed.

## 8. `deny` gains `channel`

`approvals.deny()` (`approvals.py:653-669`) takes no `channel` today;
`cas_approve` already does (`"key" | "link" | "library"`,
`approvals.py:426-434,462-476`). `deny` gains the identical parameter, same
three values, same meaning, so `basis` (§7) is recorded the same way on
both the approve path and the deny path — a denial made through a caller's
own interface is `"stated_by_caller"` exactly as an approval made the same
way is.

## 9. Versioning: how `/2` happens

`format` is itself a packet member and is itself digested (§6) — the format
id is part of what `packet_digest` attests to, not metadata bolted on
afterward. Any change to the member set, a member's type, the redaction rule
(§3), the number or time rendering rules (§§4-5), or the digest recipe
itself (§6) is a different format, needs a new id
(`onedoor-approval-packet/2`), and — domain separation being the reason
`permit/jcs.py` tags its output at all — a new domain tag (not
`aadp:approval-packet:v1`). `/1`'s own member table, rules and digest recipe
never change under that name; a verifier that only understands `/1` keeps
verifying every `/1` packet correctly forever, whatever `/2` later adds. The
same discipline `SNAPSHOT_SCHEMA` (`policy_loader.py:263`) and
`RESUME_DIGEST_KIND` (`approvals.py:37`) already follow: a new value for a
changed shape, never a mutated meaning under the old one.

Adding a new value *beside* the digest (§7) — a new `renderer`, a new
`channel`/`basis` pair — is not itself a reason for `/2`: those travel next
to the digest precisely so they can move independently of the packet's own
frozen contents. `/2` is for the eleven members themselves, or the bytes
`packet_digest` is taken over.

## 10. Golden vectors

[`approval-packet-v1.vectors.json`](approval-packet-v1.vectors.json) carries
twelve packets — plain (V01); a sensitive param (V02); a non-integer number
authored as a number (V03); non-ASCII text (V04); a `stated_by_caller`
decision (V05); an integer outside ±(2^53-1) (V06); a nested sensitive path
(V07); a sensitive decimal authored as a number (V08); `proposed_by` null
(V09); a sensitive path that doesn't resolve (V10); a timestamp with
fractional seconds (V11); the same decimal text as V03's, `"1234.50"`,
authored as a string instead and left untouched (V12) — each with its exact
canonical JSON bytes (`JCS(packet)`, §6) and its `packet_digest`, every
quantity in it (`cost_eur` always; a `params` number wherever one appears)
produced from an authored `Decimal` or JSON string through the real
`onedoor.permit.jcs.canonical_bytes`, `onedoor._vendor.canonical.canon_decimal`
and `hashlib.sha256`, never typed in by hand. Each vector with a `params`
decimal (V03, V08, V12) states beside the packet whether it was authored as
a JSON number or a JSON string. `onetrace-verify` tests against these same
files.

The same file's `negative_vectors` carries ten packets a reader must refuse,
apart from the twelve above, each as `packet_text` (raw JSON text, not a
parsed object -- some of these cases only exist in text) and the exact code
`check_approval_packet_v1.classify_packet` must return: one byte changed
against its own recorded digest, `digest-mismatch` (N01, §6); `cost_eur`
and `created_at` each authored as a JSON number where §§1/4 and §§1/5
require a string, both `malformed:<member>` (N02, N03); a duplicate member
name at depth, `malformed:duplicate-key` (N04, §6 — RFC 8785 requires
I-JSON, RFC 7493 §2.3); a `packet_digest` in the wrong form — `sha256:` hex,
unpadded base64, and 31 bytes — each `malformed:packet_digest` (N05-N07, §6);
an unknown `format` value, `unsupported-format` (N08, §7 — a later format,
not a broken packet); a `format` that is not a string at all,
`malformed:packet_format` (N09, §7); and the key pair U+E000/U+1F600
(30zzo) in `params`, which sorts one way by code point and the other way by
UTF-16 code unit, `not-canonicalizable` (N10, §6).
