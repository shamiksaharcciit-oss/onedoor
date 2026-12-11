"""The recipient side: a standalone check (bound-permit profile §8).

Importable without onedoor's engine, store or service -- a Recipient Enforcement
Point that never runs onedoor's own decision engine verifies a permit issued by one
using only this module and its siblings in `onedoor.permit`.

Implements the verification order of §8.1 (stopping at the first failure, so a
request refused for any reason before step 13 never consumes its permit), the
fail-closed rule of §8.2, and the three-outcome record of §8.3.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from onedoor.permit import httpsig, jcs, jwk, jws
from onedoor.permit.action import action_digest as compute_action_digest
from onedoor.permit.models import (
    ActionTypeRegistration,
    IssuerTableEntry,
    RefusalReason,
    VerificationResult,
    VerificationStatus,
)

MAX_LIFETIME_SECONDS = 120
"""profile §3.3: absent `execute_within`, `exp - iat` MUST NOT exceed this."""

DEFAULT_CLOCK_SKEW_SECONDS = 60
"""profile §3.3's own ceiling on the declared skew allowance."""


class MandateVerdict:
    """The three AAE outcomes this package reasons about, never evaluates itself
    (profile §5.3: this repository does not implement AAE). PERMIT/DENY/PENDING as
    plain strings, not an enum shared with `onedoor.guardrail.mandate` -- this
    package must not import the engine."""

    PERMIT = "permit"
    DENY = "deny"
    PENDING = "pending"


@dataclass(frozen=True)
class MandateEvaluation:
    verdict: str
    core_digest: str | None = None


MandateEvaluator = Callable[[dict[str, object]], MandateEvaluation]
"""A deployment's own AAE evaluator: given the mandate reference claim, returns the
verdict and the evaluated AAE's own `mandate_digest`. `None` (the default) means
this recipient supports no mandate type at all."""


class StatusAnswer(StrEnum):
    """What a status mechanism says about a `status-checked` permit (V17). Both
    hooks below answer in this one vocabulary."""

    CURRENT = "current"
    SUPERSEDED = "superseded"
    UNREACHABLE = "unreachable"


StatusListLookup = Callable[[dict[str, object]], StatusAnswer]
"""A deployment's status-list lookup: given the permit's claims (its `jti`,
`policy_version`, `mandate`), asks the issuer's list. `None` (the default):
no list lookup."""

FreshnessVerifier = Callable[[dict[str, object]], StatusAnswer]
"""A deployment's reading of a stapled freshness statement: given the
statement's claims, AFTER `verify()` has checked its type, its issuer
signature, that it names this permit's `iss` and `jti`, and its lifetime.
`None` (the default): stapled statements are not used."""

FRESHNESS_TYP = "aadp-permit-freshness+jwt"
"""The `typ` a freshness statement's header must carry, so a permit (also
issuer-signed, also naming `iss` and `jti`) can never stand in for one."""

FRESHNESS_ABSENT = "freshness-absent"
"""The could-not-check dependency when a stapled-freshness hook is configured,
the permit is `status-checked`, and the presenter sent no statement (and no
list lookup answered instead). Could-not-check is never verified; what to do
with it is the recipient's own policy."""

LocalPolicy = Callable[[dict[str, object]], bool]
"""profile §8.1 step 12: the recipient's own policy, given the permit's claims."""


@dataclass(frozen=True)
class StoredConsumption:
    """What the consume store remembers for one `(iss, jti)` (profile §12)."""

    content_digest: str
    result: VerificationResult
    confirmation_token: str | None = None
    """The recipient confirmation (draft §5), attached once the caller builds
    one with `onedoor.permit.confirmation.build` -- not present at the moment
    `verify()` itself writes this record (step 13 runs before any effect is
    attempted), so a caller that builds a confirmation calls `put` a second
    time, same `content_digest`, to attach it for a future repeat to return."""


class ReservationOutcome(StrEnum):
    """What `ConsumeStore.try_reserve` decided, atomically, for one `(iss,
    jti)` (0.13.2 security fix). Only `WON` may ever become a fresh
    (non-repeat) `VERIFIED` result -- every other outcome is a repeat or a
    refusal. See `ConsumeStore.try_reserve`'s own docstring for what each one
    means and when it is returned."""

    WON = "won"
    COMPLETED_REPEAT = "completed-repeat"
    IN_PROGRESS = "in-progress"
    CONFLICT = "conflict"


