"""A workflow's growth record, its graph and its budget counter, in the store.

The record (`growth_events`) is the source of truth: append-only, one event per row,
in chain order. The graph (`growth_nodes`, `growth_edges`) and the spend
(`growth_spend`) are kept beside it, written in the same transaction as the event that
changed them, so a decision can read them without replaying.

Two views of one fact must agree. `append` replays the record as it stands, feeds the
new event to the same checker a replay uses, and writes it only if it replays without
fault; the graph and spend it writes are the replay's own. `verify` replays the whole
record from scratch and requires the result `ok`, the stored graph's digest to equal the
replay's, and the stored spend to equal the spend the replay recomputes. A mismatch is a
corrupt record or a corrupt table, and onedoor refuses to start on it, as it does on a
changed migration.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from onedoor.growth import checker
from onedoor.store.clock import now_utc, to_iso


class GrowthRecordError(RuntimeError):
    """An event that would not replay, or a stored record that does not."""


@dataclass(frozen=True)
class Inputs:
    """What a workflow's record replays against: the derived replay inputs."""

    root_privilege: list[str]
    catalogue: dict[str, list[str]]
    budgets: dict[str, str]

    @classmethod
    def from_replay_inputs(cls, replay_inputs: dict[str, Any]) -> Inputs:
        return cls(
            list(replay_inputs["root_privilege"]),
            {k: list(v) for k, v in replay_inputs["catalogue"].items()},
            dict(replay_inputs["budgets"]),
        )


def events(conn: sqlite3.Connection, workflow: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT event_json FROM growth_events WHERE workflow=? ORDER BY position", (workflow,)
    )
    return [json.loads(row["event_json"]) for row in rows]


def replay(events_: list[dict[str, Any]], inputs: Inputs) -> checker.Replay | dict[str, Any]:
    """The replay state after `events_`, or the fault result that stopped it."""
    state = checker.Replay(inputs.root_privilege, inputs.catalogue, inputs.budgets)
    for event in events_:
        fault = state.feed(event)
        if fault is not None:
            return fault
    return state


def _replayed(conn: sqlite3.Connection, workflow: str, inputs: Inputs) -> checker.Replay:
    state = replay(events(conn, workflow), inputs)
    if not isinstance(state, checker.Replay):
        raise GrowthRecordError(
            f"workflow {workflow!r}: the stored record does not replay: {state}"
        )
    return state


def tip(conn: sqlite3.Connection, workflow: str) -> tuple[int, str]:
    """(events so far, the `record.chain` the next event carries)."""
    row = conn.execute(
        "SELECT position, event_digest FROM growth_events WHERE workflow=? "
        "ORDER BY position DESC LIMIT 1",
        (workflow,),
    ).fetchone()
    return (0, checker.GENESIS) if row is None else (row["position"] + 1, row["event_digest"])


def graph_digest(conn: sqlite3.Connection, workflow: str, root_privilege: list[str]) -> str:
    """The digest of the graph as the tables hold it."""
    return checker.digest(stored_graph(conn, workflow, root_privilege))


def stored_graph(
    conn: sqlite3.Connection, workflow: str, root_privilege: list[str]
) -> dict[str, Any]:
    nodes = [
        {
            "id": row["node_id"],
            "type": row["node_type"],
            "privilege": json.loads(row["privilege_json"]),
            "birth_event": row["birth_event"],
            "birth_rule": row["birth_rule"],
            "birth_ceiling": json.loads(row["birth_ceiling_json"]),
            "parent": row["parent"],
            "status": row["status"],
        }
        for row in conn.execute(
            "SELECT * FROM growth_nodes WHERE workflow=? ORDER BY node_id", (workflow,)
        )
    ]
    edges = [
        {
            "id": row["edge_id"],
            "from": row["from_node"],
            "to": row["to_node"],
            "kind": row["kind"],
            "birth_event": row["birth_event"],
        }
        for row in conn.execute(
            "SELECT * FROM growth_edges WHERE workflow=? ORDER BY edge_id", (workflow,)
        )
    ]
    return {"root_privilege": sorted(set(root_privilege)), "nodes": nodes, "edges": edges}


