"""The action digest side of 30zzl/30zzo's key pair, pinned as a real test
-- the packet side already has this as negative vector N10
(docs/approval-packet-v1.vectors.json), checked against the independent
checker's `not-canonicalizable`. `onedoor.permit.action.action_digest`
goes through the same restricted JCS (`onedoor.permit.jcs`), so it refuses
the identical pair, and for the identical reason: U+E000 is a single BMP
code unit, but U+1F600 is a UTF-16 surrogate pair whose first unit
(0xD83D) sorts below U+E000 -- the one case code-point order and
UTF-16-code-unit order disagree, which `jcs.py` refuses rather than get
wrong.
"""

from __future__ import annotations

from onedoor.permit import jcs
from onedoor.permit.action import action_digest

NON_BMP_PAIR = {"": "value-for-k1", "\U0001f600": "value-for-k2"}


def test_the_action_digest_refuses_the_non_bmp_key_pair() -> None:
    action_object = {"action_type": "demo.key_order_test", **NON_BMP_PAIR}
    try:
        action_digest(action_object)
    except jcs.NotCanonicalizable:
        pass
    else:
        raise AssertionError("expected NotCanonicalizable, but action_digest returned")


def test_a_bmp_only_control_pair_is_unchanged() -> None:
    """Two BMP-only keys sort the same way under code point and under
    UTF-16 code unit alike -- no divergence, so no refusal, and the
    digest is the real one `action_digest` already produced before the
    non-BMP guard existed (hardcoded, not merely compared against itself,
    so a later change to the guard that also touched the BMP path would
    be caught here)."""
    bmp_pair = {"": "value-for-k1", "￿": "value-for-k2"}
    action_object = {"action_type": "demo.key_order_test", **bmp_pair}
    assert action_digest(action_object) == "sha-256=:p6if4HHNm8hCm7dulOcx22TlXkM5MgFspdsw6axfido=:"
