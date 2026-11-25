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
e.g. `Decimal("1234.50")` → `"1234.50"`). Reusing `canon_decimal` here is
reusing a value-rendering helper, not the ACJ v2 canonicalization or digest
scheme it lives beside — the packet's own digest (§6) never calls
`_vendor.canonical.digest_obj`. A float never reaches this format at all:
every ingress path that could produce one already converts it to `Decimal`
before `ActionRequest` accepts it (`models.py:586-588`).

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

## 7. What travels beside the digest, never inside the packet

Four values, carried on the decision that resolves the approval (approve or
deny), never as packet members:

- **`packet_format`** — string, always `"onedoor-approval-packet/1"` when
  `packet_digest` is set. Duplicates the packet's own `format` member
  on purpose: a verifier holding only the digest and this value knows which
  schema to check against without first trusting or even having the packet
  bytes.
- **`basis`** — exactly `"presented"` or `"stated_by_caller"`. Derived from
  `channel`, never asserted independently: `"stated_by_caller"` wherever
  `channel == "library"`, `"presented"` for `"key"`/`"link"`
  (`approvals.py:462-476`; design note §6).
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
eleven packets — plain (V01); a sensitive param (V02); a non-integer number
(V03); non-ASCII text (V04); a `stated_by_caller` decision (V05); an integer
outside ±(2^53-1) (V06); a nested sensitive path (V07); a sensitive decimal
(V08); `proposed_by` null (V09); a sensitive path that doesn't resolve (V10);
a timestamp with fractional seconds (V11) — each with its exact canonical
JSON bytes (`JCS(packet)`, §6) and its `packet_digest`, computed by running
this checkout's own `onedoor.permit.jcs.canonical_bytes` and
`hashlib.sha256`, not by hand. `onetrace-verify` tests against these same
files.
