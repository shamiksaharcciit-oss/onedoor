"""V17: `status-checked` currentness, through two separate, optional hooks --
a stapled freshness statement (`AADP-Permit-Freshness`, `freshness_verifier`)
and a status-list lookup (`status_list_lookup`) -- answering in one
vocabulary: current / superseded / unreachable.

By design: with a stapled-freshness hook configured and no statement
presented, the result is could-not-check with dependency `freshness-absent`,
not a refusal. Could-not-check is never verified (nothing past step 10 runs,
so the permit is not consumed), and what to do with it stays the recipient's
own policy (the result carries the dependency for it to decide on).
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from onedoor.permit import confirmation, jws
from onedoor.permit.models import RefusalReason
from onedoor.permit.recipient import (
    FRESHNESS_ABSENT,
    FRESHNESS_TYP,
    InMemoryConsumeStore,
    StatusAnswer,
    VerificationStatus,
)
from tests.permit.test_recipient import NOW, Fixture, _build, _verify

STATUS_CHECKED = {"currentness": "status-checked"}


def _statement(
    fx: Fixture,
    *,
    status: str = "current",
    jti: object | None = None,
    iss: object | None = None,
    iat_offset: int = 0,
    lifetime: int = 60,
    typ: str = FRESHNESS_TYP,
    signer: Ed25519PrivateKey | None = None,
) -> str:
    iat = int(NOW.timestamp()) + iat_offset
    claims = {
        "iss": fx.claims["iss"] if iss is None else iss,
        "jti": fx.claims["jti"] if jti is None else jti,
        "status": status,
        "iat": iat,
        "exp": iat + lifetime,
    }
    key = signer or fx.issuer_private
    assert key is not None
    return jws.encode({"alg": "EdDSA", "kid": "k1", "typ": typ}, claims, key)


def _with(fx: Fixture, token: str | None) -> Fixture:
    return replace(fx, request=replace(fx.request, freshness_token=token))


def _by_status(claims: dict[str, object]) -> StatusAnswer:
    return StatusAnswer(str(claims["status"]))


# --- the stapled statement --------------------------------------------------------------


def test_a_current_statement_verifies() -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    result = _verify(_with(fx, _statement(fx)), freshness_verifier=_by_status)
    assert result.status is VerificationStatus.VERIFIED


def test_a_superseded_statement_is_stale_policy() -> None:
    """V17 itself: STALE_POLICY is now reachable."""
    fx = _build(claim_overrides=STATUS_CHECKED)
    result = _verify(_with(fx, _statement(fx, status="superseded")), freshness_verifier=_by_status)
    assert result.status is VerificationStatus.REFUSED
    assert (result.step, result.reason) == (10, RefusalReason.STALE_POLICY)


def test_no_statement_is_could_not_check_freshness_absent_never_a_refusal() -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    result = _verify(_with(fx, None), freshness_verifier=_by_status)
    assert result.status is VerificationStatus.COULD_NOT_CHECK
    assert result.dependency == FRESHNESS_ABSENT == "freshness-absent"


def test_could_not_check_is_never_verified_and_never_consumes_the_permit() -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    store = InMemoryConsumeStore()
    result = _verify(_with(fx, None), freshness_verifier=_by_status, consume_store=store)
    assert result.status is not VerificationStatus.VERIFIED
    # The same permit, presented again with a statement, still verifies: nothing
    # was consumed by the could-not-check presentation.
    again = _verify(_with(fx, _statement(fx)), freshness_verifier=_by_status, consume_store=store)
    assert again.status is VerificationStatus.VERIFIED


def test_what_to_do_with_could_not_check_stays_the_recipients_policy() -> None:
    """The result names its dependency, and a confirmation can be built for it, so the
    recipient's own policy can retry, ask for a statement, or refuse -- the library
    decides nothing more."""
    fx = _build(claim_overrides=STATUS_CHECKED)
    result = _verify(_with(fx, None), freshness_verifier=_by_status)
    assert result.dependency == "freshness-absent"
    assert result.retryable is False
    recipient_priv = Ed25519PrivateKey.generate()
    token = confirmation.build(
        fx.request,
        result,
        recipient_key_id="r1",
        recipient_private_key=recipient_priv,
        now=NOW,
    )
    _, payload, _, _ = jws.parse(token)
    assert payload["dependency"] == "status"


def test_an_expired_statement_counts_as_absent() -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    stale = _statement(fx, iat_offset=-600, lifetime=60)
    result = _verify(_with(fx, stale), freshness_verifier=_by_status)
    assert result.status is VerificationStatus.COULD_NOT_CHECK
    assert result.dependency == "freshness-absent"


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"jti": "another-permit"}, RefusalReason.MALFORMED),
        ({"iss": "https://other.example"}, RefusalReason.MALFORMED),
        ({"typ": "aadp-permit+jwt"}, RefusalReason.MALFORMED),
        ({"status": "maybe"}, RefusalReason.MALFORMED),
        ({"signer": Ed25519PrivateKey.generate()}, RefusalReason.SIGNATURE_INVALID),
    ],
)
def test_a_forged_or_transplanted_statement_is_refused(
    kwargs: dict[str, object], reason: RefusalReason
) -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    result = _verify(_with(fx, _statement(fx, **kwargs)), freshness_verifier=_by_status)  # type: ignore[arg-type]
    assert result.status is VerificationStatus.REFUSED
    assert (result.step, result.reason) == (10, reason)


def test_the_permit_itself_cannot_stand_in_for_a_statement() -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    result = _verify(_with(fx, fx.request.permit_token), freshness_verifier=_by_status)
    assert result.status is VerificationStatus.REFUSED
    assert result.step == 10


# --- the list lookup, and the two together -------------------------------------------------


def test_the_list_lookup_answers_alone() -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    assert (
        _verify(fx, status_list_lookup=lambda c: StatusAnswer.CURRENT).status
        is VerificationStatus.VERIFIED
    )
    superseded = _verify(fx, status_list_lookup=lambda c: StatusAnswer.SUPERSEDED)
    assert (superseded.step, superseded.reason) == (10, RefusalReason.STALE_POLICY)
    unreachable = _verify(fx, status_list_lookup=lambda c: StatusAnswer.UNREACHABLE)
    assert unreachable.status is VerificationStatus.COULD_NOT_CHECK
    assert unreachable.dependency == "status-unavailable"


def test_with_no_statement_the_list_lookup_answers_instead() -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    result = _verify(
        _with(fx, None),
        freshness_verifier=_by_status,
        status_list_lookup=lambda c: StatusAnswer.CURRENT,
    )
    assert result.status is VerificationStatus.VERIFIED


def test_no_hook_at_all_is_unchanged_status_unavailable() -> None:
    fx = _build(claim_overrides=STATUS_CHECKED)
    result = _verify(fx)
    assert result.status is VerificationStatus.COULD_NOT_CHECK
    assert result.dependency == "status-unavailable"


def test_a_time_bounded_permit_never_consults_either_hook() -> None:
    def boom(claims: dict[str, object]) -> StatusAnswer:
        raise AssertionError("consulted for a time-bounded permit")

    fx = _build()
    result = _verify(fx, freshness_verifier=boom, status_list_lookup=boom)
    assert result.status is VerificationStatus.VERIFIED
