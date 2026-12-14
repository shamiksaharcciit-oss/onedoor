"""The bytes `actions_audit.row_hash` is computed over (ND-001 / C1).

**The normative definition is `docs/row-preimage.md`.** This module implements it;
that document defines it, in words an implementer with no access to this file can
build from (P2-06). `tests/guardrail/test_row_preimage.py` holds a second
implementation written from the document rather than from this code — because an
implementation that agrees with itself has proved nothing, and the only way to find
out whether a definition is a definition is to have someone else build from it.

**Frozen from the first chained row**. An append-only table
cannot be re-hashed: the triggers forbid `UPDATE`, so there is no migration that fixes
a defect here. That is why the encoding is adversarial rather than convenient —
`params_json` is *received* data, and a caller may be actively trying to make two
different rows produce one digest.

The shape, in one paragraph
---------------------------
A magic string for domain separation, then every field in a fixed order, each written
as either a single ABSENT tag (SQL NULL — no statement was made) or a PRESENT tag
followed by an 8-byte big-endian length and the bytes themselves. **NULL and the empty
string differ in their first byte**, which is the one this whole file exists to
protect: `budget_json` NULL means *no budget was owed* and `""` would mean *a budget
was produced and it was empty* — two different facts, never collapsed.

On "follow the vendored artifact's convention"
----------------------------------------------
Follow the vendored `rederivable-manifest`'s uid-preimage convention
and extend it explicitly where the row's field set needs more. **The artifact
carries no length-prefix dialect at all** — checked, not assumed: no `struct`, no
`to_bytes`, no packing anywhere in it. Its six frozen rules cover decimals, datetimes,
strings, JSON, digests and the RFC 6962 Merkle construction. So the extension here is
the entire encoding, written down in `docs/row-preimage.md` §1, and
built on the one byte-level discipline the artifact *does* ratify: rule 6's
domain-separation tag bytes. Saying so beats quietly implying a dialect was followed.
"""

from __future__ import annotations

import hashlib
import sqlite3

VERSION_1 = "onedoor/row-preimage/1"
VERSION_2 = "onedoor/row-preimage/2"
VERSION_3 = "onedoor/row-preimage/3"
VERSION_4 = "onedoor/row-preimage/4"
VERSION_5 = "onedoor/row-preimage/5"
VERSION_6 = "onedoor/row-preimage/6"
VERSION_7 = "onedoor/row-preimage/7"
VERSION_8 = "onedoor/row-preimage/8"
VERSION_9 = "onedoor/row-preimage/9"
CURRENT_VERSION = VERSION_9
"""The newest version, and what a row carrying `/9`'s field is sealed under. Since `/9`
a new row is sealed under the version its own fields need (`version_for`), not always
this one: see `/9` below.

`/2` adds `approval_ref_status` to the hash (ND-009): the field records *why*
an approval did or did not authorise an action, so flipping `expired` to `honored` is
exactly the edit a chain exists to catch. It could not be excluded.

`/3` adds `evaluation_trace_json` (the design note for this version walks the
consequence chain in full): the trace is the stated justification for a verdict's
reason code, so editing a `fail` entry to `pass` after the fact is exactly the same
class of edit `approval_ref_status` guards against. Left dark when the trace column
itself was added (migration `0019`) deliberately, because a version bump was not a
call to make in that same change; this is that bump, made on its own.

`/4` adds `resumes_audit_id` (migration `0025`): the audit id of the PROPOSED
row a resumption's own row resolves, or (0.13) a plain deny's own new decision
row resolves, is exactly the kind of fact this chain exists to protect once it
is written -- an attacker rewriting which PROPOSED row a row claims to
resolve is the same class of edit as flipping a reason code.

`/5` adds `decide_principal` (migration `0029`): the keyed fingerprint of
the decide key that received a permit is the evidence `/v1/report` trusts to
refuse every OTHER key -- an attacker who could edit it after the row was
sealed could rewrite who is allowed to report the permit, the same class of
edit `approval_ref_status` guards against for an approval. Not excluded: it
is set in the same `INSERT` as every other column here, with nothing circular
or chronologically later about it, which is what the `EXCLUDED` entries below
all share and this does not.

`/6` adds `resume_digest_expected` and `resume_digest_actual` (migration
`0031`), together, one bump: both are set in the same `INSERT`, on the same
row, for the same reason -- the evidence a `resume_request_mismatch` denial
states. An attacker who could edit either after the row was sealed could
erase the record that a resume's rebuilt request diverged from what it would
have reused, or fabricate a divergence that never happened; the same class of
edit the chain exists to catch.

`/7` adds `permit_jti` (migration `0032`): the bound permit's own `jti`,
minted independently and recorded on the intent row it belongs to. An
attacker who could edit it after the row was sealed could rewrite which
permit a row's issuance maps to, the same class of edit `decide_principal`
guards against for who may report one. Not excluded, for the same reason:
set in the same `INSERT`, nothing circular or later about it.

`/8` adds `resume_key_principal_mismatch` (migration `0051`): the one place
a resume-by-key lookup's own cross-principal finding survives, now that the
lookup itself hides it from the caller entirely. An attacker who could edit
it after the row was sealed could erase the evidence that a differently
-principaled caller once presented this exact resume key, the same class of
edit `resume_digest_expected`/`resume_digest_actual` guard against for a
mismatched resume. Not excluded, for the same reason: set in the same
`INSERT`, nothing circular or later about it.

`/9` adds `agent_identity_json` (migration `0065`, onedoor 0.16): the outside identity an
admin bound to the decide key, copied into the row from the key store at decide time.
An attacker who could edit it after the row was sealed could rewrite which agent a
decision is recorded as made for. **Chosen per row:** a row with the field set is sealed
`/9`; a row without it is sealed `/8`, byte for byte as before, so every row a deployment
without bindings writes keeps its 0.15 hash and its `decision_digest`. A `/9` row never
has the field absent, and an `/8` row never has it set.
"""

