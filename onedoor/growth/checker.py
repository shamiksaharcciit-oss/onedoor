"""Replay a growth record in growth-event format 0.2.0 and re-derive every decision in it.

Written from the format's text alone (FORMAT.md, version 0.2.0, as distributed with
oneloop-verify 0.2.2), by AI agents in this programme. It is a third implementation of
that format, separate from the other two, and is not described as independent.

`replay(fixture, catalogue)` is a pure function: a fixture (`root_privilege`, `events`,
optionally `budgets`) and a catalogue (node type -> capability ceiling) in, one result out,
with exactly one of three outcomes:

- `ok`: every event replayed. The result carries the graph digest and the counts.
- `refused`: a record is corrupt. The result carries the refusal code and the event id.
- `invalid`: an input or an event fails the shape check. The result carries the dotted
  path of the field at fault and the event id (`""` for a fault outside any event).

The checks on each event run in the format's order and stop at the first that fails:
shape; `event_id_reused`, then `chain_broken`; `pre_digest_mismatch`; `condition_farmable`;
`rule_budget_exhausted`, then the kind's own checks; `post_digest_mismatch`. A `permit`
runs them all and any failure is corrupt. A `deny` must fail steps 4-5 with exactly its
`payload.refusal_reason`. A `propose` skips steps 4-5.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

TIERS = frozenset({"observe", "shadow", "confirm", "auto_capped", "auto"})
VERDICTS = frozenset({"permit", "deny", "propose"})
KIND_FIELDS: dict[str, tuple[str, ...]] = {
    "spawn": ("node_id", "node_type", "parent", "privilege", "edge_id"),
    "route": ("edge_id", "from", "to"),
    "observe": ("edge_id", "from", "to"),
    "quarantine": ("node_id", "prior_status"),
    "promote": ("node_id", "prior_status", "ledger_ref"),
    "reverse": ("node_id", "prior_status"),
}
BLOCK_FIELDS: dict[str, tuple[str, ...]] = {
    "rule": ("id", "version", "production", "composition_check"),
    "condition": ("instrument", "window", "value", "writable_by"),
    "approval": ("tier", "predicate", "ratifier", "verdict"),
    "record": ("pre_digest", "post_digest", "chain"),
}
LIST_FIELDS = frozenset({"condition.writable_by", "payload.privilege"})
TOP_LEVEL = ("event_id", "kind", "requester", "payload", *BLOCK_FIELDS)
SHRINKING = frozenset({"quarantine", "reverse"})
"""Kinds a budget never caps and that never spend: a rule that ran out can still be undone."""
ROOT = "root"
GENESIS = "genesis"
_BUDGET_VALUE = re.compile(r"0|[1-9][0-9]*")


def canonical(obj: Any) -> str:
    """JSON with keys sorted, separators `,` and `:`, ASCII-only."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(obj: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(obj).encode("ascii")).hexdigest()


def event_digest(event: dict[str, Any]) -> str:
    """Taken over the event without its `record` block, so a record can name its event."""
    return digest({key: value for key, value in event.items() if key != "record"})


def node_id_for(event_id: str) -> str:
    """The id the receipt allocates to a spawned node."""
    return "n-" + digest({"event_id": event_id})[7:23]


def edge_id_for(event_id: str) -> str:
    """The id the receipt allocates to the edge a spawn, route or observe adds."""
    return "e-" + digest({"event_id": event_id, "edge": "1"})[7:23]


class _Invalid(Exception):
    def __init__(self, field_path: str) -> None:
        super().__init__(field_path)
        self.field = field_path


class _Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _text(value: Any) -> bool:
    """A string with at least one character that is not whitespace."""
    return isinstance(value, str) and value.strip() != ""


def _text_list(value: Any) -> bool:
    return isinstance(value, list) and all(_text(member) for member in value)