class ReservationNotOpenError(Exception):
    """`ConsumeStore.put` was called for a key with no open reservation to
    complete -- already completed, or never reserved by `try_reserve` at all.
    The database form's equivalent is an `UPDATE ... WHERE completed = FALSE`
    that affects zero rows (0.13.2 security fix, change 3)."""


class ConsumeStore(Protocol):
    """Durable, atomic storage keyed by `(iss, jti)` (profile §12). A recipient
    that cannot keep one MUST NOT accept bound permits -- this package does not
    supply a durable implementation; deployments provide their own.

    `try_reserve` is the one atomic entry point `verify()` uses to open a
    reservation; `put` is the only way to complete one. Before 0.13.2 this
    Protocol instead exposed `get`/`in_progress`/`mark_in_progress` as three
    separate calls -- `verify()` could not make that sequence atomic by
    itself (no lock spans three independent `ConsumeStore` calls), so two
    truly concurrent presentations of one permit could both reserve it and
    both receive a fresh `VERIFIED`. A store that does not implement
    `try_reserve` is refused outright by `verify()` (a `could-not-check`
    result, never raised -- see step 13) rather than silently run the old,
    racy sequence.
    """

    def try_reserve(
        self, iss: str, jti: str, content_digest: str
    ) -> tuple[ReservationOutcome, StoredConsumption | None]:
        """Atomically reserve `(iss, jti)` for this `content_digest`, or
        report why it cannot be reserved fresh.

        Exactly one caller, across any number of truly concurrent callers for
        the same `(iss, jti)`, may ever receive `WON`; every other caller --
        concurrent or later -- receives one of the other three outcomes. Only
        `WON` may become a fresh (non-repeat) `VERIFIED` result.

        - `WON`: no reservation existed; this call opened one. `existing` is
          `None`. The caller must attempt the effect and call `put` exactly
          once afterwards to complete it.
        - `COMPLETED_REPEAT`: a completed reservation already exists with
          this exact `content_digest`; `existing` is its `StoredConsumption`.
        - `CONFLICT`: a completed reservation exists with a DIFFERENT
          `content_digest`; `existing` is its `StoredConsumption`.
        - `IN_PROGRESS`: an open (not yet completed) reservation already
          exists for `(iss, jti)`. Returned regardless of THIS call's own
          `content_digest` -- an open reservation's eventual digest is not
          yet known, so no comparison is made against one; only a completed
          row is ever compared. The same in both the in-memory and database
          forms.

          A `WON` reservation that is never completed (the recipient
          crashed, or otherwise never called `put`) stays `IN_PROGRESS`
          forever: there is no expiry. Every later presentation of that
          permit is refused here, retryable, until an operator resolves the
          stuck reservation by hand -- completing it if the effect is
          confirmed (out of band) to have happened, or clearing the row if
          confirmed it did not. An automatic expiry is deliberately not
          provided: it could let the effect run a second time for a permit
          whose first attempt genuinely succeeded but crashed before
          recording it.
        """
        ...

    def put(self, iss: str, jti: str, consumption: StoredConsumption) -> None:
        """Complete the OPEN reservation `try_reserve` returned `WON` for.

        Raises `ReservationNotOpenError` if there is no open reservation for
        `(iss, jti)` to complete -- already completed, or never reserved. The
        database form is one `UPDATE ... WHERE iss = ? AND jti = ? AND
        completed = FALSE`; zero rows affected is the same error.
        """
        ...


