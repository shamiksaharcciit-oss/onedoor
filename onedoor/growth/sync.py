"""Keeping the console's copy of a workflow's record in step with onedoor's, and the
workflow's state towards the console.

`sync` reads the console's anchor and requires it to be a prefix of onedoor's own record
(same count, same last event id, same chain digest), then uploads the rest in parts, each
part carrying the anchor as it stands after its own last event, and requires the console's
answer to equal that anchor. The workflow's state follows the answers:

- `normal`: the console answered and agreed.
- `reduced`: the console is unreachable (a 5xx, a 429, a timeout, no connection). Only
  `quarantine` and `reverse` are decided meanwhile; the mode ends once the anchor can be
  read and matched, and what was written meanwhile is uploaded then. With no record at all
  and no reachable console a workflow stays here, so it starts nothing: a lost record cannot
  be told from a new one.
- `stopped`: the console refused onedoor's record, or a fault (see `console`). Nothing is
  written for the workflow, quarantine and reverse included, until an admin clears it.

Network calls are made outside the caller's lock; the store is read and written only inside
it (`with_store`), so one slow console never holds every other request.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from onedoor.growth import checker, record
from onedoor.growth.console import Answer, ConsoleClient, parts
from onedoor.store.clock import now_utc, to_iso

WithStore = Callable[[Callable[[sqlite3.Connection], Any]], Any]


def set_state(
    conn: sqlite3.Connection,
    workflow: str,
    state: str,
    *,
    reason: str | None = None,
    anchor: dict[str, Any] | None = None,
) -> None:
    """Record the workflow's state. A stopped workflow stays stopped until an admin
    clears it: nothing here moves it out of `stopped`."""
    row = conn.execute(
        "SELECT state FROM growth_workflow_state WHERE workflow=?", (workflow,)
    ).fetchone()
    if row is not None and row["state"] == "stopped" and state != "stopped":
        return
    conn.execute(
        "INSERT INTO growth_workflow_state (workflow, state, stopped_reason, updated_at) "
        "VALUES (?,?,?,?) ON CONFLICT(workflow) DO UPDATE SET state=excluded.state, "
        "stopped_reason=COALESCE(excluded.stopped_reason, growth_workflow_state.stopped_reason),"
        " updated_at=excluded.updated_at",
        (workflow, state, reason if state == "stopped" else None, to_iso(now_utc())),
    )
    if anchor is not None:
        conn.execute(
            "UPDATE growth_workflow_state SET anchor_events=?, anchor_last_event_id=?, "
            "anchor_chain=? WHERE workflow=?",
            (anchor["events"], anchor["last_event_id"], anchor["chain"], workflow),
        )


def _after(answer: Answer, with_store: WithStore, workflow: str) -> bool:
    """Apply an `outage` or `stopped` answer to the state; True if the sync must end."""
    if answer.kind == "outage":
        with_store(lambda c: set_state(c, workflow, "reduced"))
        return True
    if answer.kind == "stopped":
        with_store(lambda c: set_state(c, workflow, "stopped", reason=answer.reason))
        return True
    return False


def sync(workflow: str, client: ConsoleClient, with_store: WithStore) -> str:
    """One round: read the anchor, check it, upload what the console lacks. Returns the
    workflow's state afterwards."""
    current = _read_state(with_store, workflow)
    if current == "stopped":
        return "stopped"
    read = client.anchor()
    if _after(read, with_store, workflow):
        return _read_state(with_store, workflow)
    anchor = read.body["anchor"]
    local = with_store(lambda c: record.events(c, workflow))
    held = 0 if anchor is None else anchor["events"]
    if anchor is not None and not _is_prefix(anchor, local):
        with_store(
            lambda c: set_state(
                c, workflow, "stopped", reason="the console's copy is not a prefix of this record"
            )
        )
        return "stopped"
    if anchor is not None:
        with_store(lambda c: set_state(c, workflow, "normal", anchor=anchor))
    for expected, part in parts(anchor, local[held:], checker.event_digest):
        sent = client.send(expected, part)
        if _after(sent, with_store, workflow):
            return _read_state(with_store, workflow)
        if sent.body["anchor"] != expected:
            with_store(
                lambda c: set_state(
                    c, workflow, "stopped", reason="the console's anchor differs from this record"
                )
            )
            return "stopped"
        _record_anchor(with_store, workflow, expected)
    if anchor is None and not local:
        with_store(lambda c: set_state(c, workflow, "normal"))
    return _read_state(with_store, workflow)


def _read_state(with_store: WithStore, workflow: str) -> str:
    return str(with_store(lambda c: _state(c, workflow)))


def _record_anchor(with_store: WithStore, workflow: str, anchor: dict[str, Any]) -> None:
    def write(conn: sqlite3.Connection) -> None:
        set_state(conn, workflow, "normal", anchor=anchor)

    with_store(write)


def _state(conn: sqlite3.Connection, workflow: str) -> str:
    row = conn.execute(
        "SELECT state FROM growth_workflow_state WHERE workflow=?", (workflow,)
    ).fetchone()
    return "normal" if row is None else str(row["state"])


def _is_prefix(anchor: dict[str, Any], local: list[dict[str, Any]]) -> bool:
    n = anchor["events"]
    if n < 1 or n > len(local):
        return False
    last = local[n - 1]
    return bool(
        last["event_id"] == anchor["last_event_id"]
        and checker.event_digest(last) == anchor["chain"]
    )