MAGIC = CURRENT_VERSION.encode("ascii")
"""The newest version's magic string. Since `/9` it is not what seals every row: each row
is sealed by its own version, chosen row by row (`version_for`), and that version's
string is the row's magic -- domain separation, and the AUTHORITATIVE version statement.

The version lives *inside* the preimage, which is what makes the `preimage_version`
column a self-authenticating hint rather than a second source of truth: a row claiming
`/1` in its hint but sealed under `/2` fails verification under the version it names.
A lying hint produces detection, not confusion.
"""

ABSENT = b"\x00"
"""SQL NULL: no statement was made. A tag with no payload, never a zero-length value."""

PRESENT = b"\x01"
"""A value follows, as an 8-byte big-endian length and then that many bytes."""

LENGTH_BYTES = 8
"""Fixed width, so there is no varint to disagree about and no terminator to escape.
Eight bytes exceeds anything SQLite can store, so this never has to change."""

GENESIS_PREV_HASH = "0" * 64
"""An affirmative in-band statement that no predecessor exists,
which leaves NULL exactly one meaning."""

FIELD_ORDER_V1: tuple[str, ...] = (
    "seq",
    "prev_hash",
    "request_id",
    "kind",
    "parent_id",
    "action_type",
    "source",
    "params_json",
    "decision",
    "reason_code",
    "nominal_tier",
    "effective_tier",
    "detail",
    "connector_ok",
    "error",
    "payload_json",
    "approval_id",
    "undo_until",
    "undo_of",
    "created_at",
    "policy_version",
    "protocol",
    "budget_json",
    "outcome",
    "params_provenance",
    "payload_provenance",
    "malformed_kind",
    "canon_schema",
    "opaque_class",
)
"""The `/1` order, kept because rows sealed under it can never be re-hashed.

Fixed forever. **Reordering is a new preimage version, not a refactor.**
"""

FIELD_ORDER_V2: tuple[str, ...] = (*FIELD_ORDER_V1, "approval_ref_status")
"""`/2` appends rather than inserts, so a reader diffing the two sees one addition.

`approval_ref_status` is hashed because it is the evidence for *why* an approval did or
did not authorise this action.
"""

FIELD_ORDER_V3: tuple[str, ...] = (*FIELD_ORDER_V2, "evaluation_trace_json")
"""`/3` appends rather than inserts, same precedent as `/1` -> `/2`.

`evaluation_trace_json` is hashed because it is the stated justification for the
verdict's own reason code (see the design note for this version).
"""

FIELD_ORDER_V4: tuple[str, ...] = (*FIELD_ORDER_V3, "resumes_audit_id")
"""`/4` appends rather than inserts, same precedent as `/2` -> `/3`.

`resumes_audit_id` is hashed because it is the fact a row makes about itself
-- which PROPOSED row it resolves (see the design note for this version).
"""

FIELD_ORDER_V5: tuple[str, ...] = (*FIELD_ORDER_V4, "decide_principal")
"""`/5` appends rather than inserts, same precedent as `/3` -> `/4`.

`decide_principal` is hashed because it is the evidence `/v1/report` trusts to
refuse a report from any decide key but the one that received the permit (see
the design note for this version).
"""