class InMemoryConsumeStore:
    """A reference implementation for tests. Not durable, not shared across
    processes -- exactly the shape profile §12 says a real recipient must not
    use. The lock makes `try_reserve`/`put` atomic within this one process; a
    real deployment needs the database form documented on
    `ConsumeStore.try_reserve`, which is atomic across processes too."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, str], StoredConsumption] = {}
        self._in_progress: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def try_reserve(
        self, iss: str, jti: str, content_digest: str
    ) -> tuple[ReservationOutcome, StoredConsumption | None]:
        key = (iss, jti)
        with self._lock:
            existing = self._store.get(key)
            if existing is not None:
                if existing.content_digest == content_digest:
                    return ReservationOutcome.COMPLETED_REPEAT, existing
                return ReservationOutcome.CONFLICT, existing
            if key in self._in_progress:
                return ReservationOutcome.IN_PROGRESS, None
            self._in_progress.add(key)
            return ReservationOutcome.WON, None

    def put(self, iss: str, jti: str, consumption: StoredConsumption) -> None:
        key = (iss, jti)
        with self._lock:
            if key not in self._in_progress:
                raise ReservationNotOpenError(
                    f"no open reservation for (iss={iss!r}, jti={jti!r}) to complete -- "
                    "already completed, or never reserved"
                )
            self._store[key] = consumption
            self._in_progress.discard(key)

    def get(self, iss: str, jti: str) -> StoredConsumption | None:
        """Not part of `ConsumeStore` -- a plain accessor kept for tests and
        diagnostics that want to inspect a completed row directly."""
        with self._lock:
            return self._store.get((iss, jti))


@dataclass(frozen=True)
class RecipientRequest:
    """Everything the REP needs about one incoming request."""

    permit_token: str | None
    """The bytes of the `AADP-Permit` field (profile §17.2), or `None` if absent."""
    method: str
    authority: str
    path: str
    query: str
    """Includes the leading `?` if present, per RFC 9421 §2.2.7; `""` if absent."""
    body: bytes
    """The exact bytes received, before any parsing (profile §4.1)."""
    content_digest_header: str | None
    signature_input_header: str | None
    signature_header: str | None
    signature_created: int | None
    """The `created` parameter the presenter claims to have signed under. Recipients
    resolve `keyid` themselves (from `cnf.jkt`, via `resolve_presenter_key`), so it
    is not read from the header's own claimed value -- see `httpsig.verify`."""
    idempotency_key_header: str | None
    recipient_audience: str
    action_object: dict[str, object] | None
    """`A`, already derived from this request by the action type's own rule
    (profile §4.3). Derivation is specific to each registered action type and is
    not this module's job; a caller that cannot derive A yet (an unknown
    authorization type) passes `None`."""
    freshness_token: str | None = None
    """The bytes of the `AADP-Permit-Freshness` field, or `None` if absent: a
    short-lived statement, signed by the permit's own issuer, about whether this
    permit is still current (V17, stapled freshness). Not one of the components
    the presenter's HTTP signature covers (that list is fixed, profile §4.2); it
    is bound by its own content instead -- issuer-signed, naming this permit's
    `iss` and `jti`, short-lived -- so a presenter can withhold one but cannot
    forge or transplant it."""


def _fail(
    step: int, reason: RefusalReason, detail: str = "", *, retryable: bool = False
) -> VerificationResult:
    return VerificationResult(
        status=VerificationStatus.REFUSED,
        step=step,
        reason=reason,
        detail=detail,
        retryable=retryable,
    )


def _could_not_check(dependency: str, detail: str = "") -> VerificationResult:
    return VerificationResult(
        status=VerificationStatus.COULD_NOT_CHECK, dependency=dependency, detail=detail
    )


