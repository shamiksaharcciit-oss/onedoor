"""A second, independent implementation of the approval-packet-v1 format
(docs/approval-packet-v1.md), written from RFC 8785 and that file's own
text alone. Imports nothing from onedoor -- standard library only -- so a
bug the real `onedoor.permit.jcs`, `onedoor.permit.approval_packet` and
`onedoor._vendor.canonical` all happen to share would still be caught.

Every later round-trip test in this suite reuses this module rather than
writing its own copy of the canonicalization: the checking side never calls
the producer it exists to distrust, for this or any later check.

Usage as a script: python -I check_approval_packet_v1.py <vectors.json>
(exit 0 = every vector's packet_digest, canonical_bytes and, where
present, redacted_value_digest and decision/basis all match).
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

PACKET_DOMAIN_TAG = b"aadp:approval-packet:v1"
PARAM_DOMAIN_TAG = b"aadp:approval-param:v1"
FORMAT_CONST = "onedoor-approval-packet/1"


class NotCanonicalizable(ValueError):
    """A value this checker refuses to canonicalize -- a float, or (section 6,
    as `0665928` states it) an object key with a character outside the Basic
    Multilingual Plane, since such a key would sort differently under RFC
    8785's own UTF-16-code-unit rule than under the code-point order this
    module otherwise uses."""


class DuplicateMember(ValueError):
    """A JSON object, at any depth, names the same member twice. Section 6's
    digest recipe names RFC 8785 as its canonicalization, and RFC 8785 itself
    requires its input to already be I-JSON (RFC 7493), whose section 2.3
    forbids a duplicate member name outright. Not a spec gap: refused here,
    at the one place a packet's raw JSON text is parsed, rather than silently
    resolved the way `json.loads` resolves it by default (last value wins)."""


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """`json.loads`'s `object_pairs_hook`: fires for every JSON object this
    parse encounters, at any depth, so a duplicate member anywhere in a
    packet's text is caught here, not only at the top level."""
    seen: set[str] = set()
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in seen:
            raise DuplicateMember(f"duplicate member {key!r}")
        seen.add(key)
        result[key] = value
    return result


MEMBERS = frozenset(
    {
        "format",
        "approval_id",
        "action_type",
        "tier",
        "rule",
        "params",
        "proposed_by",
        "cost_eur",
        "created_at",
        "expires_at",
        "policy_version",
    }
)

_SHORT_ESCAPES = {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _escape_string(text: str) -> str:
    out = ['"']
    for ch in text:
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch in _SHORT_ESCAPES:
            out.append(_SHORT_ESCAPES[ch])
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _render(value: object) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float):
        raise NotCanonicalizable("a float never reaches this format (Section 4)")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return _escape_string(value)
    if isinstance(value, list):
        return "[" + ",".join(_render(v) for v in value) + "]"
    if isinstance(value, dict):
        for k in value:
            if any(ord(ch) > 0xFFFF for ch in k):
                raise NotCanonicalizable(
                    f"object key {k!r} contains a character outside the Basic "
                    f"Multilingual Plane; refused per section 6, not sorted"
                )
        # RFC 8785 3.2.3: member names sorted by UTF-16 code unit. Comparing
        # each key's UTF-16 big-endian bytes lexicographically gives the same
        # order, since every code unit is the same fixed width (2 bytes) in
        # that encoding, including each half of a surrogate pair -- unreached
        # for any key this checker actually sorts, since one outside the BMP
        # is refused above first, the same restriction `permit/jcs.py` applies.
        keys = sorted(value, key=lambda k: k.encode("utf-16-be"))
        return "{" + ",".join(_escape_string(k) + ":" + _render(value[k]) for k in keys) + "}"
    raise TypeError(f"not a JCS-representable value: {type(value)!r}")


def canonical_bytes(value: object) -> bytes:
    """RFC 8785 JCS, restricted to the types this format ever carries --
    object, array, string, boolean, null, integer -- never a float, which
    Section 4 forbids outright."""
    return _render(value).encode("utf-8")


def digest(tag: bytes, value: object) -> str:
    """Section 6's own recipe, generalized over the domain tag -- the same
    one Section 3 reuses for a redacted value's own digest."""
    raw = hashlib.sha256(tag + b"\x00" + canonical_bytes(value)).digest()
    return "sha-256=:" + base64.b64encode(raw).decode("ascii") + ":"


def validate_digest_form(text: str) -> bool:
    """Section 6's own recipe is `"sha-256=:" + BASE64(32 raw bytes) + ":"`.
    True only for exactly that form: the `sha-256=:`/`:` wrapping, standard
    (padded) base64 alphabet, decoding to exactly 32 bytes, and re-encoding
    back to the same text -- which a correctly-padded, canonically-encoded
    32-byte digest always does, and an unpadded or otherwise non-canonical
    base64 string does not."""
    if not text.startswith("sha-256=:") or not text.endswith(":"):
        return False
    b64 = text[len("sha-256=:") : -1]
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        return False
    if len(raw) != 32:
        return False
    return base64.b64encode(raw).decode("ascii") == b64


_STRING_MEMBERS = frozenset(
    {
        "format",
        "action_type",
        "tier",
        "rule",
        "cost_eur",
        "created_at",
        "expires_at",
        "policy_version",
    }
)


