"""Confirm-tier requests: reading the console's answers and writing them into the record.

A confirm-tier request is written as a `propose` carrying `payload.request`; the console
registers it as waiting once its copy holds that propose, and a signed-in person answers it
there. onedoor asks the console for each open request's state (only once the propose is
within the console's anchor: before that the console cannot know it), and writes:

- on `yes`: the answer, after re-running FORMAT.md's checks against the graph as it stands
  now: a `permit`, or a `deny` with the failing check's code (for example
  `prior_status_mismatch` when the node moved since the propose; interface 0.2 §8). The
  answer carries `payload.answers` set to the propose's event id and, as `approval.ratifier`,
  the console's whole `principal:console:<console id>:<pseudonym>` string exactly as it
  returned it (errata E4). Answers are written in the console's `order`. A permitted
  `promote` is followed in the same transaction by the `route` from `root` that puts the
  node live, with the same rule, condition and approval, also answering the request
  (interface 0.2 §6; the console takes both, errata E1). If the route's checks fail, its
  `deny` is written and the node stays promoted but unrouted.
- on `no`, `withdrawn` or `not_written`: nothing in the record. The propose already says
  "asked, nothing more"; onedoor notes the console's state so a read can say `closed`.
- on `unknown`: a fault. Growth API 0.1.3 (lines 118-119 and 133, and item A of its changes
  from 0.1, lines 172-173) says "`unknown` for a request whose propose is within the anchor
  is a fault, and `govern()` stops". That API was written when govern() was the console's
  client; under interface 0.2 onedoor stands in that place, so "govern() stops" means
  onedoor stops the workflow, and govern() learns it from 409 `growth_stopped` (interface
  0.2 §8).
- on any state the contract does not list: nothing written, the workflow untouched; the
  console's raw state is logged and the request is read again next round. It reads
  `waiting_for_console` meanwhile.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from onedoor.growth import checker, record
from onedoor.growth.admin import event_id_for
from onedoor.growth.console import ConsoleClient
from onedoor.growth.policy import WorkflowGrowth
from onedoor.growth.sync import WithStore, set_state
from onedoor.guardrail import killswitch
from onedoor.store.clock import now_utc, to_iso

log = logging.getLogger("onedoor.growth.answers")

FINAL_STATES = ("no", "withdrawn", "not_written")
LISTED_STATES = ("waiting", "yes", "no", "withdrawn", "not_written", "written", "unknown")
REQUEST_FIELDS = ("request", "request_grounds", "evidence")


def is_confirm_request(event: dict[str, Any]) -> bool:
    return (
        event["approval"]["verdict"] == "propose"
        and event["approval"]["tier"] == "confirm"
        and "request" in event["payload"]
    )


def answers_to(
    conn: sqlite3.Connection, workflow: str, request_id: str
) -> list[tuple[dict[str, Any], int]]:
    """The events that answer `request_id`, in record order."""
    rows = conn.execute(
        "SELECT event_json, position FROM growth_events WHERE workflow=? ORDER BY position",
        (workflow,),
    )
    found = []
    for row in rows:
        event = json.loads(row["event_json"])
        if event["payload"].get("answers") == request_id:
            found.append((event, int(row["position"])))
    return found


def console_state(conn: sqlite3.Connection, workflow: str, request_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT console_state, final FROM growth_request_states WHERE workflow=? AND request_id=?",
        (workflow, request_id),
    ).fetchone()
    return row


def note_state(
    conn: sqlite3.Connection, workflow: str, request_id: str, state: str, *, final: bool
) -> None:
    conn.execute(
        "INSERT INTO growth_request_states (workflow, request_id, console_state, final, updated_at) "
        "VALUES (?,?,?,?,?) ON CONFLICT(workflow, request_id) DO UPDATE SET "
        "console_state=excluded.console_state, final=excluded.final, updated_at=excluded.updated_at",
        (workflow, request_id, state, 1 if final else 0, to_iso(now_utc())),
    )


def open_requests(conn: sqlite3.Connection, workflow: str) -> list[tuple[dict[str, Any], int]]:
    """Confirm-tier requests with no answer in the record and no final state from the console."""
    rows = conn.execute(
        "SELECT event_json, position FROM growth_events WHERE workflow=? AND verdict='propose' "
        "ORDER BY position",
        (workflow,),
    )
    out = []
    for row in rows:
        event = json.loads(row["event_json"])
        if not is_confirm_request(event):
            continue
        noted = console_state(conn, workflow, event["event_id"])
        if noted is not None and noted["final"]:
            continue
        if answers_to(conn, workflow, event["event_id"]):
            continue
        out.append((event, int(row["position"])))
    return out


def _answer_event(
    state: checker.Replay,
    propose: dict[str, Any],
    *,
    kind: str,
    event_id: str,
    chain: str,
    ratifier: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event_id": event_id,
        "kind": kind,
        "requester": propose["requester"],
        "payload": payload,
        "rule": dict(propose["rule"]),
        "condition": dict(propose["condition"]),
        "approval": {**propose["approval"], "ratifier": ratifier, "verdict": "propose"},
        "record": {"pre_digest": state.graph.digest(), "post_digest": "", "chain": chain},
    }
    code = checker.first_refusal(event, state.graph, state.catalogue, state.budgets, state.spent)
    if code is None:
        event["approval"]["verdict"] = "permit"
    else:
        event["approval"]["verdict"] = "deny"
        event["payload"]["refusal_reason"] = code
    event["record"]["post_digest"] = state.digest_after(event)
    return event


def write_answer(
    conn: sqlite3.Connection, config: WorkflowGrowth, propose: dict[str, Any], ratifier: str
) -> list[str]:
    """Write a person's yes to `propose`: the permit or deny, and for a permitted promote the
    route that follows it, in one transaction. Returns the event ids written."""
    workflow = config.workflow
    inputs = record.Inputs.from_replay_inputs(config.replay_inputs)
    written: list[str] = []
    conn.execute("SAVEPOINT growth_answer")
    try:
        state = record.replay(record.events(conn, workflow), inputs)
        if not isinstance(state, checker.Replay):
            raise record.GrowthRecordError(f"workflow {workflow!r}: the record does not replay")
        position, chain = record.tip(conn, workflow)
        event_id = event_id_for(workflow, position)
        payload = dict(propose["payload"])  # the receipt-allocated ids are the answer's own:
        if propose["kind"] == "spawn":
            payload["node_id"] = checker.node_id_for(event_id)
            payload["edge_id"] = checker.edge_id_for(event_id)
        elif propose["kind"] in ("route", "observe"):
            payload["edge_id"] = checker.edge_id_for(event_id)
        payload["answers"] = propose["event_id"]
        answer = _answer_event(
            state,
            propose,
            kind=propose["kind"],
            event_id=event_id,
            chain=chain,
            ratifier=ratifier,
            payload=payload,
        )
        state = record.append(conn, workflow, answer, inputs)
        written.append(event_id)
        if propose["kind"] == "promote" and answer["approval"]["verdict"] == "permit":
            position, chain = record.tip(conn, workflow)
            route_id = event_id_for(workflow, position)
            route = _answer_event(
                state,
                propose,
                kind="route",
                event_id=route_id,
                chain=chain,
                ratifier=ratifier,
                payload={
                    "edge_id": checker.edge_id_for(route_id),
                    "from": checker.ROOT,
                    "to": propose["payload"]["node_id"],
                    "answers": propose["event_id"],
                },
            )
            record.append(conn, workflow, route, inputs)
            written.append(route_id)
    except BaseException:
        conn.execute("ROLLBACK TO growth_answer")
        conn.execute("RELEASE growth_answer")
        raise
    conn.execute("RELEASE growth_answer")
    return written


def _note(
    with_store: WithStore, workflow: str, request_id: str, state: str, *, final: bool
) -> None:
    def write(conn: sqlite3.Connection) -> None:
        note_state(conn, workflow, request_id, state, final=final)

    with_store(write)


def _stop(with_store: WithStore, workflow: str, reason: str) -> None:
    def write(conn: sqlite3.Connection) -> None:
        set_state(conn, workflow, "stopped", reason=reason)

    with_store(write)


def poll(config: WorkflowGrowth, client: ConsoleClient, with_store: WithStore) -> None:
    """One round over the workflow's open confirm requests within the console's anchor."""
    workflow = config.workflow

    def read_open(conn: sqlite3.Connection) -> tuple[list[tuple[dict[str, Any], int]], int, str]:
        row = conn.execute(
            "SELECT state, anchor_events FROM growth_workflow_state WHERE workflow=?", (workflow,)
        ).fetchone()
        held = 0 if row is None else (row["anchor_events"] or 0)
        state = "normal" if row is None else str(row["state"])
        return open_requests(conn, workflow), held, state

    requests, held, wf_state = with_store(read_open)
    if wf_state == "stopped":
        return
    yeses: list[tuple[int, dict[str, Any], str]] = []
    for propose, position in requests:
        if position >= held:
            continue  # not yet within the console's anchor: the console cannot know it
        request_id = propose["event_id"]
        answer = client.request_status(request_id)
        if answer.kind == "outage":
            with_store(lambda c: set_state(c, workflow, "reduced"))
            return
        if answer.kind == "stopped":
            _stop(with_store, workflow, answer.reason)
            return
        body = answer.body
        status = body.get("state")
        if status == "unknown":
            _stop(
                with_store,
                workflow,
                f"the console does not know request {request_id}, which its copy holds",
            )
            return
        if status not in LISTED_STATES or (
            status == "yes"
            and not (isinstance(body.get("ratifier"), str) and isinstance(body.get("order"), int))
        ):
            log.warning(
                "workflow %r request %s: the console answered a state the contract does not "
                "list (%r); nothing written, read again next round",
                workflow,
                request_id,
                str(status)[:64],
            )
            _note(with_store, workflow, request_id, "unrecognised", final=False)
            continue
        if status == "yes":
            yeses.append((body["order"], propose, body["ratifier"]))
        elif status in FINAL_STATES:
            _note(with_store, workflow, request_id, status, final=True)
        else:
            _note(with_store, workflow, request_id, status, final=False)
    for _order, propose, ratifier in sorted(yeses, key=lambda y: y[0]):

        def write(conn: sqlite3.Connection, p: dict[str, Any] = propose, r: str = ratifier) -> bool:
            # The kill switch refuses every growth step but a removal, a person's yes
            # included: while it is engaged such a yes is not written (interface 0.4 §7).
            if p["kind"] not in checker.SHRINKING and killswitch.is_engaged(conn):
                return False
            write_answer(conn, config, p, r)
            note_state(conn, workflow, p["event_id"], "yes", final=False)
            return True

        if not with_store(write) and not _close_under_the_kill_switch(
            client, with_store, workflow, propose["event_id"]
        ):
            return


def _close_under_the_kill_switch(
    client: ConsoleClient, with_store: WithStore, workflow: str, request_id: str
) -> bool:
    """Close at the console a yes the kill switch refuses: never queued for the switch's
    release, so the request reads `closed` (`not_written`) and govern() asks again later if
    its grounds still hold. False if the round must end (the console unreachable or
    refusing), as for any other console answer."""
    closed = client.close(
        request_id, "the kill switch is engaged: growth other than removal is refused"
    )
    if closed.kind == "outage":
        with_store(lambda c: set_state(c, workflow, "reduced"))
        return False
    if closed.kind == "stopped":
        _stop(with_store, workflow, closed.reason)
        return False
    state = str(closed.body.get("state"))
    _note(with_store, workflow, request_id, state, final=state in FINAL_STATES)
    return True