def _check_freshness(
    token: str,
    *,
    issuer_public_key: bytes,
    iss: str,
    jti: str,
    now_ts: float,
    skew_seconds: float,
) -> dict[str, object] | VerificationResult | None:
    """A stapled freshness statement's own checks, before any deployment hook sees
    it. Returns its claims when it is well-formed, signed by the permit's own
    issuer, names this permit's `iss` and `jti`, and is within its lifetime;
    `None` when it has merely expired (treated as absent -- could-not-check, never
    a refusal, never verified); a step-10 refusal when it is malformed, of the
    wrong `typ`, not signed by this issuer, or about another permit -- that is a
    forged or transplanted statement, not a missing one."""
    try:
        header, fclaims, signing_input, signature = jws.parse(token)
    except jws.MalformedJWS as exc:
        return _fail(10, RefusalReason.MALFORMED, f"freshness statement: {exc}")
    if header.get("typ") != FRESHNESS_TYP:
        return _fail(
            10, RefusalReason.MALFORMED, f"freshness statement typ is {header.get('typ')!r}"
        )
    try:
        key = __import__(
            "cryptography.hazmat.primitives.asymmetric.ed25519", fromlist=["Ed25519PublicKey"]
        )
        key.Ed25519PublicKey.from_public_bytes(issuer_public_key).verify(signature, signing_input)
    except Exception:  # noqa: BLE001 - any verification failure is a refusal, never a crash
        return _fail(
            10,
            RefusalReason.SIGNATURE_INVALID,
            "the freshness statement's signature does not verify",
        )
    if fclaims.get("iss") != iss or fclaims.get("jti") != jti:
        return _fail(10, RefusalReason.MALFORMED, "the freshness statement names another permit")
    f_iat, f_exp = _as_int(fclaims.get("iat")), _as_int(fclaims.get("exp"))
    if f_iat is None or f_exp is None or fclaims.get("status") not in ("current", "superseded"):
        return _fail(10, RefusalReason.MALFORMED, "the freshness statement's claims are malformed")
    if now_ts > f_exp + skew_seconds:
        return None
    if now_ts < f_iat - skew_seconds:
        return _fail(10, RefusalReason.MALFORMED, "the freshness statement is not yet valid")
    return dict(fclaims)


