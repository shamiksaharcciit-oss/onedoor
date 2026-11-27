"""`check_approval_packet_v1.py` -- the second, independent implementation
(imports nothing from `onedoor`, standard library only) -- against
docs/approval-packet-v1.vectors.json, the committed, frozen pack. Every
round-trip test that needs to rebuild and digest a packet without calling
the producer (ruling 30yj Section 1) reuses this module; this file is
what shows that module itself is correct, by reproducing all twelve
vectors' `packet_digest` and `canonical_bytes`, and, where present, their
`redacted_value_digest` and `decision`/`basis`.

The same relationship `test_confirmation_vectors_4.py` already has to
`check_confirmation_rows_4.py`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.vectors import check_approval_packet_v1 as checker

_VECTORS_PATH = Path(__file__).parents[2] / "docs" / "approval-packet-v1.vectors.json"


def _load() -> dict:  # type: ignore[type-arg]
    return json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))


def test_every_vector_in_the_file_has_no_failure() -> None:
    doc = _load()
    failures = checker.check_vectors(doc)
    assert failures == []


@pytest.mark.parametrize("vector_id", [f"V{n:02d}" for n in range(1, 13)])
def test_each_vector_individually(vector_id: str) -> None:
    doc = _load()
    by_id = {v["id"]: v for v in doc["vectors"]}
    vector = by_id[vector_id]
    packet = vector["packet"]
    assert checker.canonical_bytes(packet) == vector["canonical_bytes"].encode("utf-8")
    assert checker.digest(checker.PACKET_DOMAIN_TAG, packet) == vector["packet_digest"]


def test_v01_and_v10_are_byte_identical() -> None:
    doc = _load()
    by_id = {v["id"]: v for v in doc["vectors"]}
    assert by_id["V01"]["packet_digest"] == by_id["V10"]["packet_digest"]
