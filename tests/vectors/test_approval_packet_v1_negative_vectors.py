"""docs/approval-packet-v1.vectors.json's `negative_vectors` array, each
checked against `check_approval_packet_v1.classify_packet` -- the one
place these refusals live, since onedoor's own producer never parses a
packet from outside and has nothing to refuse.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.vectors import check_approval_packet_v1 as checker

_VECTORS_PATH = Path(__file__).parents[2] / "docs" / "approval-packet-v1.vectors.json"


def _load() -> dict:  # type: ignore[type-arg]
    return json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))


def test_ten_negative_vectors_are_present() -> None:
    doc = _load()
    assert {v["id"] for v in doc["negative_vectors"]} == {f"N{n:02d}" for n in range(1, 11)}


@pytest.mark.parametrize("vector_id", [f"N{n:02d}" for n in range(1, 11)])
def test_each_negative_vector_is_refused_with_its_own_code(vector_id: str) -> None:
    doc = _load()
    by_id = {v["id"]: v for v in doc["negative_vectors"]}
    vector = by_id[vector_id]
    got = checker.classify_packet(vector["packet_text"], recorded_digest=vector["recorded_digest"])
    assert got == vector["expect_refusal"], (
        f"{vector_id} ({vector['case']}): expected {vector['expect_refusal']!r}, got {got!r}"
    )
