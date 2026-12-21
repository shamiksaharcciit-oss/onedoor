"""The growth gate's decisions: what a growth request becomes, and what a grown node may do.

`decide` turns a request from a workflow's requester into one growth event and writes it:

1. The body is checked. The caller names the kind, the rule id, the instrument with its
   value and window, and the kind's own payload fields; it may add extra payload fields
   that obey the format's rule for unlisted fields, and `"escalate": "confirm"`. It never
   supplies what the checks judge: event id, requester, record, approval, writers, the
   rule's own fields, the receipt-allocated ids, `answers` or `refusal_reason`
   (`owned_field`).
2. Refusals before any check, with nothing written to the record: an unknown rule or
   instrument, `R-install` asked for, the workflow stopped, or in reduced mode or under
   the kill switch for anything but `quarantine` and `reverse`.
3. onedoor fills in everything the checks judge -- `condition.writable_by` from the
   instrument table, the rule's version, production and composition check, the tier,
   the predicate, the requester's principal name, the event id and the receipt-allocated
   ids -- and runs FORMAT.md's checks in its order against the graph as it stands. A
   failure is a `deny` with that check's code, at every tier. A pass is a `permit` at
   `auto` and `auto_capped`, and a `propose` at `observe`, `shadow` and `confirm` (a
   confirm-tier propose goes to a person through the console). Every event decided
   without a person names `policy:onedoor:<policy version>` as its ratifier.

`node_gate` is what `/v1/decide` asks when the bearer is a grown node's key: the key's
binding, the node's status in onedoor's own graph (never the caller's word) and its
privilege. A quarantined node may take tier-0 reads within its privilege; a live node
anything within it; a reversed node nothing.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any

from onedoor.growth import checker, record
from onedoor.growth.admin import event_id_for
from onedoor.growth.policy import WorkflowGrowth
from onedoor.store.clock import now_utc, to_iso

KINDS = tuple(checker.KIND_FIELDS)
_CALLER_FIELDS: dict[str, tuple[str, ...]] = {
    "spawn": ("node_type", "parent", "privilege"),
    "route": ("from", "to"),
    "observe": ("from", "to"),
    "quarantine": ("node_id", "prior_status"),
    "promote": ("node_id", "prior_status", "ledger_ref"),
    "reverse": ("node_id", "prior_status"),
}
_OWNED_PAYLOAD: dict[str, tuple[str, ...]] = {
    "spawn": ("node_id", "edge_id"),
    "route": ("edge_id",),
    "observe": ("edge_id",),
    "quarantine": (),
    "promote": (),
    "reverse": (),
}
_OWNED_EVERYWHERE = ("answers", "refusal_reason")
_OWNED_TOP = ("event_id", "requester", "record", "approval")
_TOP = ("kind", "rule", "condition", "payload", "escalate")
_CONDITION_FROM_CALLER = ("instrument", "value", "window")
RATIFIER_PREFIX = "policy:onedoor:"
NODE_PRINCIPAL_PREFIX = "growth-node:"


class GrowthRefused(Exception):
    """A growth request refused before anything is written: the HTTP status and reason."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class Decided:
    event: dict[str, Any]
    position: int