FIELD_ORDER_V6: tuple[str, ...] = (
    *FIELD_ORDER_V5,
    "resume_digest_expected",
    "resume_digest_actual",
)
"""`/6` appends rather than inserts, same precedent as `/4` -> `/5`, two fields at
once: both are the evidence one `resume_request_mismatch` denial states, set
together in the same row (see the design note for this version).
"""

FIELD_ORDER_V7: tuple[str, ...] = (*FIELD_ORDER_V6, "permit_jti")
"""`/7` appends rather than inserts, same precedent as `/5` -> `/6`.

`permit_jti` is hashed because it is the fact an intent row makes about which
bound permit it issued (see the design note for this version).
"""

FIELD_ORDER_V8: tuple[str, ...] = (*FIELD_ORDER_V7, "resume_key_principal_mismatch")
"""`/8` appends rather than inserts, same precedent as `/6` -> `/7`.

`resume_key_principal_mismatch` is hashed because it is the one surviving
record of a cross-principal resume-key lookup, now that the lookup itself
answers the caller as though it found nothing (see the design note for this
version).
"""

FIELD_ORDER_V9: tuple[str, ...] = (*FIELD_ORDER_V8, "agent_identity_json")
"""`/9` appends rather than inserts, same precedent as `/7` -> `/8`.

`agent_identity_json` is hashed because it is the fact a row states about which agent the
decision was made for (see `/9` above). Only rows that carry it are sealed `/9`.
"""

FIELD_ORDER = FIELD_ORDER_V9
"""What `row_hash()` uses by default: the current version's order."""

FIELD_ORDERS: dict[str, tuple[str, ...]] = {
    VERSION_1: FIELD_ORDER_V1,
    VERSION_2: FIELD_ORDER_V2,
    VERSION_3: FIELD_ORDER_V3,
    VERSION_4: FIELD_ORDER_V4,
    VERSION_5: FIELD_ORDER_V5,
    VERSION_6: FIELD_ORDER_V6,
    VERSION_7: FIELD_ORDER_V7,
    VERSION_8: FIELD_ORDER_V8,
    VERSION_9: FIELD_ORDER_V9,
}
"""Every version this build can verify.

`verify_chain()` walks a chain by looking each row's version up here, so a ledger whose
rows transition `/2` to `/3` at a recorded point re-derives end to end. `prev_hash`
links are unaffected by a version change -- each row hashes the previous row's
`row_hash`, whatever produced it -- which is what removes the "impossible after the
first deployer enables chaining" cliff permanently. Today's bump is the last
that needed the everything-off window.
"""

EXCLUDED: dict[str, str] = {
    "id": (
        "assigned by the INSERT, and the triggers forbid UPDATE, so row_hash must "
        "exist before the row does -- which is why `seq` is the chain's ordinal"
    ),
    "row_hash": "it is the output",
    "sig": "ND-015 signs the row hash; a signature inside its own preimage is circular",
    "key_id": "ND-015, with `sig`",
    "alg": "ND-015, with `sig`",
    "e_digest": "ND-017 computes it FROM the row",
    "i_digest": "ND-017 computes it FROM the row",
    "t_digest": "ND-017 computes it FROM the row",
    "v_digest": "ND-017 computes it FROM the row",
    "preimage_version": (
        "a self-authenticating HINT, not the authority: the version lives inside the "
        "preimage as its magic string, so a row whose hint disagrees with how it was "
        "sealed fails verification under the version it names. Excluded because a "
        "hashed version field would have to be known before choosing the version that "
        "hashes it"
    ),
    "anchor_ref": (
        "assigned after anchoring, which happens only after verification, "
        "so it is later than the hash by construction"
    ),
    "untrusted_matched_json": (
        "a 0.11 feature's own receipt member, deliberately outside the frozen "
        "preimage this version seals -- the same reason every 0.11 feature's new "
        "columns stay out of it: each is an addition a 0.10.x reader already "
        "ignores, not a new obligation on a verifier that has never heard of it. "
        "Bumping the preimage version per feature release would make every one of "
        "them a breaking change instead of the additive one each is meant to be"
    ),
    "unlisted_matched_json": (
        "a 0.15 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "sequence_events_considered": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "sequence_rule_matched": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "sequence_history_incomplete": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "plan_ref": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "plan_consumed_count_after": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "plan_consumed_amount_after": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "approvers_json": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "escalated_to": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "escalated_at": (
        "a 0.11 feature's own receipt member, the same reason and the same "
        "treatment as untrusted_matched_json just above"
    ),
    "resume_thread_id": (
        "a 0.12 feature's own receipt member (migration 0054), the same reason "
        "and the same treatment as untrusted_matched_json just above"
    ),
    "resume_tool_call_id": (
        "a 0.12 feature's own receipt member (migration 0054), the same reason "
        "and the same treatment as untrusted_matched_json just above"
    ),
    "packet_digest": (
        "a 0.13 feature's own receipt member (migration 0056), the same reason "
        "and the same treatment as untrusted_matched_json just above"
    ),
    "packet_format": (
        "a 0.13 feature's own receipt member (migration 0056), the same reason "
        "and the same treatment as untrusted_matched_json just above"
    ),
    "basis": (
        "a 0.13 feature's own receipt member (migration 0056), the same reason "
        "and the same treatment as untrusted_matched_json just above"
    ),
    "renderer": (
        "a 0.13 feature's own receipt member (migration 0056), the same reason "
        "and the same treatment as untrusted_matched_json just above"
    ),
}
"""Every column NOT in the preimage, each with the reason.

`tests/guardrail/test_row_preimage.py` asserts every column of `actions_audit` is in
`FIELD_ORDER` or here, so a migration that adds a column fails until someone classifies
it deliberately. A column that silently fell outside the hash would be a field an
attacker could edit without breaking the chain, and it would look complete in review.
"""


