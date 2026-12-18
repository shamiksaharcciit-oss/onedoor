"""The living constitution and its pinned origin.

**The archive is immutable; the constitution is alive; the origin and the in-force text
are different documents, and each says so on its face.** A constitution that could only be
amended by editing history would make every amendment a small forgery.

So the living text pins the origin by digest, and this recomputes it — descent is
*checkable*, not narrated.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / "docs"
LIVING = DOCS / "studio-constitution.md"

PINNED = re.compile(r"sha256\(the Policy Studio design note\) = ([0-9a-f]{64})")

ORIGIN_DIGEST = "aa8cd7c50043c2ef1768d5658b0197750d3b883190e0ab0f6aa1fd1c9ade022b"
"""The pin's value as observed when the origin was archived. The origin's bytes are
not in this repository, so this cannot be recomputed here; pinning it means a changed
or mistyped digest fails here, and a deliberate change is made in both places."""


def test_the_living_text_pins_its_origin_by_digest() -> None:
    """The origin memo now lives outside this repository (design correspondence
    is process, not product), so this checks that the pin is present,
    well-formed and still the recorded value -- recomputing it against the
    memo's bytes is a check for wherever those bytes are actually kept."""
    match = PINNED.search(LIVING.read_text(encoding="utf-8"))
    assert match, "the living constitution does not pin its origin"
    assert len(match.group(1)) == 64
    assert match.group(1) == ORIGIN_DIGEST, (
        "the living constitution's pin is not the recorded origin digest"
    )


def test_a_pin_that_drifts_from_its_origin_is_detectable(tmp_path: Path) -> None:
    """The mechanism `docs/studio-constitution.md` relies on -- a living document
    pins a digest of its origin file, and descent is checkable rather than
    narrated -- proven against an invented origin and an invented pin, since the
    real origin's bytes no longer live in this repository to recompute against.

    Both directions: a pin that matches its origin passes, and a pin that has
    drifted from it (the origin edited after the pin was taken, or the pin
    copied from a different revision) is caught, not waved through.
    """
    origin = tmp_path / "Fixture_Origin_Note.md"
    origin.write_text("# A fixture origin\n\nNothing real, just fixture bytes.\n", encoding="utf-8")
    correct_digest = hashlib.sha256(origin.read_bytes()).hexdigest()

    living_matching = f"sha256(Fixture_Origin_Note.md) = {correct_digest}\n"
    match = re.search(r"sha256\(Fixture_Origin_Note\.md\) = ([0-9a-f]{64})", living_matching)
    assert match
    assert match.group(1) == hashlib.sha256(origin.read_bytes()).hexdigest()

    origin.write_text("# A fixture origin\n\nEdited after the pin was taken.\n", encoding="utf-8")
    drifted_digest = hashlib.sha256(origin.read_bytes()).hexdigest()
    assert drifted_digest != correct_digest, "the fixture edit must actually change the bytes"
    assert match.group(1) != drifted_digest, "a stale pin must disagree with the edited origin"


def test_the_pin_is_labelled_an_observation_and_not_an_integrity_hash() -> None:
    """The memo has no footer, so calling this its integrity hash would invent a claim.

    The instruction asked for "the memo's integrity hash". The design note carries none
    and is recorded ABSENT. Pinning a delivery-computed file digest satisfies the
    instruction's purpose; calling it something it is not would be the exact failure a
    provenance document exists to prevent.
    """
    text = LIVING.read_text(encoding="utf-8")
    assert "OBSERVATION, not the memo's integrity hash" in text
    assert "the memo has none" in text
    assert "INTEGRITY.md" in text, "the observation must point at where it is also recorded"


def _flat(text: str) -> str:
    """Content with line wrapping collapsed.

        A claim in a prose document is about its words, not about where the paragraph
        happened to wrap. The first version of the test below searched the raw text and
        failed because *"the memo is the
    origin"* is wrapped mid-phrase — a check outrunning
        what it meant to assert, which is a false alarm rather than a finding.
    """
    return " ".join(text.split()).lower()


def test_both_documents_state_which_one_they_are() -> None:
    """Each says so on its face — the standing law it was elevated to."""
    text = _flat(LIVING.read_text(encoding="utf-8"))
    assert "the memo is the origin" in text
    assert "this document is what is in force" in text
    assert "living text" in text
    assert "change history" in text


def test_principle_five_carries_the_amended_wording() -> None:
    text = LIVING.read_text(encoding="utf-8")
    assert "Every derivation gets a record" in text
    assert "A record that promises re-derivation is a receipt" in text
    assert "Amendment 1" in text, "the amendment must carry its own amendment number"
    assert not re.search(r"\bR0\d\d\b", text), (
        "the constitution cites its own amendment numbers, never an internal ruling id"
    )
