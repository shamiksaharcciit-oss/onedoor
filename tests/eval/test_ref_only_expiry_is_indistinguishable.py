"""The regression test for the ref-only guarantee `appr_expired_then_retried`
exists for: an approval presented again by its `approval_ref` alone, after it
expired unanswered, answers exactly as a ref that never existed does.
`onedoor/guardrail/approval_ref.py` promises it ("the caller cannot distinguish
`unknown` from `expired` by behaviour"), and `CheckId.APPROVAL_EXPIRED` in
`onedoor/guardrail/models.py` keeps this path out of its denial for that reason.

Slow, end to end: the real service, the eval's own two-second approval expiry,
and the whole reply compared -- not just decision and reason. Only identifiers
minted per request differ (`_PER_REQUEST`); anything else that differed would
tell a prober the ref had existed.
"""

from __future__ import annotations

import sqlite3
import tempfile
import time
from contextlib import closing

from eval.harness import service
from eval.harness.cli import APPROVAL_TTL_SECONDS

BODY = {"action_type": "records.delete", "params": {"table": "users", "record_id": "55"}}

# Minted fresh for every request, so they differ between any two calls whatever the
# ref; decision_ref.decision_digest covers its own request_id.
_PER_REQUEST = ("approval_id", "audit_id", "request_id")
_PER_REQUEST_DECISION_REF = ("request_id", "decision_digest")


def _caller_visible(reply: dict) -> dict:
    out = {k: v for k, v in reply.items() if k not in _PER_REQUEST}
    ref = out.get("decision_ref")
    if isinstance(ref, dict):
        out["decision_ref"] = {k: v for k, v in ref.items() if k not in _PER_REQUEST_DECISION_REF}
    return out


def test_an_expired_ref_answers_exactly_as_a_ref_that_never_existed() -> None:
    db_path = tempfile.mktemp(suffix=".db")
    with service.start(db_path, approval_ttl_seconds=APPROVAL_TTL_SECONDS) as svc:
        first = svc.decide.decide(dict(BODY))
        assert first["decision"] == "proposed"
        own_ref = first["approval_id"]
        time.sleep(APPROVAL_TTL_SECONDS + 0.5)

        never_issued = own_ref + 10_000
        with closing(sqlite3.connect(db_path)) as conn:
            assert (
                conn.execute("SELECT 1 FROM approvals WHERE id=?", (never_issued,)).fetchone()
                is None
            ), "the comparison ref must not exist"

        expired = svc.decide.decide({**BODY, "approval_ref": own_ref})
        unknown = svc.decide.decide({**BODY, "approval_ref": never_issued})

    assert (expired["decision"], expired["reason"]) == ("proposed", "tier_confirm")
    assert _caller_visible(expired) == _caller_visible(unknown)