def _field_bytes(value: object) -> bytes | None:
    """The octets a column contributes, or None for SQL NULL.

    No normalisation happens here, and that is deliberate rather than laziness: a
    generated column was canonicalised when it was WRITTEN -- `budget_json` through
    the canonical renderer, decimals through `canon_decimal` -- and a received column
    was frozen verbatim at ingress under E10. The preimage seals what the row holds,
    exactly. Re-rendering anything here would mean the sealed bytes and the stored
    bytes could differ, which is the one thing a receipt may never allow.
    """
    if value is None:
        return None
    if isinstance(value, bytes):
        return value
    if isinstance(value, bool):
        # Before the int branch: bool is a subclass of int, and `True` must render as
        # `1` rather than as `True`.
        return b"1" if value else b"0"
    if isinstance(value, int):
        return str(value).encode("ascii")
    if isinstance(value, str):
        return value.encode("utf-8")
    raise TypeError(
        f"a column of type {type(value).__name__} reached the preimage; every column "
        f"must have a declared byte form (docs/row-preimage.md §3)"
    )


def encode_field(value: object) -> bytes:
    """One field: an ABSENT tag, or PRESENT + 8-byte big-endian length + bytes."""
    raw = _field_bytes(value)
    if raw is None:
        return ABSENT
    return PRESENT + len(raw).to_bytes(LENGTH_BYTES, "big") + raw


def preimage(values: dict[str, object], version: str = CURRENT_VERSION) -> bytes:
    """The full preimage for a row, given its column values.

    Takes a mapping rather than a `sqlite3.Row` so the writer can compute a hash for a
    row that does not exist yet -- which it must, because the row cannot be updated
    after insertion.
    """
    order = FIELD_ORDERS.get(version)
    if order is None:
        raise KeyError(
            f"unknown preimage version {version!r}; this build can verify {sorted(FIELD_ORDERS)}"
        )
    missing = [name for name in order if name not in values]
    if missing:
        raise KeyError(f"preimage is missing declared fields: {missing}")
    return version.encode("ascii") + b"".join(encode_field(values[name]) for name in order)


def version_for(values: dict[str, object]) -> str:
    """The version a new row is sealed under: `/9` when it carries `agent_identity_json`,
    `/8` otherwise -- so a row with no agent identity is sealed exactly as 0.15 sealed it."""
    return VERSION_9 if values.get("agent_identity_json") is not None else VERSION_8


def row_hash(values: dict[str, object], version: str = CURRENT_VERSION) -> str:
    """SHA-256 of the preimage, lowercase hex (artifact rule 5)."""
    return hashlib.sha256(preimage(values, version)).hexdigest()


def version_of(row: sqlite3.Row) -> str:
    """Which version sealed this row, from its hint.

    Absent means `/1`: rows written before the hint column existed were sealed under
    the only version there was. The same absent-means-the-earlier-thing rule as an
    unstamped `protocol` column meaning `aadp/0.1`.
    """
    keys = row.keys()
    if "preimage_version" not in keys or row["preimage_version"] is None:
        return VERSION_1
    return str(row["preimage_version"])


def values_from_row(row: sqlite3.Row, version: str = CURRENT_VERSION) -> dict[str, object]:
    """The preimage inputs read back off a stored row, for verification."""
    order = FIELD_ORDERS.get(version, FIELD_ORDER)
    keys = row.keys()
    return {name: (row[name] if name in keys else None) for name in order}


def row_hash_of(row: sqlite3.Row) -> str:
    """Recompute a stored row's hash under the version the row itself names."""
    version = version_of(row)
    return row_hash(values_from_row(row, version), version)
