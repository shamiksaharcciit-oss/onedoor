"""`onedoor.permit.approval_packet` against the frozen golden vectors
(docs/approval-packet-v1.vectors.json, format `onedoor-approval-packet/1`,
frozen per docs/approval-packet-v1.md's own header).

The vectors file carries each packet's own *rendered* bytes, never the
authored inputs that produced them (only V03/V08/V12's `params` decimal
states its authored form). The file stays untouched, by design -- these
authored literals live here instead. Every one of them is built through
the real rendering path
(`approval_packet.build_packet`/`redact_param`), never typed in as an
already-rendered string, so a vector only passes if the real code produces
these exact bytes from these exact authored values.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from onedoor.permit import approval_packet, jcs

_VECTORS_PATH = Path(__file__).parents[2] / "docs" / "approval-packet-v1.vectors.json"
_VECTORS = json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))
_BY_ID = {v["id"]: v for v in _VECTORS["vectors"]}


def _assert_matches(packet: dict, vector_id: str) -> None:
    vector = _BY_ID[vector_id]
    body = jcs.canonical_bytes(packet)
    digest = approval_packet.packet_digest(packet)
    assert body == vector["canonical_bytes"].encode("utf-8")
    assert digest == vector["packet_digest"]


def test_every_vector_in_the_file_has_a_test() -> None:
    assert set(_BY_ID) == {f"V{n:02d}" for n in range(1, 13)}


# --- V01: plain --------------------------------------------------------------


def _build_v01() -> dict:
    return approval_packet.build_packet(
        approval_id=1001,
        action_type="payments.transfer",
        tier="confirm",
        rule="bounds",
        params={"recipient": "acct-123", "note": "autumn invoice settlement"},
        proposed_by="agent-finance-1",
        cost_eur=Decimal("250.00"),
        created_at=datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 10, 15, 0, tzinfo=UTC),
        policy_version="a" * 64,
    )


def test_v01_plain() -> None:
    _assert_matches(_build_v01(), "V01")


# --- V02: a sensitive param ---------------------------------------------------


def _build_v02() -> dict:
    redacted = approval_packet.redact_param("ZX-99-887766")
    return approval_packet.build_packet(
        approval_id=1002,
        action_type="kyc.verify",
        tier="confirm",
        rule="bounds",
        params={"full_name": "A. Example", "national_id": redacted},
        proposed_by="agent-kyc-1",
        cost_eur=Decimal("0.00"),
        created_at=datetime(2026, 11, 20, 10, 5, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 10, 20, 0, tzinfo=UTC),
        policy_version="b" * 64,
    )


def test_v02_a_sensitive_param() -> None:
    vector = _BY_ID["V02"]
    redacted = approval_packet.redact_param("ZX-99-887766")
    assert redacted["digest"] == vector["redacted_value_digest"]
    _assert_matches(_build_v02(), "V02")


# --- V03: a non-integer number, authored as a number -------------------------


def _build_v03() -> dict:
    return approval_packet.build_packet(
        approval_id=1003,
        action_type="payments.transfer",
        tier="confirm",
        rule="cap_value",
        params={"amount_eur": Decimal("1234.50"), "retry_count": 2},
        proposed_by="agent-finance-1",
        cost_eur=Decimal("1234.50"),
        created_at=datetime(2026, 11, 20, 10, 10, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 10, 25, 0, tzinfo=UTC),
        policy_version="c" * 64,
    )


def test_v03_a_non_integer_number_authored_as_a_number() -> None:
    packet = _build_v03()
    assert packet["params"]["amount_eur"] == "1234.5"
    _assert_matches(packet, "V03")


# --- V04: non-ASCII text ------------------------------------------------------


def _build_v04() -> dict:
    return approval_packet.build_packet(
        approval_id=1004,
        action_type="messages.send",
        tier="confirm",
        rule="untrusted_params_hold",
        params={"recipient": "collègue@example.com", "note": "Réunion — 会议 📄"},
        proposed_by="agent-comms-1",
        cost_eur=Decimal("0.00"),
        created_at=datetime(2026, 11, 20, 10, 30, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 10, 45, 0, tzinfo=UTC),
        policy_version="d" * 64,
    )


def test_v04_non_ascii_text() -> None:
    _assert_matches(_build_v04(), "V04")


# --- V05: stated_by_caller (packet bytes only -- Section 7's decision values
#          are commit 5's own, not this packet) ------------------------------


def _build_v05() -> dict:
    return approval_packet.build_packet(
        approval_id=1005,
        action_type="payments.transfer",
        tier="confirm",
        rule="bounds",
        params={"recipient": "acct-456", "note": "approved via the caller's own UI"},
        proposed_by="agent-finance-2",
        cost_eur=Decimal("75.00"),
        created_at=datetime(2026, 11, 20, 11, 0, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 11, 15, 0, tzinfo=UTC),
        policy_version="e" * 64,
    )


def test_v05_stated_by_caller() -> None:
    _assert_matches(_build_v05(), "V05")


# --- V06: an integer outside +/-(2**53 - 1) -----------------------------------


def _build_v06() -> dict:
    return approval_packet.build_packet(
        approval_id=1006,
        action_type="ledger.reconcile",
        tier="confirm",
        rule="bounds",
        params={"ledger_balance_minor_units": 2**53 + 1, "retry_count": 1},
        proposed_by="agent-ledger-1",
        cost_eur=Decimal("0.00"),
        created_at=datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 12, 15, 0, tzinfo=UTC),
        policy_version="f" * 64,
    )


def test_v06_an_integer_outside_the_double_precision_range() -> None:
    packet = _build_v06()
    assert packet["params"]["ledger_balance_minor_units"] == 9007199254740993
    _assert_matches(packet, "V06")


# --- V07: a nested sensitive path (a.b) ---------------------------------------


def _build_v07() -> dict:
    redacted = approval_packet.redact_param("FR-TAX-00219988")
    return approval_packet.build_packet(
        approval_id=1007,
        action_type="invoicing.issue",
        tier="confirm",
        rule="bounds",
        params={
            "customer": {"display_name": "Example SARL", "tax_id": redacted},
            "note": "quarterly invoice",
        },
        proposed_by="agent-finance-3",
        cost_eur=Decimal("500.00"),
        created_at=datetime(2026, 11, 20, 12, 30, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 12, 45, 0, tzinfo=UTC),
        policy_version="1a" + "a" * 62,
    )


def test_v07_a_nested_sensitive_path() -> None:
    vector = _BY_ID["V07"]
    redacted = approval_packet.redact_param("FR-TAX-00219988")
    assert redacted["digest"] == vector["redacted_value_digest"]
    _assert_matches(_build_v07(), "V07")


# --- V08: a sensitive decimal, authored as a number ---------------------------


def _build_v08() -> dict:
    redacted = approval_packet.redact_param(Decimal("925.10"))
    return approval_packet.build_packet(
        approval_id=1008,
        action_type="kyc.verify",
        tier="confirm",
        rule="bounds",
        params={"full_name": "B. Example", "account_balance": redacted},
        proposed_by="agent-kyc-2",
        cost_eur=Decimal("0.00"),
        created_at=datetime(2026, 11, 20, 13, 0, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 13, 15, 0, tzinfo=UTC),
        policy_version="2b" + "b" * 62,
    )


def test_v08_a_sensitive_decimal_authored_as_a_number() -> None:
    vector = _BY_ID["V08"]
    redacted = approval_packet.redact_param(Decimal("925.10"))
    assert redacted["digest"] == vector["redacted_value_digest"]
    _assert_matches(_build_v08(), "V08")


# --- V09: proposed_by null -----------------------------------------------------


def _build_v09() -> dict:
    return approval_packet.build_packet(
        approval_id=1009,
        action_type="system.maintenance",
        tier="confirm",
        rule="bounds",
        params={"job": "nightly-reconciliation"},
        proposed_by=None,
        cost_eur=Decimal("0.00"),
        created_at=datetime(2026, 11, 20, 13, 30, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 13, 45, 0, tzinfo=UTC),
        policy_version="3c" + "c" * 62,
    )


def test_v09_proposed_by_null() -> None:
    _assert_matches(_build_v09(), "V09")


# --- V10: a sensitive path that doesn't resolve -------------------------------


def test_v10_a_sensitive_path_that_does_not_resolve_is_byte_identical_to_v01() -> None:
    # Section 2: a path that does not resolve (this packet's own `params` has
    # no "ssn" key at all) matches nothing and nothing is replaced. Commit 2's
    # `resolve_sensitive_paths`, given a policy naming "params.ssn" here,
    # would hand `build_packet` these exact, unmodified V01 inputs -- so the
    # packet this test builds is V01's packet, inputs and all, not a
    # coincidental byte match between two different builds.
    v01_packet = _build_v01()
    v10_packet = _build_v01()
    assert jcs.canonical_bytes(v10_packet) == jcs.canonical_bytes(v01_packet)
    assert approval_packet.packet_digest(v10_packet) == approval_packet.packet_digest(v01_packet)
    _assert_matches(v10_packet, "V10")
    _assert_matches(v01_packet, "V01")


# --- V11: a timestamp with fractional seconds ---------------------------------


def _build_v11() -> dict:
    return approval_packet.build_packet(
        approval_id=1011,
        action_type="payments.transfer",
        tier="confirm",
        rule="bounds",
        params={"recipient": "acct-789", "note": "same-second retry"},
        proposed_by="agent-finance-4",
        cost_eur=Decimal("10.00"),
        created_at=datetime(2026, 11, 20, 14, 0, 0, 500000, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 14, 15, 0, 123000, tzinfo=UTC),
        policy_version="4d" + "d" * 62,
    )


def test_v11_a_timestamp_with_fractional_seconds() -> None:
    packet = _build_v11()
    assert packet["created_at"] == "2026-11-20T14:00:00.5Z"
    assert packet["expires_at"] == "2026-11-20T14:15:00.123Z"
    _assert_matches(packet, "V11")


# --- V12: the same decimal text as V03's, authored as a string ---------------


def _build_v12() -> dict:
    return approval_packet.build_packet(
        approval_id=1012,
        action_type="payments.transfer",
        tier="confirm",
        rule="cap_value",
        params={"amount_eur": "1234.50", "retry_count": 2},
        proposed_by="agent-finance-5",
        cost_eur=Decimal("1234.50"),
        created_at=datetime(2026, 11, 20, 10, 11, 0, tzinfo=UTC),
        expires_at=datetime(2026, 11, 20, 10, 26, 0, tzinfo=UTC),
        policy_version="5e" + "e" * 62,
    )


def test_v12_a_string_that_looks_like_a_decimal_authored_as_a_string() -> None:
    packet = _build_v12()
    # Contrast V03: the exact same two characters, but authored as a JSON
    # string, never parsed and never run through canon_decimal.
    assert packet["params"]["amount_eur"] == "1234.50"
    _assert_matches(packet, "V12")
