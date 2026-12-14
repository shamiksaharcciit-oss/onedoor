"""Growth decisions, read straight from the growth record for the usual views.

Studio's history and the viewer show growth decisions beside the actions. They read
them here, from `growth_events`, and from nowhere else: growth decisions are not rows of
`actions_audit`, are not in its hash chain, its receipts or its export, and nothing here
copies them anywhere. Every query is a `SELECT`; there is no table or cache of its own.

Each entry is labelled with where it comes from (`SOURCE_LABEL`), so no view suggests it
is part of the audit chain. The growth record's own export is
`python -m onedoor.growth export`.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

SOURCE_LABEL = "growth record"
"""Shown on every growth entry, in every view."""

SOURCE_NOTE = (
    "Growth decisions are read from the growth record, not the audit chain: they are "
    "not rows of the audit log, its receipts or its export. Their own export is "
    "`python -m onedoor.growth export`."
)
"""Shown once above the growth entries."""

DEFAULT_LIMIT = 50


@dataclass(frozen=True)
class GrowthDecision:
    """One event of a growth record, as a view shows it."""

    created_at: str
    workflow: str
    position: int
    event_id: str
    kind: str
    verdict: str
    tier: str
    ratifier: str
    refusal_reason: str | None
    source: str = SOURCE_LABEL


def _has_growth_record(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_events'"
    ).fetchone()
    return row is not None


def latest(
    conn: sqlite3.Connection, limit: int = DEFAULT_LIMIT
) -> tuple[tuple[GrowthDecision, ...], int]:
    """The most recent growth decisions across every workflow, newest first, and how many
    there are in all. Empty for a store with no growth record."""
    if not _has_growth_record(conn):
        return (), 0
    total = int(conn.execute("SELECT COUNT(*) AS n FROM growth_events").fetchone()["n"])
    rows = conn.execute(
        "SELECT workflow, position, event_id, kind, verdict, event_json, created_at "
        "FROM growth_events ORDER BY created_at DESC, workflow, position DESC LIMIT ?",
        (limit,),
    ).fetchall()
    out = []
    for row in rows:
        event = json.loads(row["event_json"])
        approval = event.get("approval", {})
        refusal = event.get("payload", {}).get("refusal_reason")
        out.append(
            GrowthDecision(
                created_at=str(row["created_at"]),
                workflow=str(row["workflow"]),
                position=int(row["position"]),
                event_id=str(row["event_id"]),
                kind=str(row["kind"]),
                verdict=str(row["verdict"]),
                tier=str(approval.get("tier", "")),
                ratifier=str(approval.get("ratifier", "")),
                refusal_reason=None if refusal is None else str(refusal),
            )
        )
    return tuple(out), total


@dataclass(frozen=True)
class WorkflowState:
    """One growth workflow's state towards its console, for the management UX's
    read-only status line: normal, reduced or stopped, with the anchor the console last
    agreed to. A workflow with no state row yet reads normal, with no anchor."""

    workflow: str
    state: str
    anchor_events: int | None
    anchor_last_event_id: str | None
    stopped_reason: str | None


def workflow_states(conn: sqlite3.Connection) -> tuple[WorkflowState, ...]:
    """Every growth workflow in the policy, in name order. Empty for a store with none."""
    present = {
        str(r["name"])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('growth_policies', 'growth_workflow_state')"
        )
    }
    if present != {"growth_policies", "growth_workflow_state"}:
        return ()
    rows = conn.execute(
        "SELECT p.workflow, s.state, s.anchor_events, s.anchor_last_event_id, s.stopped_reason "
        "FROM growth_policies p LEFT JOIN growth_workflow_state s ON s.workflow = p.workflow "
        "ORDER BY p.workflow"
    ).fetchall()
    return tuple(
        WorkflowState(
            workflow=str(r["workflow"]),
            state=str(r["state"] or "normal"),
            anchor_events=None if r["anchor_events"] is None else int(r["anchor_events"]),
            anchor_last_event_id=r["anchor_last_event_id"],
            stopped_reason=r["stopped_reason"],
        )
        for r in rows
    )