def _strings_only(value: Any) -> bool:
    """An unlisted field's value: a string, or a list or object whose leaves all are."""
    if isinstance(value, list):
        return all(_strings_only(member) for member in value)
    if isinstance(value, dict):
        return all(_strings_only(member) for member in value.values())
    return _text(value)


strings_only = _strings_only
"""Public name: what FORMAT.md allows an unlisted field to hold."""


def _capabilities(value: list[str]) -> list[str]:
    """A capability list as the graph holds it: a set, written in code-point order."""
    return sorted(set(value))


# --- shape -----------------------------------------------------------------------------


def _check_block(event: dict[str, Any], block: str) -> None:
    body = event.get(block)
    if not isinstance(body, dict):
        raise _Invalid(block)
    listed = BLOCK_FIELDS[block]
    for name in listed:
        path = f"{block}.{name}"
        value = body.get(name)
        if path in LIST_FIELDS:
            if not _text_list(value):
                raise _Invalid(path)
        elif name == "predicate":
            if not isinstance(value, dict):
                raise _Invalid(path)
            for part in ("id", "version"):
                if not _text(value.get(part)):
                    raise _Invalid(f"{path}.{part}")
            for extra, member in value.items():
                if extra not in ("id", "version") and not _strings_only(member):
                    raise _Invalid(f"{path}.{extra}")
        elif not _text(value):
            raise _Invalid(path)
    if block == "approval":
        if body["tier"] not in TIERS:
            raise _Invalid("approval.tier")
        if body["verdict"] not in VERDICTS:
            raise _Invalid("approval.verdict")
    for extra, member in body.items():
        if extra in listed:
            continue
        if block == "record" or not _strings_only(member):
            # `record` holds its three fields and nothing else: the event digest leaves it
            # out, so nothing would cover an extra field there.
            raise _Invalid(f"{block}.{extra}")


def _check_shape(event: dict[str, Any]) -> None:
    kind = event.get("kind")
    if not _text(kind) or kind not in KIND_FIELDS:
        raise _Invalid("kind")
    if not _text(event.get("requester")):
        raise _Invalid("requester")
    for block in BLOCK_FIELDS:
        _check_block(event, block)
    payload = event.get("payload")
    if not isinstance(payload, dict):
        raise _Invalid("payload")
    kind_fields = KIND_FIELDS[kind]
    for name in kind_fields:
        path = f"payload.{name}"
        if path in LIST_FIELDS:
            if not _text_list(payload.get(name)):
                raise _Invalid(path)
        elif not _text(payload.get(name)):
            raise _Invalid(path)
    if event["approval"]["verdict"] == "deny" and not _text(payload.get("refusal_reason")):
        raise _Invalid("payload.refusal_reason")
    for extra, member in payload.items():
        if extra not in kind_fields and not _strings_only(member):
            raise _Invalid(f"payload.{extra}")
    for extra, member in event.items():
        if extra not in TOP_LEVEL and not _strings_only(member):
            raise _Invalid(extra)


# --- the graph -------------------------------------------------------------------------


@dataclass
class _Graph:
    root_privilege: list[str]
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    edges: dict[str, dict[str, Any]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "root_privilege": self.root_privilege,
            "nodes": [self.nodes[key] for key in sorted(self.nodes)],
            "edges": [self.edges[key] for key in sorted(self.edges)],
        }

    def digest(self) -> str:
        return digest(self.as_dict())

    def known(self, principal: str) -> bool:
        return principal == ROOT or principal in self.nodes

    def status(self, principal: str) -> str:
        return "live" if principal == ROOT else str(self.nodes[principal]["status"])

    def privilege(self, principal: str) -> set[str]:
        if principal == ROOT:
            return set(self.root_privilege)
        return set(self.nodes[principal]["privilege"])

    def spawn_path(self, parent: str) -> list[str]:
        """`parent` and every ancestor up to the root, the literal `root` last."""
        path = [parent]
        current = parent
        while current in self.nodes:
            current = str(self.nodes[current]["parent"])
            path.append(current)
        return path

    def path_privilege(self, parent: str) -> set[str]:
        """The meet along the spawn path, the parent's own privilege included."""
        meet = set(self.root_privilege)
        for principal in self.spawn_path(parent):
            if self.known(principal):
                meet &= self.privilege(principal)
        return meet


