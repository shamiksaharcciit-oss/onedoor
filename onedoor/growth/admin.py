"""Admin commands for a growth workflow: writing its starting nodes, and exporting its record.

**install** writes the workflow's starting state: for each node in the upstream policy's
`installed` list, in list order, an `R-install` spawn, an `R-promote` promote and an
`R-install` route from `root`. The promote comes before the route because a route needs
both ends live. Every event is at `confirm` tier, condition `operator.install`
(writable by `operator`), and names the admin who ran the command as
`principal:onedoor-admin:<pseudonym>`. The pseudonym is a keyed hash of the admin
account's username under the store's fingerprint secret, never the username itself. It
is a person setting up the starting state, not growth, so it never goes to the console;
the console checks a ratifier only on an event that answers one of its requests.
It runs once per workflow, before anything else: it refuses if the workflow already has
any event or has uploaded anything. Every run is logged in `growth_admin_log`, whether
it wrote or was refused.

**export** writes the workflow's record in the replay-fixture shape (`root_privilege`,
`budgets`, `events`) with its catalogue beside it, after checking the stored graph and
spend against a fresh replay. Replaying the export gives `ok`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from typing import Any

from onedoor.growth import checker, record
from onedoor.growth import policy as growth_policy
from onedoor.growth.policy import RuleSpec, WorkflowGrowth
from onedoor.store.clock import now_utc, to_iso

ADMIN_PRINCIPAL_PREFIX = "principal:onedoor-admin:"
INSTALL_LEDGER_REF = "ledger:install"


class GrowthAdminError(RuntimeError):
    """An admin command refused; nothing was written beyond its log line."""


def admin_principal(username: str, secret: bytes) -> str:
    """The admin's pseudonymous principal: a keyed hash of the username, 16 hex characters."""
    mac = hmac.new(secret, f"onedoor-admin:{username}".encode(), hashlib.sha256).hexdigest()
    return ADMIN_PRINCIPAL_PREFIX + mac[:16]


def load_workflow(conn: sqlite3.Connection, workflow: str) -> WorkflowGrowth:
    """The workflow's configuration as loaded into the store, rebuilt and re-validated."""
    row = conn.execute(
        "SELECT config_json FROM growth_policies WHERE workflow=?", (workflow,)
    ).fetchone()
    if row is None:
        raise GrowthAdminError(f"no growth workflow {workflow!r} is loaded in this store")
    return growth_policy.from_config(json.loads(row["config_json"]))


def _log(
    conn: sqlite3.Connection, workflow: str, command: str, actor: str, outcome: str, detail: str
) -> None:
    conn.execute(
        "INSERT INTO growth_admin_log (workflow, command, actor, outcome, detail, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (workflow, command, actor, outcome, detail, to_iso(now_utc())),
    )


def event_id_for(workflow: str, position: int) -> str:
    """A record's event ids: the workflow and the event's position, unique in its chain."""
    return f"{workflow}-{position:06d}"


def _event(
    *,
    state: checker.Replay,
    chain: str,
    event_id: str,
    kind: str,
    rule_id: str,
    rule: RuleSpec,
    ratifier: str,
    policy_version: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event_id": event_id,
        "kind": kind,
        "requester": ratifier,
        "payload": payload,
        "rule": {
            "id": rule_id,
            "version": rule.version,
            "production": rule.production,
            "composition_check": rule.composition_check,
        },
        "condition": {
            "instrument": growth_policy.INSTALL_INSTRUMENT,
            "window": "once",
            "value": "installed",
            "writable_by": list(growth_policy.INSTALL_WRITERS),
        },
        "approval": {
            "tier": "confirm",
            "predicate": {"id": f"growth/{rule_id}", "version": policy_version},
            "ratifier": ratifier,
            "verdict": "permit",
        },
        "record": {"pre_digest": state.graph.digest(), "post_digest": "", "chain": chain},
    }
    event["record"]["post_digest"] = state.digest_after(event)
    return event