def _as_int(value: object) -> int | None:
    """A JSON NumericDate claim, strictly: an `int`, never a `bool` (an `int`
    subclass) and never coerced from a string -- a claim that is not already an
    integer is malformed, not merely differently spelled."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def verify(
    request: RecipientRequest,
    *,
    issuer_table: dict[str, IssuerTableEntry],
    registry: dict[str, ActionTypeRegistration],
    resolve_presenter_key: Callable[[str], bytes | None],
    consume_store: ConsumeStore,
    now: datetime,
    local_policy: LocalPolicy,
    mandate_evaluator: MandateEvaluator | None = None,
    mandate_optional_action_types: frozenset[str] = frozenset(),
    clock_skew_seconds: int = DEFAULT_CLOCK_SKEW_SECONDS,
    status_list_lookup: StatusListLookup | None = None,
    freshness_verifier: FreshnessVerifier | None = None,
) -> VerificationResult:
    """The 13 ordered steps of profile §8.1. Stops at the first failure.

    `resolve_presenter_key(jkt) -> bytes | None` is the out-of-band lookup from a
    JWK thumbprint to the actual public key bytes (profile §1.3: establishing that
    mapping is outside this profile's scope). Returning `None` means the key could
    not be resolved, which is `could-not-check` (§8.2), not a refusal -- the
    recipient cannot tell a wrong key from an unreachable directory.
    """
    # --- 1. Permit present, parses, typ, crit ---
    if not request.permit_token:
        return _fail(1, RefusalReason.MALFORMED, "no bound permit was presented")
    try:
        header, claims, signing_input, signature = jws.parse(request.permit_token)
    except jws.MalformedJWS as exc:
        return _fail(1, RefusalReason.MALFORMED, str(exc))
    if header.get("typ") != "aadp-permit+jwt":
        return _fail(
            1, RefusalReason.MALFORMED, f"typ is {header.get('typ')!r}, not aadp-permit+jwt"
        )
    crit = header.get("crit")
    if crit:
        return _fail(
            1, RefusalReason.MALFORMED, f"unimplemented critical header parameter(s): {crit}"
        )
    for required in (
        "iss",
        "sub",
        "aud",
        "jti",
        "iat",
        "nbf",
        "exp",
        "authorization_details",
        "action_digest",
        "verdict",
        "currentness",
    ):
        if required not in claims:
            return _fail(1, RefusalReason.MALFORMED, f"missing required claim: {required}")
    if claims.get("verdict") != "permit":
        return _fail(1, RefusalReason.MALFORMED, "verdict is not 'permit'")
    if "parent" in claims:
        # profile §11: version 0 is single-hop. "A capability declared unsupported
        # must be refused by the code, not merely left out of the text" -- checked
        # structurally, alongside the other claim-shape checks, before any
        # cryptographic or state work runs.
        return _fail(1, RefusalReason.CHAINED_PERMIT_UNSUPPORTED, "permit carries a parent claim")

    iss_raw, jti_raw = claims["iss"], claims["jti"]
    if not isinstance(iss_raw, str) or not isinstance(jti_raw, str):
        return _fail(1, RefusalReason.MALFORMED, "iss and jti must both be strings")
    iss, jti = iss_raw, jti_raw

    # --- 2. iss in table; signature verifies under a current key ---
    entry = issuer_table.get(iss)
    if entry is None:
        return _fail(2, RefusalReason.ISSUER_UNKNOWN, f"issuer {iss!r} is not in the issuer table")
    try:
        key = __import__(
            "cryptography.hazmat.primitives.asymmetric.ed25519", fromlist=["Ed25519PublicKey"]
        )
        pub = key.Ed25519PublicKey.from_public_bytes(entry.public_key)
        pub.verify(signature, signing_input)
    except Exception:  # noqa: BLE001 - any verification failure is signature-invalid, never a crash
        return _fail(
            2, RefusalReason.SIGNATURE_INVALID, "the permit's own signature does not verify"
        )

    # --- 3. aud identifies this recipient; single value ---
    aud = claims.get("aud")
    if isinstance(aud, list) or aud != request.recipient_audience:
        return _fail(3, RefusalReason.AUDIENCE_MISMATCH, f"aud={aud!r}")

    # --- 4. nbf <= now <= exp within skew; exp rule ---
    iat = _as_int(claims.get("iat"))
    nbf = _as_int(claims.get("nbf"))
    exp = _as_int(claims.get("exp"))
    if iat is None or nbf is None or exp is None:
        return _fail(4, RefusalReason.LIFETIME_INVALID, "iat/nbf/exp are not integers")
    skew = timedelta(seconds=min(clock_skew_seconds, DEFAULT_CLOCK_SKEW_SECONDS))
    now_ts = now.timestamp()
    if exp - iat > MAX_LIFETIME_SECONDS:
        return _fail(
            4,
            RefusalReason.LIFETIME_INVALID,
            f"exp-iat={exp - iat}s exceeds {MAX_LIFETIME_SECONDS}s",
        )
    if now_ts > exp + skew.total_seconds():
        return _fail(4, RefusalReason.EXPIRED, "past exp (within declared skew)")
    if now_ts < nbf - skew.total_seconds():
        return _fail(4, RefusalReason.NOT_YET_VALID, "before nbf (within declared skew)")

    # --- 5. every authorization_details type implemented ---
    auth_details = claims.get("authorization_details")
    if not isinstance(auth_details, list) or not auth_details:
        return _fail(
            5,
            RefusalReason.UNKNOWN_AUTHORIZATION_TYPE,
            "authorization_details is empty or not a list",
        )
    registrations: list[ActionTypeRegistration] = []
    for entry_ad in auth_details:
        type_name = entry_ad.get("type") if isinstance(entry_ad, dict) else None
        reg = registry.get(type_name) if isinstance(type_name, str) else None
        if reg is None:
            return _fail(5, RefusalReason.UNKNOWN_AUTHORIZATION_TYPE, f"type={type_name!r}")
        registrations.append(reg)

    # --- 6. every entry within the issuer's scope ---
    for entry_ad, reg in zip(auth_details, registrations):
        if reg.name not in entry.action_types:
            return _fail(
                6, RefusalReason.ISSUER_OUT_OF_SCOPE, f"{reg.name} not listed for issuer {iss!r}"
            )
        limits = entry.limits.get(reg.name, {})
        for field_name, checker in reg.limited_fields.items():
            if field_name not in entry_ad:
                continue
            limit = limits.get(field_name)
            if limit is None or not checker(entry_ad[field_name], limit):
                return _fail(
                    6,
                    RefusalReason.ISSUER_OUT_OF_SCOPE,
                    f"{reg.name}.{field_name} outside issuer scope",
                )

    # --- 7. Content-Digest recomputed over received bytes ---
    if not request.content_digest_header:
        return _fail(7, RefusalReason.CONTENT_MISMATCH, "no Content-Digest field")
    import base64
    import hashlib

    computed = (
        "sha-256=:" + base64.b64encode(hashlib.sha256(request.body).digest()).decode("ascii") + ":"
    )
    if request.content_digest_header.strip() != computed:
        return _fail(
            7, RefusalReason.CONTENT_MISMATCH, "Content-Digest does not match the received bytes"
        )

    # --- 8. HTTP message signature over cnf.jkt's key ---
    cnf = claims.get("cnf")
    jkt = cnf.get("jkt") if isinstance(cnf, dict) else None
    if not jkt:
        return _fail(8, RefusalReason.BINDING_INCOMPLETE, "permit carries no cnf.jkt")
    # -00 §12: the request's Idempotency-Key MUST equal the permit's own jti --
    # the one piece of §12's idempotency rule this profile puts on the wire,
    # rather than leaving it to whatever the presenter happened to send.
    if not request.idempotency_key_header:
        return _fail(8, RefusalReason.BINDING_INCOMPLETE, "no Idempotency-Key field")
    try:
        idempotency_value = httpsig.parse_sf_string(request.idempotency_key_header)
    except ValueError as exc:
        return _fail(
            8, RefusalReason.BINDING_INCOMPLETE, f"Idempotency-Key is not a valid sf-string: {exc}"
        )
    if idempotency_value != jti:
        return _fail(
            8,
            RefusalReason.BINDING_INCOMPLETE,
            f"Idempotency-Key {idempotency_value!r} does not equal the permit's jti {jti!r}",
        )
    if not request.signature_header or not request.signature_input_header:
        return _fail(
            8, RefusalReason.REQUEST_SIGNATURE_MISSING, "no HTTP message signature present"
        )
    # The claimed key is checked before any cryptography or key-directory lookup
    # runs (profile V09): a signature that honestly names a key other than
    # cnf.jkt is presenter-key-mismatch on that basis alone. Only once the claim
    # itself matches does verifying it become a question `httpsig.verify` (and
    # the directory) can answer.
    claimed_keyid = httpsig.extract_keyid(request.signature_input_header)
    if claimed_keyid is None:
        return _fail(8, RefusalReason.BINDING_INCOMPLETE, "Signature-Input carries no keyid")
    if claimed_keyid != jkt:
        return _fail(
            8,
            RefusalReason.PRESENTER_KEY_MISMATCH,
            f"signature claims key {claimed_keyid!r}; permit binds to {jkt!r}",
        )
    if request.signature_created is None:
        return _fail(8, RefusalReason.BINDING_INCOMPLETE, "no created parameter")
    presenter_key = resolve_presenter_key(jkt)
    if presenter_key is None:
        return _could_not_check(
            "presenter-key-directory", f"could not resolve a key for jkt={jkt!r}"
        )
    try:
        resolved_matches = jwk.thumbprint(presenter_key) == jkt
    except (ValueError, TypeError) as exc:
        # A directory is free to be wrong, but it must never crash the
        # recipient: a key of the wrong length or type behind cnf.jkt is a
        # refusal, not an uncaught exception (the profile's wrong-key-type
        # case -- `jwk.thumbprint` itself raises for anything that is not a
        # 32-byte value, by design; this is the boundary that must not let it
        # propagate).
        return _fail(
            8,
            RefusalReason.PRESENTER_KEY_MISMATCH,
            f"resolved key is not a usable Ed25519 key: {exc}",
        )
    if not resolved_matches:
        return _fail(
            8,
            RefusalReason.PRESENTER_KEY_MISMATCH,
            "resolved key's thumbprint does not match cnf.jkt",
        )
    components = {
        "@method": request.method.upper(),
        "@authority": request.authority.lower(),
        "@path": request.path,
        "@query": request.query,
        "content-digest": request.content_digest_header.strip(),
        "idempotency-key": (request.idempotency_key_header or "").strip(),
        "aadp-permit": request.permit_token,
    }
    try:
        httpsig.verify(
            components,
            created=request.signature_created,
            keyid=jkt,
            signature_input_header=request.signature_input_header,
            signature_header=request.signature_header,
            public_key_bytes=presenter_key,
        )
    except httpsig.SignatureVerificationError as exc:
        detail = str(exc)
        if "binding-incomplete" in detail:
            return _fail(8, RefusalReason.BINDING_INCOMPLETE, detail)
        return _fail(8, RefusalReason.REQUEST_SIGNATURE_INVALID, detail)

    # --- 9. A derived from the request; digest equals action_digest ---
    if request.action_object is None:
        return _fail(
            9, RefusalReason.ACTION_MISMATCH, "no action object could be derived from the request"
        )
    try:
        recomputed_digest = compute_action_digest(request.action_object)
    except jcs.NotCanonicalizable as exc:
        return _fail(9, RefusalReason.ACTION_MISMATCH, f"action object not canonicalizable: {exc}")
    if recomputed_digest != claims.get("action_digest"):
        return _fail(
            9, RefusalReason.ACTION_MISMATCH, "recomputed action_digest does not match the permit's"
        )

    # --- 10. currentness ---
    currentness = claims.get("currentness")
    if currentness == "status-checked":
        # Two separate, optional mechanisms, one vocabulary (`StatusAnswer`): a
        # stapled statement the presenter sent, if a verifier is configured, else
        # the deployment's list lookup, else could-not-check. Could-not-check is
        # never verified, and nothing past this step runs for it.
        answer: StatusAnswer | None = None
        dependency = RefusalReason.STATUS_UNAVAILABLE.value
        detail = "status-checked currentness is declared but no status mechanism is configured"
        if freshness_verifier is not None:
            if request.freshness_token:
                checked = _check_freshness(
                    request.freshness_token,
                    issuer_public_key=entry.public_key,
                    iss=iss,
                    jti=jti,
                    now_ts=now_ts,
                    skew_seconds=skew.total_seconds(),
                )
                if isinstance(checked, VerificationResult):
                    return checked
                if checked is None:
                    dependency, detail = FRESHNESS_ABSENT, "the freshness statement has expired"
                else:
                    answer = freshness_verifier(checked)
            else:
                dependency, detail = FRESHNESS_ABSENT, "no freshness statement was presented"
        if answer is None and status_list_lookup is not None:
            answer = status_list_lookup(dict(claims))
        if answer is None:
            return _could_not_check(dependency, detail)
        if answer is StatusAnswer.SUPERSEDED:
            return _fail(10, RefusalReason.STALE_POLICY, "the permit's status is superseded")
        if answer is not StatusAnswer.CURRENT:
            return _could_not_check(
                RefusalReason.STATUS_UNAVAILABLE.value, "the status mechanism was unreachable"
            )
    elif currentness != "time-bounded":
        return _fail(
            10, RefusalReason.LIFETIME_INVALID, f"unknown currentness mode: {currentness!r}"
        )

    # --- 11. referenced mandate evaluated ---
    mandate = claims.get("mandate")
    if mandate is not None:
        if not isinstance(mandate, dict):
            return _fail(11, RefusalReason.MALFORMED, "mandate reference is not a JSON object")
        if mandate_evaluator is None:
            reg_names = {r.name for r in registrations}
            if not (reg_names & mandate_optional_action_types):
                return _fail(
                    11, RefusalReason.MANDATE_UNAVAILABLE, "no mandate evaluator configured"
                )
        else:
            evaluation = mandate_evaluator(mandate)
            if evaluation.core_digest != mandate.get("digest"):
                return _fail(
                    11,
                    RefusalReason.MANDATE_MISMATCH,
                    "evaluated mandate digest differs from the reference",
                )
            if evaluation.verdict == MandateVerdict.DENY:
                return _fail(11, RefusalReason.MANDATE_DENIED)
            if evaluation.verdict == MandateVerdict.PENDING:
                return _fail(11, RefusalReason.MANDATE_PENDING)

    # --- 12. recipient-local policy ---
    if not local_policy(claims):
        return _fail(12, RefusalReason.LOCAL_POLICY)

    # --- 13. (iss, jti) RESERVED atomically, not yet completed ---
    # -00 §12's own sequence is "consume, perform, store the result" -- this
    # step only reserves and stops: it must not record a complete
    # result before the caller has even attempted the effect. The caller
    # completes the reservation afterwards with `complete_reservation`, which
    # is the only thing that ever calls `consume_store.put`. A consume-store
    # failure is a dependency the recipient cannot reach, not a policy denial
    # -- it must not collapse into a refusal (three distinct outcomes, this
    # package's own version of it), and a permit refused by an unavailable
    # store must not read as "the recipient looked and said no".
    #
    # `try_reserve` must be called, never the pre-0.13.2 get/in_progress/
    # mark_in_progress sequence: that sequence was three independent
    # `ConsumeStore` calls with no lock spanning them, so two truly
    # concurrent presentations of one permit could both pass it and both
    # receive a fresh VERIFIED (the 0.13.2 security fix). There is nowhere
    # in onedoor's own code that builds a long-lived "Recipient" or config
    # object ahead of a call -- `consume_store` only ever arrives as this
    # call's own parameter -- so the check for a store that cannot reserve
    # atomically lives here, not at some earlier construction point. It
    # returns a could-not-check refusal rather than raising: a caller
    # wrapping `verify()` in a broad `except Exception:` could otherwise
    # catch a raised error and mistakenly proceed as though nothing were
    # wrong, which a VerificationResult that is plainly never VERIFIED
    # cannot be mistaken for.
    if not hasattr(consume_store, "try_reserve"):
        return _could_not_check(
            "consume-store",
            "ConsumeStore does not implement try_reserve(iss, jti, content_digest) -- "
            "the get/in_progress/mark_in_progress sequence it replaced could not be "
            "made race-free by this module alone and was removed in the 0.13.2 "
            "security fix",
        )
    try:
        outcome, existing = consume_store.try_reserve(
            iss, jti, request.content_digest_header.strip()
        )
    except Exception as exc:  # noqa: BLE001 - any consume-store failure is could-not-check
        return _could_not_check("consume-store", f"consume store unavailable: {exc}")

    if outcome is ReservationOutcome.COMPLETED_REPEAT:
        return VerificationResult(
            status=VerificationStatus.VERIFIED,
            repeat=True,
            detail="stored result returned",
            confirmation_token=existing.confirmation_token if existing else None,
        )
    if outcome is ReservationOutcome.CONFLICT:
        return _fail(
            13,
            RefusalReason.IDEMPOTENCY_CONFLICT,
            "same (iss, jti), different Content-Digest",
            retryable=False,
        )
    if outcome is ReservationOutcome.IN_PROGRESS:
        # The first pass's reservation is still open (whether it is
        # genuinely in flight or the recipient crashed before completing
        # it, forever -- try_reserve never expires one) -- a presenter can
        # tell this apart from the permanent conflict above by `retryable`
        # alone; both keep the same reason code for now, pending a second
        # code in a future revision of the format this closes a gap in.
        return _fail(
            13,
            RefusalReason.IDEMPOTENCY_CONFLICT,
            "same (iss, jti) still in progress",
            retryable=True,
        )
    return VerificationResult(status=VerificationStatus.VERIFIED)  # outcome is WON


def complete_reservation(
    consume_store: ConsumeStore,
    iss: str,
    jti: str,
    *,
    content_digest: str,
    confirmation_token: str | None,
) -> None:
    """Complete a reservation step 13 opened (-00 §12: "consume, perform,
    store the result" -- this is the "store the result" half).

    Called once, after the caller has attempted the effect and (for a
    `VERIFIED`, non-repeat result) built a confirmation with
    `onedoor.permit.confirmation.build`. `confirmation_token` may be `None`
    for a caller that chooses not to build one at all (a confirmation is this
    profile's own addition, not required by `verify` itself) -- a later
    repeat then returns `confirmation_token=None` too, honestly, rather than
    inventing one. Not called at all for a `REFUSED` or `COULD_NOT_CHECK`
    result: nothing was reserved for either to complete.

    Called at most once per reservation: `consume_store.put` raises
    `ReservationNotOpenError` if `(iss, jti)` has no open reservation to
    complete (0.13.2 security fix, change 3) -- already completed, or never
    reserved by `try_reserve` at all.
    """
    consume_store.put(
        iss,
        jti,
        StoredConsumption(
            content_digest=content_digest,
            result=VerificationResult(status=VerificationStatus.VERIFIED),
            confirmation_token=confirmation_token,
        ),
    )
