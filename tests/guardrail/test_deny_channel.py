"""`approvals.deny()` gains `channel` (0.13, approval-packet-v1.md Section
8) -- the same three values and the same meaning `cas_approve` already has,
so a denial made through a caller's own interface records `basis` the same
way an approval made the same way does.
"""

from __future__ import annotations

from sqlite3 import Connection

from onedoor.guardrail import approvals
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute
from onedoor.guardrail.registry import ConnectorRegistry
from tests.conftest import make_request


def _propose(conn: Connection, registry: ConnectorRegistry, config: EngineConfig, now):  # type: ignore[no-untyped-def]
    req = make_request("demo.confirm", now=now)
    result = evaluate_and_execute(req, conn=conn, registry=registry, config=config, now=now)
    assert result.approval_id is not None
    return result.approval_id


def _decided_channel(conn: Connection, approval_id: int) -> str | None:
    row = conn.execute(
        "SELECT decided_channel FROM approvals WHERE id=?", (approval_id,)
    ).fetchone()
    assert row is not None
    return row["decided_channel"]


def test_each_channel_value_persists_and_reads_back(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    now = make_request("demo.confirm").created_at
    for channel in ("key", "link", "library"):
        aid = _propose(conn, registry, config, now)
        approvals.deny(conn, aid, "sess-1", now, channel=channel)
        assert _decided_channel(conn, aid) == channel


def test_an_omitted_channel_leaves_the_column_null(
    conn: Connection, registry: ConnectorRegistry, config: EngineConfig
) -> None:
    now = make_request("demo.confirm").created_at
    aid = _propose(conn, registry, config, now)
    approvals.deny(conn, aid, "sess-1", now)
    assert _decided_channel(conn, aid) is None
