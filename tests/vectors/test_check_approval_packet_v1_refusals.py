"""`check_approval_packet_v1.classify_packet` -- the independent checker's
own refusal classifier. Refusals live in the checker, never in onedoor's
producer, since the producer never parses a packet from outside. Four
codes, kept apart because a reader acts differently on each:
`"digest-mismatch"`, `"malformed:<member>"`, `"unsupported-format"`,
`"not-canonicalizable"`. Each case here is hand-built, not read from
docs/approval-packet-v1.vectors.json -- that file's own negative vectors
and the producer-side regression test are a separate commit; this one
exercises the classifier's mechanics directly, as its own first test.
"""

from __future__ import annotations

from tests.vectors import check_approval_packet_v1 as checker

_V01_TEXT = (
    '{"action_type":"payments.transfer","approval_id":1001,"cost_eur":"250",'
    '"created_at":"2026-11-20T10:00:00Z","expires_at":"2026-11-20T10:15:00Z",'
    '"format":"onedoor-approval-packet/1",'
    '"params":{"note":"autumn invoice settlement","recipient":"acct-123"},'
    '"policy_version":"' + "a" * 64 + '","proposed_by":"agent-finance-1",'
    '"rule":"bounds","tier":"confirm"}'
)
_V01_DIGEST = "sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg=:"


def test_a_valid_packet_against_its_own_digest_is_accepted() -> None:
    assert checker.classify_packet(_V01_TEXT, recorded_digest=_V01_DIGEST) is None


def test_one_byte_changed_is_digest_mismatch() -> None:
    tampered = _V01_TEXT.replace("acct-123", "acct-124")
    assert checker.classify_packet(tampered, recorded_digest=_V01_DIGEST) == "digest-mismatch"


def test_cost_eur_as_a_number_is_malformed_cost_eur() -> None:
    text = _V01_TEXT.replace('"cost_eur":"250"', '"cost_eur":250')
    assert checker.classify_packet(text, recorded_digest=_V01_DIGEST) == "malformed:cost_eur"


def test_created_at_as_a_number_is_malformed_created_at() -> None:
    text = _V01_TEXT.replace('"created_at":"2026-11-20T10:00:00Z"', '"created_at":20261120100000')
    assert checker.classify_packet(text, recorded_digest=_V01_DIGEST) == "malformed:created_at"


def test_a_duplicate_member_at_any_depth_is_malformed_duplicate_key() -> None:
    text = _V01_TEXT.replace(
        '"recipient":"acct-123"', '"recipient":"acct-123","recipient":"acct-999"'
    )
    assert checker.classify_packet(text, recorded_digest=_V01_DIGEST) == "malformed:duplicate-key"


def test_a_digest_with_the_wrong_scheme_prefix_is_malformed_packet_digest() -> None:
    wrong_scheme = "sha256:5a52b15f884b64fd46be0623f6a37ab062a483fadcf0bffcb83442e3957405c8"
    assert (
        checker.classify_packet(_V01_TEXT, recorded_digest=wrong_scheme)
        == "malformed:packet_digest"
    )


def test_an_unpadded_base64_digest_is_malformed_packet_digest() -> None:
    unpadded = "sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg:"
    assert checker.classify_packet(_V01_TEXT, recorded_digest=unpadded) == "malformed:packet_digest"


def test_a_31_byte_digest_is_malformed_packet_digest() -> None:
    short = "sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0BQ==:"
    assert checker.classify_packet(_V01_TEXT, recorded_digest=short) == "malformed:packet_digest"


def test_an_unknown_format_value_is_unsupported_format() -> None:
    text = _V01_TEXT.replace(
        '"format":"onedoor-approval-packet/1"', '"format":"onedoor-approval-packet/2"'
    )
    assert checker.classify_packet(text) == "unsupported-format"


def test_a_non_string_format_is_malformed_packet_format() -> None:
    text = _V01_TEXT.replace('"format":"onedoor-approval-packet/1"', '"format":1')
    assert checker.classify_packet(text) == "malformed:packet_format"


def test_a_non_bmp_key_is_not_canonicalizable() -> None:
    text = _V01_TEXT.replace(
        '"params":{"note":"autumn invoice settlement","recipient":"acct-123"}',
        '"params":{"":"value-for-k1","\U0001f600":"value-for-k2"}',
    )
    assert checker.classify_packet(text) == "not-canonicalizable"