# --- steps 4 and 5 ---------------------------------------------------------------------


def _beneficiaries(event: dict[str, Any], graph: _Graph) -> set[str]:
    payload = event["payload"]
    kind = event["kind"]
    found = {event["requester"]}
    if kind == "spawn":
        # The parent and its ancestors; a spawn's new node is not a beneficiary of its birth.
        found.update(graph.spawn_path(payload["parent"]))
    elif kind in ("route", "observe"):
        found.add(payload["from"])
    else:
        found.add(payload["node_id"])
    return found


def _spawn_refusal(event: dict[str, Any], graph: _Graph, catalogue: dict[str, Any]) -> str | None:
    payload = event["payload"]
    event_id = event["event_id"]
    parent = payload["parent"]
    if payload["node_id"] != node_id_for(event_id):
        return "node_named_itself"
    if payload["edge_id"] != edge_id_for(event_id):
        return "edge_named_itself"
    if payload["node_id"] in graph.nodes:
        return "node_exists"
    if payload["edge_id"] in graph.edges:
        return "edge_exists"
    if not graph.known(parent):
        return "parent_unknown"
    if graph.status(parent) != "live":
        return "parent_not_live"
    if payload["node_type"] not in catalogue:
        return "type_not_in_catalogue"
    ceiling = (
        graph.privilege(parent)
        & set(catalogue[payload["node_type"]])
        & graph.path_privilege(parent)
    )
    if not set(payload["privilege"]) <= ceiling:
        return "privilege_exceeds_meet"
    return None


def _edge_refusal(event: dict[str, Any], graph: _Graph) -> str | None:
    payload = event["payload"]
    if payload["edge_id"] != edge_id_for(event["event_id"]):
        return "edge_named_itself"
    if payload["edge_id"] in graph.edges:
        return "edge_exists"
    ends = (payload["from"], payload["to"])
    if any(not graph.known(end) for end in ends):
        return "endpoint_unknown"
    if event["kind"] == "route":
        if any(graph.status(end) != "live" for end in ends):
            return "route_to_non_live"
        if not graph.privilege(payload["to"]) <= graph.privilege(payload["from"]):
            return "route_escalates"
        return None
    if any(graph.status(end) == "reversed" for end in ends):
        return "observe_reversed"
    return None


def _status_refusal(event: dict[str, Any], graph: _Graph) -> str | None:
    payload = event["payload"]
    node = graph.nodes.get(payload["node_id"])
    if node is None:
        return "node_unknown"
    if payload["prior_status"] != node["status"]:
        return "prior_status_mismatch"
    kind = event["kind"]
    if kind == "quarantine" and node["status"] == "reversed":
        return "quarantine_reversed"
    if kind == "promote":
        if node["status"] != "quarantine":
            return "promote_not_from_quarantine"
        if event["rule"]["id"] == node["birth_rule"]:
            return "promoted_by_birth_rule"
    if kind == "reverse" and node["status"] == "reversed":
        return "already_reversed"
    return None


def first_refusal(
    event: dict[str, Any],
    graph: _Graph,
    catalogue: dict[str, Any],
    budgets: dict[str, str],
    spent: dict[str, int],
) -> str | None:
    """Steps 4 and 5 against the graph as it stands: the first failure's code, or None."""
    if event["approval"]["tier"] != "confirm":
        if set(event["condition"]["writable_by"]) & _beneficiaries(event, graph):
            return "condition_farmable"
    kind = event["kind"]
    rule_id = event["rule"]["id"]
    if kind not in SHRINKING and rule_id in budgets:
        if spent.get(rule_id, 0) >= int(budgets[rule_id]):
            return "rule_budget_exhausted"
    if kind == "spawn":
        return _spawn_refusal(event, graph, catalogue)
    if kind in ("route", "observe"):
        return _edge_refusal(event, graph)
    return _status_refusal(event, graph)


