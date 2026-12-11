"""The mandate reference, issuer side (bound-permit-next.md, "The mandate
reference"), with the recipient reading it back.

By design: type `onedoor/mandate-core-digest/1`; no request field, derived
server-side from the configured resolver; carried both when the mandate layer
was consulted and permitted (`id` is the digest itself) and when a PENDING was
ratified and resumed (`id` is `approval:<n>`); absent, not null, when no
consultation happened. On the recipient side, `id == digest` reads as
"consulted, no ratification", and a ratified id is told apart from it.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
from datetime import UTC
from sqlite3 import Connection

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from onedoor.guardrail import approvals, bound_permit, mandate, policy_loader
from onedoor.guardrail.decision import ActionResult, PermittedIntent, decide_and_reserve
from onedoor.guardrail.executor import EngineConfig
from onedoor.guardrail.models import Bounds, Policy, Source, Tier
from onedoor.permit import httpsig, jwk, jws
from onedoor.permit import mandate_reference as reader
from onedoor.permit.models import PAYMENTS_TRANSFER_V1, REGISTRY, IssuerTableEntry
from onedoor.permit.recipient import (
    InMemoryConsumeStore,
    MandateEvaluation,
    MandateVerdict,
    RecipientRequest,
    verify,
)
from onedoor.store.db import tx
from tests.conftest import FROZEN_NOW, make_request

ACTION = PAYMENTS_TRANSFER_V1.name
AUDIENCE = "https://payments.example.com/audience"
ISSUER = "https://onedoor.example/issuer"
PARAMS = {"amount": {"currency": "EUR", "max": "40.00"}}


def _keypair() -> tuple[Ed25519PrivateKey, bytes]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(encoding=Encoding.Raw, format=PublicFormat.Raw)
    return private, public


def _policy(conn: Connection, *, consults_mandate: bool) -> None:
    policy_loader.upsert(
        conn,
        Policy(
            action_type=ACTION,
            tier=Tier.AUTO,
            dry_run=False,
            compensating_command="demo.restore",
            bounds=Bounds(strict_params=False),
            present_bound=AUDIENCE,
            bound_permit_action_type=ACTION,
            requires_external_authorization=consults_mandate,
        ),
    )


def _config(
    base: EngineConfig,
    issuer_priv: Ed25519PrivateKey,
    verdict: mandate.MandateVerdict,
    authority_pub: bytes,
    *,
    claim: bool = True,
) -> EngineConfig:
    return dataclasses.replace(
        base,
        permit_issuer=ISSUER,
        permit_issuer_key_id="k1",
        permit_issuer_private_key=issuer_priv,
        mandate_resolver=lambda request: verdict,
        mandate_authority_public_key=authority_pub,
        permit_mandate_claim=claim,
    )


def _request(jkt: str):  # type: ignore[no-untyped-def]
    return make_request(ACTION, dict(PARAMS), source=Source.LLM, now=FROZEN_NOW).model_copy(
        update={"presented_audience": AUDIENCE, "presenter_key_thumbprint": jkt}
    )


def _claims(token: str) -> dict[str, object]:
    _, claims, _, _ = jws.parse(token)
    return claims


def _verify(
    token: str,
    *,
    issuer_pub: bytes,
    presenter_priv: Ed25519PrivateKey,
    presenter_pub: bytes,
    jkt: str,
    seen: list[reader.OnedoorMandateReference],
    with_evaluator: bool = True,
    optional_action_types: frozenset[str] = frozenset(),
) -> str:
    """The standalone recipient check, with an evaluator built on the reader:
    it records what the reference says and permits it, echoing its digest.
    `with_evaluator=False` is a recipient with no mandate evaluator configured --
    exactly how a 0.14 recipient runs, since `recipient.py` is unchanged since
    0.14.0."""

    def evaluator(ref: dict[str, object]) -> MandateEvaluation:
        read = reader.read(ref)
        assert read is not None
        seen.append(read)
        return MandateEvaluation(verdict=MandateVerdict.PERMIT, core_digest=read.digest)

    body = b'{"executed":true}'
    idempotency_key = httpsig._sf_string(str(_claims(token)["jti"]))
    content_digest = "sha-256=:" + base64.b64encode(hashlib.sha256(body).digest()).decode() + ":"
    components = {
        "@method": "POST",
        "@authority": "recipient.example",
        "@path": "/act",
        "@query": "",
        "content-digest": content_digest,
        "idempotency-key": idempotency_key,
        "aadp-permit": token,
    }
    created = int(FROZEN_NOW.replace(tzinfo=UTC).timestamp())
    sig_input, sig = httpsig.sign(
        components, created=created, keyid=jkt, private_key=presenter_priv
    )
    req = RecipientRequest(
        permit_token=token,
        method="POST",
        authority="recipient.example",
        path="/act",
        query="",
        body=body,
        content_digest_header=content_digest,
        signature_input_header=sig_input,
        signature_header=sig,
        signature_created=created,
        idempotency_key_header=idempotency_key,
        recipient_audience=AUDIENCE,
        action_object=dict(PARAMS),
    )
    issuer_table = {
        ISSUER: IssuerTableEntry(
            issuer=ISSUER,
            public_key=issuer_pub,
            action_types=frozenset({ACTION}),
            limits={ACTION: {"amount": {"currency": "EUR", "max": "1000.00"}}},
        )
    }
    result = verify(
        req,
        issuer_table=issuer_table,
        registry=REGISTRY,
        resolve_presenter_key=lambda _: presenter_pub,
        consume_store=InMemoryConsumeStore(),
        now=FROZEN_NOW.replace(tzinfo=UTC),
        local_policy=lambda claims: True,
        mandate_evaluator=evaluator if with_evaluator else None,
        mandate_optional_action_types=optional_action_types,
    )
    return f"{result.status.value} {result.detail or ''}".strip()


# --- issue() itself -------------------------------------------------------------------


def test_issue_omits_the_claim_when_no_reference_is_given() -> None:
    issuer_priv, issuer_pub = _keypair()
    _, presenter_pub = _keypair()
    request = _request(jwk.thumbprint(presenter_pub))
    policy = Policy(
        action_type=ACTION, tier=Tier.AUTO, present_bound=AUDIENCE, bound_permit_action_type=ACTION
    )
    kwargs: dict[str, object] = dict(
        request=request,
        policy=policy,
        action_object=dict(PARAMS),
        permit_id="permit-1",
        issuer=ISSUER,
        issuer_key_id="k1",
        issuer_private_key=issuer_priv,
        nominal_tier=Tier.AUTO,
        effective_tier=Tier.AUTO,
        policy_version=None,
        now=FROZEN_NOW,
    )
    assert "mandate" not in _claims(bound_permit.issue(**kwargs))  # type: ignore[arg-type]
    ref = mandate.reference("d1")
    assert _claims(bound_permit.issue(**kwargs, mandate_reference=ref))["mandate"] == ref  # type: ignore[arg-type]


# --- the decision path ----------------------------------------------------------------


def test_consulted_and_permitted_carries_the_digest_as_its_id(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(conn, consults_mandate=True)
    issuer_priv, issuer_pub = _keypair()
    presenter_priv, presenter_pub = _keypair()
    _, authority_pub = _keypair()
    jkt = jwk.thumbprint(presenter_pub)
    cfg = _config(config, issuer_priv, mandate.MandateVerdict.PERMIT, authority_pub)
    request = _request(jkt)

    result = decide_and_reserve(request, conn=conn, config=cfg, now=FROZEN_NOW)
    assert isinstance(result, PermittedIntent) and result.bound_permit is not None

    expected = mandate.core_digest(request.request_id, request.action_type, request.params)
    assert _claims(result.bound_permit)["mandate"] == {
        "type": "onedoor/mandate-core-digest/1",
        "id": expected,
        "digest": expected,
    }
    seen: list[reader.OnedoorMandateReference] = []
    outcome = _verify(
        result.bound_permit,
        issuer_pub=issuer_pub,
        presenter_priv=presenter_priv,
        presenter_pub=presenter_pub,
        jkt=jkt,
        seen=seen,
    )
    assert outcome.startswith("verified"), outcome
    assert seen and seen[0].consulted_without_ratification
    assert seen[0].ratified_approval_id is None


def test_no_consultation_means_no_mandate_claim_at_all(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(conn, consults_mandate=False)
    issuer_priv, _ = _keypair()
    _, presenter_pub = _keypair()
    _, authority_pub = _keypair()
    cfg = _config(config, issuer_priv, mandate.MandateVerdict.PERMIT, authority_pub)
    result = decide_and_reserve(
        _request(jwk.thumbprint(presenter_pub)), conn=conn, config=cfg, now=FROZEN_NOW
    )
    assert isinstance(result, PermittedIntent) and result.bound_permit is not None
    assert "mandate" not in _claims(result.bound_permit)


def test_a_ratified_resumption_names_the_ratified_approval(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(conn, consults_mandate=True)
    issuer_priv, issuer_pub = _keypair()
    presenter_priv, presenter_pub = _keypair()
    authority_priv, authority_pub = _keypair()
    jkt = jwk.thumbprint(presenter_pub)
    cfg = _config(config, issuer_priv, mandate.MandateVerdict.PENDING, authority_pub)

    pending = decide_and_reserve(_request(jkt), conn=conn, config=cfg, now=FROZEN_NOW)
    assert isinstance(pending, ActionResult) and pending.approval_id is not None
    digest = conn.execute(
        "SELECT mandate_core_digest FROM approvals WHERE id=?", (pending.approval_id,)
    ).fetchone()["mandate_core_digest"]
    with tx(conn):
        ratified = mandate.ratify(
            conn,
            core_digest_value=digest,
            signature_hex=authority_priv.sign(digest.encode("ascii")).hex(),
            authority_public_key=authority_pub,
            now=FROZEN_NOW,
        )
    assert ratified.authorised
    # What `executor.resume_ratification` does before it re-decides.
    with tx(conn):
        original = approvals.cas_resume_ratified(conn, pending.approval_id, FROZEN_NOW)
    resumed = original.model_copy(update={"request_id": make_request("x").request_id})
    result = decide_and_reserve(
        resumed,
        conn=conn,
        config=cfg,
        now=FROZEN_NOW,
        approved_override=True,
        consumes_approval=pending.approval_id,
    )
    assert isinstance(result, PermittedIntent) and result.bound_permit is not None

    assert _claims(result.bound_permit)["mandate"] == {
        "type": "onedoor/mandate-core-digest/1",
        "id": f"approval:{pending.approval_id}",
        "digest": digest,
    }
    seen: list[reader.OnedoorMandateReference] = []
    outcome = _verify(
        result.bound_permit,
        issuer_pub=issuer_pub,
        presenter_priv=presenter_priv,
        presenter_pub=presenter_pub,
        jkt=jkt,
        seen=seen,
    )
    assert outcome.startswith("verified"), outcome
    assert seen and not seen[0].consulted_without_ratification
    assert seen[0].ratified_approval_id == pending.approval_id


# --- the recipient-side reader --------------------------------------------------------


def test_id_equal_to_digest_reads_as_consulted_with_no_ratification() -> None:
    read = reader.read({"type": "onedoor/mandate-core-digest/1", "id": "d", "digest": "d"})
    assert read is not None
    assert read.consulted_without_ratification
    assert read.ratified_approval_id is None


def test_a_ratified_id_is_distinguished_from_a_consulted_one() -> None:
    read = reader.read(
        {"type": "onedoor/mandate-core-digest/1", "id": "approval:17", "digest": "d"}
    )
    assert read is not None
    assert not read.consulted_without_ratification
    assert read.ratified_approval_id == 17


def test_another_type_is_not_onedoors_to_read() -> None:
    assert reader.read({"type": "aae", "id": "x", "digest": "d"}) is None


@pytest.mark.parametrize(
    "ref",
    [
        {"type": "onedoor/mandate-core-digest/1", "id": "other", "digest": "d"},
        {"type": "onedoor/mandate-core-digest/1", "id": "approval:0", "digest": "d"},
        {"type": "onedoor/mandate-core-digest/1", "id": "approval:x", "digest": "d"},
        {"type": "onedoor/mandate-core-digest/1", "id": "d"},
        {"type": "onedoor/mandate-core-digest/1", "id": "", "digest": ""},
    ],
)
def test_onedoors_type_with_any_other_shape_is_malformed(ref: dict[str, object]) -> None:
    with pytest.raises(reader.MalformedMandateReference):
        reader.read(ref)


def test_the_reader_and_the_issuer_agree_on_type_and_prefix() -> None:
    """Kept in step by this test, since `onedoor.permit` imports nothing from the engine."""
    assert reader.ONEDOOR_MANDATE_TYPE == mandate.CORE_DIGEST_KIND
    built = mandate.reference("d", ratified_approval_id=5)
    assert built["id"].startswith(mandate.RATIFIED_ID_PREFIX)
    assert reader.RATIFIED_ID.fullmatch(built["id"]) is not None


# --- the issuer setting, off by default in 0.15 -----------------------------------------


def test_the_mandate_claim_is_off_by_default(config: EngineConfig) -> None:
    declared = next(f for f in dataclasses.fields(EngineConfig) if f.name == "permit_mandate_claim")
    assert declared.default is False
    assert config.permit_mandate_claim is False


def test_setting_off_a_consulted_permit_has_no_claim_and_a_0_14_recipient_verifies_it(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(conn, consults_mandate=True)
    issuer_priv, issuer_pub = _keypair()
    presenter_priv, presenter_pub = _keypair()
    _, authority_pub = _keypair()
    jkt = jwk.thumbprint(presenter_pub)
    cfg = _config(config, issuer_priv, mandate.MandateVerdict.PERMIT, authority_pub, claim=False)
    result = decide_and_reserve(_request(jkt), conn=conn, config=cfg, now=FROZEN_NOW)
    assert isinstance(result, PermittedIntent) and result.bound_permit is not None
    assert "mandate" not in _claims(result.bound_permit), "off means issued exactly as 0.14 issues"
    outcome = _verify(
        result.bound_permit,
        issuer_pub=issuer_pub,
        presenter_priv=presenter_priv,
        presenter_pub=presenter_pub,
        jkt=jkt,
        seen=[],
        with_evaluator=False,
    )
    assert outcome.startswith("verified"), outcome


def test_setting_on_a_recipient_with_no_evaluator_refuses_unless_listed_optional(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(conn, consults_mandate=True)
    issuer_priv, issuer_pub = _keypair()
    presenter_priv, presenter_pub = _keypair()
    _, authority_pub = _keypair()
    jkt = jwk.thumbprint(presenter_pub)
    cfg = _config(config, issuer_priv, mandate.MandateVerdict.PERMIT, authority_pub, claim=True)
    result = decide_and_reserve(_request(jkt), conn=conn, config=cfg, now=FROZEN_NOW)
    assert isinstance(result, PermittedIntent) and result.bound_permit is not None
    kwargs = dict(
        issuer_pub=issuer_pub,
        presenter_priv=presenter_priv,
        presenter_pub=presenter_pub,
        jkt=jkt,
        seen=[],
        with_evaluator=False,
    )
    refused = _verify(result.bound_permit, **kwargs)  # type: ignore[arg-type]
    assert refused.startswith("refused"), refused
    assert "no mandate evaluator configured" in refused
    listed = _verify(result.bound_permit, **kwargs, optional_action_types=frozenset({ACTION}))  # type: ignore[arg-type]
    assert listed.startswith("verified"), listed