def install(
    conn: sqlite3.Connection,
    workflow: str,
    *,
    admin_username: str,
    secret: bytes,
    policy_version: str,
) -> list[str]:
    """Write the workflow's installed nodes. Returns the event ids written.

    Runs in one transaction: every event, or none. Refused (and logged) if the workflow
    has any event already or has uploaded anything."""
    actor = admin_principal(admin_username, secret)
    config = load_workflow(conn, workflow)
    uploaded = conn.execute(
        "SELECT anchor_events FROM growth_workflow_state WHERE workflow=?", (workflow,)
    ).fetchone()
    if record.has_events(conn, workflow) or (uploaded and uploaded["anchor_events"]):
        _log(conn, workflow, "install", actor, "refused", "the workflow already has a record")
        raise GrowthAdminError(
            f"workflow {workflow!r} already has a record; install runs once, before anything else"
        )
    inputs = record.Inputs.from_replay_inputs(config.replay_inputs)
    written: list[str] = []

    def write(kind: str, rule_id: str, payload_for: Any) -> str:
        position, chain = record.tip(conn, workflow)
        state = record.replay(record.events(conn, workflow), inputs)
        if not isinstance(state, checker.Replay):
            raise GrowthAdminError(f"workflow {workflow!r}: the stored record does not replay")
        event_id = event_id_for(workflow, position)
        event = _event(
            state=state,
            chain=chain,
            event_id=event_id,
            kind=kind,
            rule_id=rule_id,
            rule=config.rules[rule_id],
            ratifier=actor,
            policy_version=policy_version,
            payload=payload_for(event_id),
        )
        record.append(conn, workflow, event, inputs)
        written.append(event_id)
        return event_id

    conn.execute("SAVEPOINT growth_install")
    try:
        for name, node_type in config.upstream.installed:
            spawn_id = write(
                "spawn",
                "R-install",
                lambda event_id, node_type=node_type, name=name: {
                    "node_id": checker.node_id_for(event_id),
                    "node_type": node_type,
                    "parent": checker.ROOT,
                    "privilege": sorted(set(inputs.catalogue[node_type])),
                    "edge_id": checker.edge_id_for(event_id),
                    "installed": name,
                },
            )
            node_id = checker.node_id_for(spawn_id)
            write(
                "promote",
                "R-promote",
                lambda _event_id, node_id=node_id: {
                    "node_id": node_id,
                    "prior_status": "quarantine",
                    "ledger_ref": INSTALL_LEDGER_REF,
                },
            )
            write(
                "route",
                "R-install",
                lambda event_id, node_id=node_id: {
                    "edge_id": checker.edge_id_for(event_id),
                    "from": checker.ROOT,
                    "to": node_id,
                },
            )
        conn.execute(
            "INSERT INTO growth_workflow_state (workflow, state, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(workflow) DO NOTHING",
            (workflow, "normal", to_iso(now_utc())),
        )
        _log(conn, workflow, "install", actor, "written", f"{len(written)} events")
    except BaseException:
        conn.execute("ROLLBACK TO growth_install")
        conn.execute("RELEASE growth_install")
        _log(conn, workflow, "install", actor, "refused", "an install event would not replay")
        raise
    conn.execute("RELEASE growth_install")
    return written


def export(conn: sqlite3.Connection, workflow: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the record in fixture shape, its catalogue), after verifying the stored state."""
    config = load_workflow(conn, workflow)
    inputs = record.Inputs.from_replay_inputs(config.replay_inputs)
    if record.has_events(conn, workflow):
        record.verify(conn, workflow, inputs)
    fixture = {
        "root_privilege": inputs.root_privilege,
        "budgets": inputs.budgets,
        "events": record.events(conn, workflow),
    }
    return fixture, inputs.catalogue


def clear_stop(
    conn: sqlite3.Connection,
    workflow: str,
    *,
    admin_username: str,
    secret: bytes,
    policy_version: str,
    kill_switch: bool,
) -> list[str]:
    """Clear a workflow's stopped state, as an admin, after the cause is resolved.

    If the kill switch is engaged now, the grown components it blocked while the workflow
    was stopped are taken out of action in the record too: one `quarantine` event for each
    live grown node (written by the admin, at `confirm`), listed in the return value. A
    grown node already in quarantine needs none. Then the workflow is back to `normal`,
    its anchor kept, and the next sync uploads what the console lacks. Refused (and
    logged) if the workflow is not stopped. Returns the event ids written."""
    actor = admin_principal(admin_username, secret)
    row = conn.execute(
        "SELECT state FROM growth_workflow_state WHERE workflow=?", (workflow,)
    ).fetchone()
    if row is None or row["state"] != "stopped":
        _log(conn, workflow, "clear-stop", actor, "refused", "the workflow is not stopped")
        raise GrowthAdminError(f"workflow {workflow!r} is not stopped")
    config = load_workflow(conn, workflow)
    inputs = record.Inputs.from_replay_inputs(config.replay_inputs)
    written: list[str] = []
    conn.execute("SAVEPOINT growth_clear_stop")
    try:
        if kill_switch:
            live_grown = [
                r["node_id"]
                for r in conn.execute(
                    "SELECT node_id FROM growth_nodes WHERE workflow=? AND status='live' "
                    "AND birth_rule != 'R-install' ORDER BY node_id",
                    (workflow,),
                )
            ]
            for node_id in live_grown:
                position, chain = record.tip(conn, workflow)
                state = record.replay(record.events(conn, workflow), inputs)
                if not isinstance(state, checker.Replay):
                    raise GrowthAdminError(f"workflow {workflow!r}: the record does not replay")
                event_id = event_id_for(workflow, position)
                event = _event(
                    state=state,
                    chain=chain,
                    event_id=event_id,
                    kind="quarantine",
                    rule_id="R-requalify",
                    rule=config.rules["R-requalify"],
                    ratifier=actor,
                    policy_version=policy_version,
                    payload={"node_id": node_id, "prior_status": "live"},
                )
                event["condition"]["value"] = "kill-switch-while-stopped"
                event["condition"]["window"] = "clear-stop"
                event["record"]["post_digest"] = state.digest_after(event)
                record.append(conn, workflow, event, inputs)
                written.append(event_id)
        conn.execute(
            "UPDATE growth_workflow_state SET state='normal', stopped_reason=NULL, updated_at=? "
            "WHERE workflow=?",
            (to_iso(now_utc()), workflow),
        )
        _log(
            conn,
            workflow,
            "clear-stop",
            actor,
            "written",
            f"stop cleared; quarantined while stopped: {', '.join(written) or 'none'}",
        )
    except BaseException:
        conn.execute("ROLLBACK TO growth_clear_stop")
        conn.execute("RELEASE growth_clear_stop")
        _log(conn, workflow, "clear-stop", actor, "refused", "an event would not replay")
        raise
    conn.execute("RELEASE growth_clear_stop")
    return written
