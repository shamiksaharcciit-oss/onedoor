"""`_audit_append`'s Section 7 defaults (`decision.py`) must apply ONLY
when resuming an approval -- `resumed_packet_digest`/`resumed_packet_format`/
`resumed_basis`/`resumed_renderer` all stay `None` for an ordinary, fresh
decision, so every `audit.append` call site routed through the one helper
still writes none of the four for it. Covers three structurally different
`audit.append` call sites: an immediate Tier-1 permit (`kind="exec_intent"`),
a fresh Tier-3 propose (`kind="decision"`, PROPOSED), and a fresh kill-switch
denial (`kind="decision"`, DENIED) -- none of them a resumption of anything.
"""

from __future__ import annotations

from sqlite3 import Connection

from onedoor.guardrail import killswitch
from onedoor.guardrail.decision import PermittedIntent, decide_and_reserve
from onedoor.guardrail.executor import EngineConfig
from onedoor.guardrail.models import ActionResult, CheckId, Decision
from tests.conftest import FROZEN_NOW, make_request

_FOUR = ("packet_digest", "packet_format", "basis", "renderer")


def _row(conn: Connection, audit_id: int) -> dict[str, object]:
    row = conn.execute(
        f"SELECT {', '.join(_FOUR)} FROM actions_audit WHERE id=?", (audit_id,)
    ).fetchone()
    assert row is not None
    return dict(row)


def test_a_fresh_tier1_permit_writes_none_of_the_four(
    conn: Connection, config: EngineConfig
) -> None:
    result = decide_and_reserve(
        make_request("demo.slow", now=FROZEN_NOW), conn=conn, config=config, now=FROZEN_NOW
    )
    assert isinstance(result, PermittedIntent)
    assert _row(conn, result.intent_audit_id) == dict.fromkeys(_FOUR, None)


def test_a_fresh_tier3_propose_writes_none_of_the_four(
    conn: Connection, config: EngineConfig
) -> None:
    result = decide_and_reserve(
        make_request("demo.confirm", now=FROZEN_NOW), conn=conn, config=config, now=FROZEN_NOW
    )
    assert isinstance(result, ActionResult)
    assert result.decision.decision == Decision.PROPOSED
    assert result.audit_id is not None
    assert _row(conn, result.audit_id) == dict.fromkeys(_FOUR, None)


def test_a_fresh_kill_switch_denial_writes_none_of_the_four(
    conn: Connection, config: EngineConfig
) -> None:
    killswitch.set_engaged(conn, True)
    result = decide_and_reserve(
        make_request("demo.confirm", now=FROZEN_NOW), conn=conn, config=config, now=FROZEN_NOW
    )
    assert isinstance(result, ActionResult)
    assert result.decision.decision == Decision.DENIED
    assert result.decision.reason_code == CheckId.KILL_SWITCH
    assert result.audit_id is not None
    assert _row(conn, result.audit_id) == dict.fromkeys(_FOUR, None)
