"""The real producer (`onedoor.permit.approval_packet.build_packet`), fed
each vector's own authored inputs, checked against
docs/approval-packet-v1.vectors.json by `check_approval_packet_v1.py` --
the second, independent implementation -- never by onedoor's own
`jcs.canonical_bytes`/`approval_packet.packet_digest`.

`tests/permit/test_approval_packet_vectors.py` already builds each vector
this same way and checks it, but against onedoor's own canonicalizer: the
producer checking itself. This file reuses its twelve `_build_vNN()`
builders (standard library only on the checking side) so the same packets
are, independently, shown correct.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.permit import test_approval_packet_vectors as producer
from tests.vectors import check_approval_packet_v1 as checker

_VECTORS_PATH = Path(__file__).parents[2] / "docs" / "approval-packet-v1.vectors.json"
_VECTORS = json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))
_BY_ID = {v["id"]: v for v in _VECTORS["vectors"]}

_BUILDERS = {
    "V01": producer._build_v01,
    "V02": producer._build_v02,
    "V03": producer._build_v03,
    "V04": producer._build_v04,
    "V05": producer._build_v05,
    "V06": producer._build_v06,
    "V07": producer._build_v07,
    "V08": producer._build_v08,
    "V09": producer._build_v09,
    "V10": producer._build_v01,  # V10 is V01's own inputs again (byte-identical)
    "V11": producer._build_v11,
    "V12": producer._build_v12,
}


def test_every_vector_has_a_builder() -> None:
    assert set(_BUILDERS) == {f"V{n:02d}" for n in range(1, 13)}


@pytest.mark.parametrize("vector_id", sorted(_BUILDERS))
def test_the_real_producer_matches_the_vector_independently(vector_id: str) -> None:
    packet = _BUILDERS[vector_id]()
    vector = _BY_ID[vector_id]
    assert checker.canonical_bytes(packet) == vector["canonical_bytes"].encode("utf-8")
    assert checker.digest(checker.PACKET_DOMAIN_TAG, packet) == vector["packet_digest"]


@pytest.mark.parametrize("vector_id", sorted(_BUILDERS))
def test_the_real_producer_never_trips_the_checkers_new_refusal_codes(vector_id: str) -> None:
    """The refusal codes live only in the checker; onedoor's producer never
    parses a packet from outside, so it is guarded by a test instead,
    showing every packet it builds passes the checker's own form checks --
    never digest-mismatch, malformed:<member>, unsupported-format, or
    not-canonicalizable."""
    packet = _BUILDERS[vector_id]()
    vector = _BY_ID[vector_id]
    text = checker.canonical_bytes(packet).decode("utf-8")
    assert checker.classify_packet(text, recorded_digest=vector["packet_digest"]) is None
