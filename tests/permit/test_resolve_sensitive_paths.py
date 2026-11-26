"""`onedoor.permit.approval_packet.resolve_sensitive_paths` (Section 2),
checked against the same plaintexts and redacted-value digests the frozen
vectors (docs/approval-packet-v1.vectors.json) already state for V02, V07,
V08 and V10 -- so a case here passes only if it reproduces exactly what the
real packet-building path (test_approval_packet_vectors.py) already proved
correct for those same values.
"""

from __future__ import annotations

from decimal import Decimal

from onedoor.permit.approval_packet import redact_param, resolve_sensitive_paths


def test_a_single_segment_path_is_redacted() -> None:
    # V02: sensitive_path "params.national_id" -> the path "national_id".
    params = {"full_name": "A. Example", "national_id": "ZX-99-887766"}
    result = resolve_sensitive_paths(params, ["national_id"])
    assert result["national_id"] == redact_param("ZX-99-887766")
    assert (
        result["national_id"]["digest"] == "sha-256=:Q1A6WnA5wUk2rDdSj9a6n0sFP1XZmlG25LK1T5GiHrc=:"
    )
    assert result["full_name"] == "A. Example"
    # The input is not mutated.
    assert params["national_id"] == "ZX-99-887766"


def test_a_nested_path_a_dot_b_is_redacted() -> None:
    # V07: sensitive_path "params.customer.tax_id" -> the path "customer.tax_id".
    params = {
        "customer": {"display_name": "Example SARL", "tax_id": "FR-TAX-00219988"},
        "note": "quarterly invoice",
    }
    result = resolve_sensitive_paths(params, ["customer.tax_id"])
    assert result["customer"]["tax_id"]["digest"] == (
        "sha-256=:KwwoJ7ai0qBZh5to2GiNVm9amcD7iwvdzvT963KghiU=:"
    )
    assert result["customer"]["display_name"] == "Example SARL"
    # The input's nested dict is not mutated either.
    assert params["customer"]["tax_id"] == "FR-TAX-00219988"


def test_a_sensitive_decimal_is_rendered_per_section_4_before_the_digest() -> None:
    # V08: the plaintext is a Decimal authored as a number ("925.10"); the
    # digest is over its Section-4 rendering ("925.1"), never the as-authored
    # text and never a Decimal object.
    params = {"full_name": "B. Example", "account_balance": Decimal("925.10")}
    result = resolve_sensitive_paths(params, ["account_balance"])
    assert result["account_balance"]["digest"] == (
        "sha-256=:qFYGH3n5giDHTSf//joednocFE96SfSjjcBlRbioClg=:"
    )
    assert result["account_balance"] == redact_param(Decimal("925.10"))


def test_a_path_that_does_not_resolve_leaves_params_unchanged() -> None:
    # V10: policy names "params.ssn" but this params has no "ssn" key.
    params = {"recipient": "acct-123", "note": "autumn invoice settlement"}
    result = resolve_sensitive_paths(params, ["ssn"])
    assert result == params


def test_a_path_through_a_non_object_value_does_not_resolve() -> None:
    # A non-final segment landing on a non-dict value (here, a string) is the
    # same "does not resolve" case as a missing key -- never an error.
    params = {"customer": "a bare string, not an object"}
    result = resolve_sensitive_paths(params, ["customer.tax_id"])
    assert result == params


def test_a_path_through_a_list_does_not_resolve() -> None:
    # Section 2: arrays are out of scope for /1. A path whose resolution
    # would have to pass through a list segment simply does not match.
    params = {"customers": [{"tax_id": "FR-TAX-00219988"}]}
    result = resolve_sensitive_paths(params, ["customers.tax_id"])
    assert result == params


def test_multiple_paths_each_resolve_independently() -> None:
    params = {"a": "secret-a", "b": "secret-b", "c": "not sensitive"}
    result = resolve_sensitive_paths(params, ["a", "b"])
    assert result["a"] == redact_param("secret-a")
    assert result["b"] == redact_param("secret-b")
    assert result["c"] == "not sensitive"
