"""`bound_permit.issue()` gains the `packet_digest` claim (approval-packet-v1.md
Section 7) -- a direct unit test of `issue()` itself, the same conditional
inclusion `policy_version` already has, never through the full decide
pipeline (that wiring, if any, is commit 5's).
"""

from __future__ import annotations

from datetime import UTC, datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from onedoor.guardrail import bound_permit
from onedoor.guardrail.models import Policy, Source, Tier
from onedoor.permit import jwk, jws
from tests.conftest import make_request

AUDIENCE = "https://payments.example.com/audience"
ISSUER = "https://onedoor.example/issuer"
ACTION = "payments.transfer"


def _keypair() -> tuple[Ed25519PrivateKey, bytes]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(encoding=Encoding.Raw, format=PublicFormat.Raw)
    return private, public


def _issue(*, packet_digest: str | None):
    issuer_priv, issuer_pub = _keypair()
    _, presenter_pub = _keypair()
    jkt = jwk.thumbprint(presenter_pub)
    now = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    request = make_request(ACTION, {"amount_eur": "10"}, source=Source.LLM, now=now).model_copy(
        update={"presented_audience": AUDIENCE, "presenter_key_thumbprint": jkt}
    )
    policy = Policy(
        action_type=ACTION,
        tier=Tier.AUTO,
        present_bound=AUDIENCE,
        bound_permit_action_type=ACTION,
    )
    token = bound_permit.issue(
        request=request,
        policy=policy,
        action_object={"amount_eur": "10"},
        permit_id="permit-1",
        issuer=ISSUER,
        issuer_key_id="k1",
        issuer_private_key=issuer_priv,
        nominal_tier=Tier.AUTO,
        effective_tier=Tier.AUTO,
        policy_version=None,
        now=now,
        packet_digest=packet_digest,
    )
    _, claims = jws.verify(token, issuer_pub)
    return claims


def test_a_set_packet_digest_becomes_a_claim() -> None:
    claims = _issue(packet_digest="sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg=:")
    assert claims["packet_digest"] == "sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg=:"


def test_an_unset_packet_digest_is_omitted_from_the_claims_entirely() -> None:
    claims = _issue(packet_digest=None)
    assert "packet_digest" not in claims