def stored_spend(conn: sqlite3.Connection, workflow: str) -> dict[str, int]:
    rows = conn.execute("SELECT rule_id, spent FROM growth_spend WHERE workflow=?", (workflow,))
    return {row["rule_id"]: row["spent"] for row in rows if row["spent"]}


def _write_state(conn: sqlite3.Connection, workflow: str, state: checker.Replay) -> None:
    conn.execute("DELETE FROM growth_nodes WHERE workflow=?", (workflow,))
    conn.execute("DELETE FROM growth_edges WHERE workflow=?", (workflow,))
    conn.execute("DELETE FROM growth_spend WHERE workflow=?", (workflow,))
    graph = state.graph_dict()
    conn.executemany(
        "INSERT INTO growth_nodes (workflow, node_id, node_type, privilege_json, birth_event, "
        "birth_rule, birth_ceiling_json, parent, status) VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (
                workflow,
                n["id"],
                n["type"],
                json.dumps(n["privilege"]),
                n["birth_event"],
                n["birth_rule"],
                json.dumps(n["birth_ceiling"]),
                n["parent"],
                n["status"],
            )
            for n in graph["nodes"]
        ],
    )
    conn.executemany(
        "INSERT INTO growth_edges (workflow, edge_id, from_node, to_node, kind, birth_event) "
        "VALUES (?,?,?,?,?,?)",
        [
            (workflow, e["id"], e["from"], e["to"], e["kind"], e["birth_event"])
            for e in graph["edges"]
        ],
    )
    conn.executemany(
        "INSERT INTO growth_spend (workflow, rule_id, spent) VALUES (?,?,?)",
        [(workflow, rule, n) for rule, n in sorted(state.spent.items())],
    )


def append(
    conn: sqlite3.Connection, workflow: str, event: dict[str, Any], inputs: Inputs
) -> checker.Replay:
    """Write one event at the end of the record, with its graph and spend, if it replays
    without fault after the record as it stands; otherwise write nothing and raise.

    All or nothing: the event, the graph and the spend are written under one savepoint,
    which nests inside a caller's own transaction and is its own transaction otherwise
    (the store's connections run in autocommit)."""
    state = _replayed(conn, workflow, inputs)
    fault = state.feed(event)
    if fault is not None:
        raise GrowthRecordError(f"workflow {workflow!r}: the event would not replay: {fault}")
    position, _ = tip(conn, workflow)
    conn.execute("SAVEPOINT growth_append")
    try:
        conn.execute(
            "INSERT INTO growth_events (workflow, position, event_id, kind, rule_id, verdict, "
            "event_json, event_digest, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                workflow,
                position,
                event["event_id"],
                event["kind"],
                event["rule"]["id"],
                event["approval"]["verdict"],
                checker.canonical(event),
                checker.event_digest(event),
                to_iso(now_utc()),
            ),
        )
        _write_state(conn, workflow, state)
    except BaseException:
        conn.execute("ROLLBACK TO growth_append")
        conn.execute("RELEASE growth_append")
        raise
    conn.execute("RELEASE growth_append")
    return state


def verify(conn: sqlite3.Connection, workflow: str, inputs: Inputs) -> checker.Replay:
    """Replay the whole record and require the stored graph and spend to match it."""
    state = _replayed(conn, workflow, inputs)
    if graph_digest(conn, workflow, inputs.root_privilege) != state.graph.digest():
        raise GrowthRecordError(
            f"workflow {workflow!r}: the stored graph differs from the record's replay"
        )
    if stored_spend(conn, workflow) != {k: v for k, v in state.spent.items() if v}:
        raise GrowthRecordError(
            f"workflow {workflow!r}: the stored budget spend differs from the record's replay"
        )
    return state


def has_events(conn: sqlite3.Connection, workflow: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM growth_events WHERE workflow=? LIMIT 1", (workflow,)
    ).fetchone()
    return row is not None