def _text(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def check_body(body: Any) -> str:
    """Validate a decide body's shape; returns the kind. Raises `GrowthRefused` (400)."""
    if not isinstance(body, dict):
        raise GrowthRefused(400, "bad_request")
    for name in body:
        if name in _OWNED_TOP:
            raise GrowthRefused(400, "owned_field")
        if name not in _TOP:
            raise GrowthRefused(400, "bad_request")
    kind = body.get("kind")
    if kind not in KINDS:
        raise GrowthRefused(400, "bad_request")
    rule = body.get("rule")
    if not isinstance(rule, dict) or not _text(rule.get("id")):
        raise GrowthRefused(400, "bad_request")
    if set(rule) - {"id"}:
        raise GrowthRefused(400, "owned_field")
    condition = body.get("condition")
    if not isinstance(condition, dict):
        raise GrowthRefused(400, "bad_request")
    if "writable_by" in condition:
        raise GrowthRefused(400, "owned_field")
    if set(condition) != set(_CONDITION_FROM_CALLER) or not all(
        _text(condition[k]) for k in _CONDITION_FROM_CALLER
    ):
        raise GrowthRefused(400, "bad_request")
    payload = body.get("payload")
    if not isinstance(payload, dict):
        raise GrowthRefused(400, "bad_request")
    for name in payload:
        if name in _OWNED_PAYLOAD[kind] or name in _OWNED_EVERYWHERE:
            raise GrowthRefused(400, "owned_field")
    for name in _CALLER_FIELDS[kind]:
        value = payload.get(name)
        if name == "privilege":
            if not isinstance(value, list) or not all(_text(m) for m in value):
                raise GrowthRefused(400, "bad_request")
        elif not _text(value):
            raise GrowthRefused(400, "bad_request")
    for name, value in payload.items():
        if name not in _CALLER_FIELDS[kind] and not checker.strings_only(value):
            raise GrowthRefused(400, "bad_extra_field")
    if "escalate" in body and body["escalate"] != "confirm":
        raise GrowthRefused(400, "bad_escalate")
    return str(kind)


def workflow_state(conn: sqlite3.Connection, workflow: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM growth_workflow_state WHERE workflow=?", (workflow,)
    ).fetchone()
    return row


def decide(
    conn: sqlite3.Connection,
    config: WorkflowGrowth,
    *,
    requester: str,
    body: dict[str, Any],
    policy_version: str,
    kill_switch: bool,
) -> Decided:
    """Decide one growth request and write its event. Raises `GrowthRefused` when the
    request is refused before any check; nothing is written then."""
    kind = check_body(body)
    rule_id = body["rule"]["id"]
    if rule_id == "R-install":
        raise GrowthRefused(409, "growth_install_not_requestable")
    rule = config.rules.get(rule_id)
    if rule is None:
        raise GrowthRefused(409, "growth_unknown_rule")
    writers = config.writers_for(body["condition"]["instrument"])
    if writers is None:
        raise GrowthRefused(409, "growth_unknown_instrument")
    shrinking = kind in checker.SHRINKING
    state_row = workflow_state(conn, config.workflow)
    state = state_row["state"] if state_row is not None else "normal"
    if state == "stopped":
        raise GrowthRefused(409, "growth_stopped")
    if state == "reduced" and not shrinking:
        raise GrowthRefused(409, "growth_reduced_mode")
    if kill_switch and not shrinking:
        raise GrowthRefused(409, "growth_killswitch")

    inputs = record.Inputs.from_replay_inputs(config.replay_inputs)
    replayed = record.replay(record.events(conn, config.workflow), inputs)
    if not isinstance(replayed, checker.Replay):
        raise record.GrowthRecordError(f"workflow {config.workflow!r}: the record does not replay")
    position, chain = record.tip(conn, config.workflow)
    event_id = event_id_for(config.workflow, position)
    tier = "confirm" if body.get("escalate") == "confirm" else rule.tier
    if tier == "confirm":
        # A confirm-tier request goes to a person through the console, which registers it
        # only when the propose carries the request (growth API 0.1.3, POST /events step 4),
        # and the person decides from its grounds and evidence. So a confirm-tier propose
        # must carry `request`, `request_grounds` and a non-empty `evidence` object, or it
        # is refused 400 bad_request with nothing written (interface 0.2 §2). The evidence
        # keys the API lists per kind are not checked in 0.15.
        request_payload = body["payload"]
        evidence = request_payload.get("evidence")
        if not (
            _text(request_payload.get("request"))
            and _text(request_payload.get("request_grounds"))
            and isinstance(evidence, dict)
            and len(evidence) > 0
        ):
            raise GrowthRefused(400, "bad_request")
    payload = dict(body["payload"])
    if kind == "spawn":
        payload["node_id"] = checker.node_id_for(event_id)
        payload["edge_id"] = checker.edge_id_for(event_id)
    elif kind in ("route", "observe"):
        payload["edge_id"] = checker.edge_id_for(event_id)
    event: dict[str, Any] = {
        "event_id": event_id,
        "kind": kind,
        "requester": requester,
        "payload": payload,
        "rule": {
            "id": rule_id,
            "version": rule.version,
            "production": rule.production,
            "composition_check": rule.composition_check,
        },
        "condition": {**body["condition"], "writable_by": list(writers)},
        "approval": {
            "tier": tier,
            "predicate": {"id": f"growth/{rule_id}", "version": policy_version},
            "ratifier": RATIFIER_PREFIX + policy_version,
            "verdict": "propose",
        },
        "record": {"pre_digest": replayed.graph.digest(), "post_digest": "", "chain": chain},
    }
    code = checker.first_refusal(
        event, replayed.graph, replayed.catalogue, replayed.budgets, replayed.spent
    )
    if code is not None:
        event["approval"]["verdict"] = "deny"
        payload["refusal_reason"] = code
    elif tier in ("auto", "auto_capped"):
        event["approval"]["verdict"] = "permit"
    event["record"]["post_digest"] = replayed.digest_after(event)
    record.append(conn, config.workflow, event, inputs)
    return Decided(event, position)


# --- reading a decision back ----------------------------------------------------------------


def held_by_console(conn: sqlite3.Connection, workflow: str, position: int) -> bool:
    """Whether the console's checked copy holds the event at `position`."""
    row = workflow_state(conn, workflow)
    return row is not None and (row["anchor_events"] or 0) > position


def find(
    conn: sqlite3.Connection, workflow: str, event_id: str
) -> tuple[dict[str, Any], int] | None:
    row = conn.execute(
        "SELECT event_json, position FROM growth_events WHERE workflow=? AND event_id=?",
        (workflow, event_id),
    ).fetchone()
    if row is None:
        return None
    return json.loads(row["event_json"]), int(row["position"])


def _key_sha(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


NODE_REVERSED = "node_reversed"
"""Interface 0.5 §5: the `node_key_refused` reason for a spawn whose node was reversed
before its first `permitted` response. No key is issued, then or later."""


def issue_node_key(conn: sqlite3.Connection, workflow: str, node_id: str) -> str | None:
    """The node's key, created now, once: its sha256 and binding are written in this
    transaction, and the key is returned to be sent once. None if already issued, or
    `NODE_REVERSED` (interface 0.5) if the node is reversed and no key was ever issued:
    then nothing is written. A reversed node can't come back, so the refusal is final."""
    exists = conn.execute(
        "SELECT 1 FROM growth_node_keys WHERE workflow=? AND node_id=?", (workflow, node_id)
    ).fetchone()
    if exists is not None:
        return None
    status = conn.execute(
        "SELECT status FROM growth_nodes WHERE workflow=? AND node_id=?", (workflow, node_id)
    ).fetchone()
    if status is not None and status["status"] == "reversed":
        return NODE_REVERSED
    raw_key = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO growth_node_keys (workflow, node_id, key_sha256, issued_at) VALUES (?,?,?,?)",
        (workflow, node_id, _key_sha(raw_key), to_iso(now_utc())),
    )
    return raw_key


def answer(
    conn: sqlite3.Connection, workflow: str, event: dict[str, Any], position: int
) -> dict[str, Any]:
    """The 200 body for a decided event, as the interface's states define it. A spawn's
    first `permitted` answer carries its node key, once; later ones say it was issued.

    A confirm-tier request answers for the person's answer once one is written (with both
    events for a promote and its route), `closed` with the console's state for a no, a
    withdrawal or a request closed unwritten, `waiting_for_console` while the console's
    last answer was one the contract does not list, and `waiting` otherwise."""
    from onedoor.growth import answers as growth_answers

    if growth_answers.is_confirm_request(event):
        written = growth_answers.answers_to(conn, workflow, event["event_id"])
        if written:
            first, first_position = written[0]
            answered = answer(conn, workflow, first, first_position)
            answered["request_id"] = event["event_id"]
            if len(written) > 1:
                answered["events"] = [e for e, _p in written]
            return answered
        noted = growth_answers.console_state(conn, workflow, event["event_id"])
        if noted is not None and noted["final"]:
            return {
                "state": "closed",
                "request_id": event["event_id"],
                "console_state": noted["console_state"],
            }
        if noted is not None and noted["console_state"] == "unrecognised":
            return {"state": "waiting_for_console", "request_id": event["event_id"]}
        return {"state": "waiting", "request_id": event["event_id"]}
    verdict = event["approval"]["verdict"]
    event_id = event["event_id"]
    if verdict == "deny":
        return {"state": "denied", "event_id": event_id, "code": event["payload"]["refusal_reason"]}
    if verdict == "propose":
        if event["approval"]["tier"] == "confirm":
            return {"state": "waiting", "request_id": event_id}
        return {"state": "proposed", "event_id": event_id}
    if not held_by_console(conn, workflow, position):
        return {"state": "waiting_for_console", "event_id": event_id}
    reply: dict[str, Any] = {"state": "permitted", "event_id": event_id, "event": event}
    if event["kind"] == "spawn":
        node_id = event["payload"]["node_id"]
        reply["node_id"] = node_id
        reply["edge_id"] = event["payload"]["edge_id"]
        key = issue_node_key(conn, workflow, node_id)
        if key is None:
            reply["node_key_issued"] = True
        elif key == NODE_REVERSED:
            # Interface 0.5 §5: still `permitted` (it was), but no key for a reversed node.
            reply["node_key_refused"] = NODE_REVERSED
        else:
            reply["node_key"] = key
    return reply


# --- a grown node acting through /v1/decide --------------------------------------------------


@dataclass(frozen=True)
class NodeBinding:
    workflow: str
    node_id: str

    @property
    def principal(self) -> str:
        return f"{NODE_PRINCIPAL_PREFIX}{self.workflow}:{self.node_id}"


def binding_for(conn: sqlite3.Connection, raw_key: str) -> NodeBinding | None:
    """The node a presented key is bound to, or None when it is not a node key."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_node_keys'"
    ).fetchone()
    if exists is None:
        return None
    row = conn.execute(
        "SELECT workflow, node_id FROM growth_node_keys WHERE key_sha256=?", (_key_sha(raw_key),)
    ).fetchone()
    return None if row is None else NodeBinding(row["workflow"], row["node_id"])


def node_gate(
    conn: sqlite3.Connection,
    binding: NodeBinding,
    config: WorkflowGrowth,
    *,
    claimed_node: str | None,
    action_type: str,
    action_tier: int,
    kill_switch: bool,
) -> str | None:
    """The refusal code for a grown node's decide, or None to let it through to the
    ordinary decision. Status and privilege are read from onedoor's own graph."""
    if claimed_node is not None and claimed_node != binding.node_id:
        return "growth_node_binding_mismatch"
    state_row = workflow_state(conn, binding.workflow)
    if kill_switch and state_row is not None and state_row["state"] == "stopped":
        return "growth_node_blocked"
    node = conn.execute(
        "SELECT status, privilege_json FROM growth_nodes WHERE workflow=? AND node_id=?",
        (binding.workflow, binding.node_id),
    ).fetchone()
    if node is None or node["status"] == "reversed":
        return "growth_node_reversed"
    if node["status"] == "quarantine" and action_tier != 0:
        return "growth_node_quarantined"
    capability = config.capabilities.get(action_type)
    if capability is None or capability not in json.loads(node["privilege_json"]):
        return "growth_privilege_exceeded"
    return None


def graph_view(conn: sqlite3.Connection, workflow: str) -> dict[str, Any]:
    """The live graph as the growth client builds its topology from it (interface 0.4 §7): each
    node's id, type, status, privilege, its installed name (from its spawn's
    `payload.installed`), the class it specialises (`payload.specialises`) and its
    `strategy`, each only where its spawn carried one; the open confirm-tier requests with
    what each is for (`payload.request`); the workflow's state; and whether the kill switch
    is engaged, beside the state and not folded into it: the switch passes removals, a stop
    does not.

    Interface 0.5 §7: a grown node whose key is not yet issued also carries `key_read`, the
    id whose `GET .../requests/{id}` issues it: its permit's `payload.answers` for a
    confirm-tier spawn, the permit's own `event_id` for an automatic one. Absent once the
    key is issued, and never on an installed node. This view is served only by the graph
    route, to the workflow's own authenticated requester key: `key_read` is in no wider
    view, export or log."""
    from onedoor.growth import answers as growth_answers
    from onedoor.guardrail import killswitch

    births: dict[str, dict[str, Any]] = {}
    for row in conn.execute(
        "SELECT event_json FROM growth_events WHERE workflow=? AND kind='spawn' AND verdict='permit'",
        (workflow,),
    ):
        event = json.loads(row["event_json"])
        births[event["payload"]["node_id"]] = event
    issued = {
        r["node_id"]
        for r in conn.execute("SELECT node_id FROM growth_node_keys WHERE workflow=?", (workflow,))
    }
    nodes = []
    for row in conn.execute(
        "SELECT node_id, node_type, status, privilege_json FROM growth_nodes WHERE workflow=? "
        "ORDER BY node_id",
        (workflow,),
    ):
        born = births.get(row["node_id"])
        birth = born["payload"] if born is not None else {}
        node: dict[str, Any] = {
            "node_id": row["node_id"],
            "node_type": row["node_type"],
            "status": row["status"],
            "privilege": json.loads(row["privilege_json"]),
        }
        if "installed" in birth:
            node["installed"] = birth["installed"]
        if "specialises" in birth:
            node["specialises"] = birth["specialises"]
        if "strategy" in birth:
            node["strategy"] = birth["strategy"]
        if born is not None and "installed" not in birth and row["node_id"] not in issued:
            node["key_read"] = birth.get("answers", born["event_id"])
        nodes.append(node)
    open_requests = [
        {
            "request_id": event["event_id"],
            "kind": event["kind"],
            "node_id": event["payload"].get("node_id"),
            "request": event["payload"].get("request"),
            "request_grounds": event["payload"].get("request_grounds"),
        }
        for event, _position in growth_answers.open_requests(conn, workflow)
    ]
    state_row = workflow_state(conn, workflow)
    return {
        "nodes": nodes,
        "open_requests": open_requests,
        "state": "normal" if state_row is None else state_row["state"],
        "kill_switch": killswitch.is_engaged(conn),
    }