def _apply(event: dict[str, Any], graph: _Graph, catalogue: dict[str, Any]) -> None:
    payload = event["payload"]
    kind = event["kind"]
    event_id = event["event_id"]
    if kind == "spawn":
        parent = payload["parent"]
        ceiling = (
            graph.privilege(parent)
            & set(catalogue[payload["node_type"]])
            & graph.path_privilege(parent)
        )
        graph.nodes[payload["node_id"]] = {
            "id": payload["node_id"],
            "type": payload["node_type"],
            "privilege": _capabilities(payload["privilege"]),
            "birth_event": event_id,
            "birth_rule": event["rule"]["id"],
            "birth_ceiling": sorted(ceiling),
            "parent": parent,
            "status": "quarantine",
        }
        graph.edges[payload["edge_id"]] = {
            "id": payload["edge_id"],
            "from": parent,
            "to": payload["node_id"],
            "kind": "spawn",
            "birth_event": event_id,
        }
    elif kind in ("route", "observe"):
        graph.edges[payload["edge_id"]] = {
            "id": payload["edge_id"],
            "from": payload["from"],
            "to": payload["to"],
            "kind": kind,
            "birth_event": event_id,
        }
    else:
        new_status = {"quarantine": "quarantine", "promote": "live", "reverse": "reversed"}
        graph.nodes[payload["node_id"]]["status"] = new_status[kind]


# --- inputs outside any event ----------------------------------------------------------


def _check_inputs(fixture: Any, catalogue: Any) -> None:
    if not isinstance(fixture, dict) or not _text_list(fixture.get("root_privilege")):
        raise _Invalid("root_privilege")
    if "budgets" in fixture:
        budgets = fixture["budgets"]
        if not isinstance(budgets, dict) or not all(
            _text(key) and isinstance(value, str) and _BUDGET_VALUE.fullmatch(value)
            for key, value in budgets.items()
        ):
            raise _Invalid("budgets")
    if not isinstance(fixture.get("events"), list):
        raise _Invalid("events")
    if not isinstance(catalogue, dict) or not all(
        _text_list(entry) for entry in catalogue.values()
    ):
        raise _Invalid("catalogue")


# --- replay ----------------------------------------------------------------------------