def _member_type_ok(member: str, value: object) -> bool:
    """Section 1's member table: every member below is `string` except
    `approval_id` (`integer`), `params` (`object`), and `proposed_by`
    (`string` or `null`)."""
    if member in _STRING_MEMBERS:
        return isinstance(value, str)
    if member == "approval_id":
        return isinstance(value, int) and not isinstance(value, bool)
    if member == "params":
        return isinstance(value, dict)
    if member == "proposed_by":
        return value is None or isinstance(value, str)
    return True  # an unknown member is check_vectors()'s own problem, not this one's


def classify_packet(packet_text: str, *, recorded_digest: str | None = None) -> str | None:
    """Section 6's own refusal codes, in the order a reader actually meets
    them: a malformed digest-wrapper-free, member-type-free, duplicate-free
    packet is `None` -- accepted. Otherwise one of four codes, kept apart
    because a reader acts differently on each:
    `"digest-mismatch"`, `"malformed:<member>"` (including
    `"malformed:duplicate-key"` and `"malformed:packet_digest"`),
    `"unsupported-format"` (section 7: a later format is not a broken
    packet), `"not-canonicalizable"` (section 6, surrogate-pair keys)."""
    try:
        packet = json.loads(
            packet_text, object_pairs_hook=_reject_duplicate_keys, parse_float=Decimal
        )
    except DuplicateMember:
        return "malformed:duplicate-key"

    fmt = packet.get("format") if isinstance(packet, dict) else None
    if not isinstance(fmt, str):
        return "malformed:packet_format"
    if fmt != FORMAT_CONST:
        return "unsupported-format"

    for member in (
        "approval_id",
        "action_type",
        "tier",
        "rule",
        "params",
        "proposed_by",
        "cost_eur",
        "created_at",
        "expires_at",
        "policy_version",
    ):
        if member in packet and not _member_type_ok(member, packet[member]):
            return f"malformed:{member}"

    try:
        canonical_bytes(packet)
    except NotCanonicalizable:
        return "not-canonicalizable"

    if recorded_digest is not None:
        if not validate_digest_form(recorded_digest):
            return "malformed:packet_digest"
        if digest(PACKET_DOMAIN_TAG, packet) != recorded_digest:
            return "digest-mismatch"

    return None


def canon_decimal(value: object) -> str:
    """Section 4: shortest exact fixed-point form -- no exponent, no
    authored scale, "0" for any zero."""
    if isinstance(value, float):
        raise ValueError("a float is never a quantity in this format")
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as e:
        raise ValueError(f"not a decimal: {value!r}") from e
    if d == 0:
        return "0"
    return format(d.normalize(), "f")


def canon_datetime(dt: datetime) -> str:
    """Section 5: RFC 3339, UTC, "Z", full seconds, shortest-exact
    fractional seconds when the instant actually carries them."""
    if dt.tzinfo is None:
        raise ValueError("naive datetime; this format carries only a UTC instant")
    dt = dt.astimezone(UTC)
    base = dt.strftime("%Y-%m-%dT%H:%M:%S")
    if dt.microsecond:
        frac = f"{dt.microsecond:06d}".rstrip("0")
        return f"{base}.{frac}Z"
    return f"{base}Z"


def expected_basis(channel: str | None) -> str | None:
    """Section 7: `"stated_by_caller"` for `"library"`, `"presented"` for
    `"key"`/`"link"`, omitted entirely (never asserted as `None`) when
    `channel` itself is `None`."""
    if channel is None:
        return None
    return "stated_by_caller" if channel == "library" else "presented"


def check_vectors(doc: dict) -> list[str]:
    """One failure string per problem found; empty when every vector in
    `doc["vectors"]` matches its own stated `packet_digest`, `canonical_bytes`
    and, where present, `redacted_value_digest` and `decision`."""
    failures: list[str] = []
    by_id: dict[str, dict] = {}
    for vector in doc["vectors"]:
        vid, packet = vector["id"], vector["packet"]
        by_id[vid] = vector
        if set(packet) != MEMBERS:
            failures.append(f"{vid}: members {sorted(set(packet) ^ MEMBERS)}")
        if canonical_bytes(packet) != vector["canonical_bytes"].encode("utf-8"):
            failures.append(f"{vid}: canonical_bytes")
        if digest(PACKET_DOMAIN_TAG, packet) != vector["packet_digest"]:
            failures.append(f"{vid}: packet_digest")
        plain = vector.get("plaintext_value_rendered_per_section_4", vector.get("plaintext_value"))
        if plain is not None and digest(PARAM_DOMAIN_TAG, plain) != vector["redacted_value_digest"]:
            failures.append(f"{vid}: redacted_value_digest")
        decision = vector.get("decision")
        if decision is not None:
            if decision.get("packet_digest") != vector["packet_digest"]:
                failures.append(f"{vid}: decision.packet_digest")
            if "renderer" in decision and decision["renderer"] is None:
                failures.append(f"{vid}: decision.renderer present as null, never omitted")
            if decision.get("basis") != expected_basis(decision.get("channel")):
                failures.append(f"{vid}: decision.basis does not follow channel")
    if "V01" in by_id and "V10" in by_id:
        if by_id["V01"]["packet_digest"] != by_id["V10"]["packet_digest"]:
            failures.append("V10 is not byte-identical to V01")
    return failures


def main(argv: list[str]) -> int:
    path = Path(argv[0])
    doc = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    failures = check_vectors(doc)
    print(f"{len(doc['vectors'])} vectors, {len(failures)} failures")
    for failure in failures:
        print("FAIL", failure)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