class Replay:
    """An incremental replay: the state after the events fed so far, one event at a time.

    `feed` checks one event against the state as it stands and keeps the event's effect
    only if it replays without fault; a faulty event leaves the state exactly as it was.
    `replay` below is this, fed a whole record. The growth record store uses it to check
    each event before writing it, so what is written is by construction what a replay of
    the record re-derives.
    """

    def __init__(
        self, root_privilege: list[str], catalogue: dict[str, Any], budgets: dict[str, str]
    ) -> None:
        self.graph = _Graph(_capabilities(root_privilege))
        self.catalogue = catalogue
        self.budgets = dict(budgets)
        self.spent: dict[str, int] = {}
        self.seen: set[str] = set()
        self.chain = GENESIS
        self.reproduced = 0
        self.proposals = 0

    def feed(self, event: Any) -> dict[str, Any] | None:
        """None if `event` replays without fault (its effect kept); otherwise the
        `invalid` or `refused` result, with nothing changed."""
        if not isinstance(event, dict):
            return {"outcome": "invalid", "field": "events", "event_id": ""}
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not _text(event_id):
            return {"outcome": "invalid", "field": "event_id", "event_id": ""}
        try:
            _check_shape(event)
        except _Invalid as fault:
            return {"outcome": "invalid", "field": fault.field, "event_id": event_id}
        graph = _Graph(
            self.graph.root_privilege,
            copy.deepcopy(self.graph.nodes),
            dict(self.graph.edges),
        )
        spent = dict(self.spent)
        try:
            _replay_one(event, graph, self.catalogue, self.budgets, spent, self.seen, self.chain)
        except _Refused as corrupt:
            return {"outcome": "refused", "code": corrupt.code, "event_id": event_id}
        self.graph = graph
        self.spent = spent
        verdict = event["approval"]["verdict"]
        if verdict == "deny":
            self.reproduced += 1
        elif verdict == "propose":
            self.proposals += 1
        self.seen.add(event_id)
        self.chain = event_digest(event)
        return None

    def result(self) -> dict[str, Any]:
        """The `ok` result for the events fed so far."""
        statuses = [node["status"] for node in self.graph.nodes.values()]
        return {
            "outcome": "ok",
            "graph_digest": self.graph.digest(),
            "nodes": len(self.graph.nodes),
            "edges": len(self.graph.edges),
            "quarantine": statuses.count("quarantine"),
            "reversed": statuses.count("reversed"),
            "refusals_reproduced": self.reproduced,
            "proposals": self.proposals,
        }

    def digest_after(self, event: dict[str, Any]) -> str:
        """The graph digest once `event`'s verdict is applied: for a permit, the graph
        with its effect; for a deny or a propose, the graph unchanged. The state is not
        changed. Used to fill an event's `record.post_digest` before it is fed."""
        if event["approval"]["verdict"] != "permit":
            return self.graph.digest()
        graph = _Graph(
            self.graph.root_privilege, copy.deepcopy(self.graph.nodes), dict(self.graph.edges)
        )
        _apply(event, graph, self.catalogue)
        return graph.digest()

    def graph_dict(self) -> dict[str, Any]:
        """The graph's canonical dict, the one its digest is taken over."""
        return self.graph.as_dict()


def replay(fixture: Any, catalogue: Any) -> dict[str, Any]:
    """Replay one record from the empty graph; the format's result object."""
    try:
        _check_inputs(fixture, catalogue)
    except _Invalid as fault:
        return {"outcome": "invalid", "field": fault.field, "event_id": ""}
    state = Replay(fixture["root_privilege"], catalogue, fixture.get("budgets", {}))
    for event in fixture["events"]:
        stopped = state.feed(event)
        if stopped is not None:
            return stopped
    return state.result()


def check_inputs(fixture: Any, catalogue: Any) -> str | None:
    """The field at fault in a record's inputs outside any event, or None."""
    try:
        _check_inputs(fixture, catalogue)
    except _Invalid as fault:
        return fault.field
    return None


def _replay_one(
    event: dict[str, Any],
    graph: _Graph,
    catalogue: dict[str, Any],
    budgets: dict[str, str],
    spent: dict[str, int],
    seen: set[str],
    chain: str,
) -> None:
    """Steps 2 to 6 for one event that passed the shape check; raises `_Refused`."""
    record = event["record"]
    if event["event_id"] in seen:
        raise _Refused("event_id_reused")
    if record["chain"] != chain:
        raise _Refused("chain_broken")
    if record["pre_digest"] != graph.digest():
        raise _Refused("pre_digest_mismatch")
    verdict = event["approval"]["verdict"]
    if verdict == "permit":
        code = first_refusal(event, graph, catalogue, budgets, spent)
        if code is not None:
            raise _Refused(code)
        _apply(event, graph, catalogue)
    elif verdict == "deny":
        code = first_refusal(event, graph, catalogue, budgets, spent)
        if code is None:
            raise _Refused("deny_not_reproducible")
        if code != event["payload"]["refusal_reason"]:
            raise _Refused("deny_reason_mismatch")
    if record["post_digest"] != graph.digest():
        raise _Refused("post_digest_mismatch")
    if verdict == "permit" and event["kind"] not in SHRINKING:
        rule_id = event["rule"]["id"]
        spent[rule_id] = spent.get(rule_id, 0) + 1
