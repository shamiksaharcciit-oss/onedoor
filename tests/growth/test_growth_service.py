"""The growth gate through the decision service (S4): requests from named keys, the status
mapping of interface 0.2, the tiers, node keys, and a grown node acting through /v1/decide.

A real service app on a real store, a real key store, and a policy file whose growth
section names an upstream policy, as a deployment runs. The console's copy is stood in for by
setting the workflow's anchor directly; the console client itself is S5.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from onedoor.growth import admin, checker, record
from onedoor.guardrail import killswitch
from onedoor.service import keys as key_fingerprint
from onedoor.service.app import create_app
from onedoor.service.key_store import KeyStore
from onedoor.service.key_store import open_store as open_key_store
from onedoor.store.db import connect

POLICIES = Path(__file__).resolve().parent / "policy_format" / "policies"
RULE = {"version": "1", "production": "grow-or-shrink", "composition_check": "C0"}
ENV_DECIDE = "env-decide-key-not-named"


def _rules(grow_tier: str) -> dict[str, Any]:
    tiers = {
        "R-install": "confirm",
        "R-grow": grow_tier,
        "R-promote": "confirm",
        "R-remove": "shadow",
        "R-requalify": "auto",
    }
    return {rule: {**RULE, "tier": tier} for rule, tier in tiers.items()}


def _deployment(
    folder: Path,
    *,
    grow: str = "auto",
    tools_are_privileges: bool = False,
    console_url: str = "http://127.0.0.1:9",
) -> Path:
    text = (POLICIES / "ingest-growth.yaml").read_text(encoding="utf-8")
    if grow == "auto":
        text = text.replace(
            "approval: {grow: person, promote: person}", "approval: {grow: auto, promote: person}"
        )
    (folder / "ingest-growth.yaml").write_text(text, encoding="utf-8")
    doc = {
        "policies": [
            {"action_type": "doc.read", "tier": 0, "dry_run": False},
            {
                "action_type": "chunk.write",
                "tier": 1,
                "dry_run": False,
                "compensating_command": "chunk.restore",
            },
            {
                "action_type": "chunk.restore",
                "tier": 1,
                "dry_run": False,
                "compensating_command": "chunk.write",
            },
            {
                "action_type": "vector.write",
                "tier": 1,
                "dry_run": False,
                "compensating_command": "chunk.restore",
            },
        ],
        "growth": {
            "ingest": {
                "oneloop_policy": "ingest-growth.yaml",
                "tools_are_privileges": tools_are_privileges,
                "instruments": {
                    "parse_error_rate": ["ops-metrics"],
                    "exam_pass_rate": ["ops-metrics"],
                    "operator.install": ["operator"],
                },
                "rules": _rules("confirm" if grow == "person" else "auto"),
                "requesters": ["ingest-govern", "ops-metrics"],
                "capabilities": {
                    "doc.read": "read",
                    "chunk.write": "write:chunks",
                    "vector.write": "write:vectors",
                },
                "console": {"url": console_url, "token_env": "ONEDOOR_TEST_CONSOLE_TOKEN"},
            }
        },
    }
    path = folder / "policies.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return path


class Deployment:
    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch, **kw: Any) -> None:
        monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", ENV_DECIDE)
        # S4's tests stand the console in by setting the anchor by hand: no uploads.
        monkeypatch.setenv("ONEDOOR_GROWTH_SYNC_SECONDS", "0")
        monkeypatch.delenv("ONEDOOR_ADMIN_KEYS", raising=False)
        self.db = folder / "svc.db"
        self.keys_db = folder / "keys.db"
        policies = _deployment(folder, **kw)
        self.client = TestClient(
            create_app(db_path=str(self.db), policies=str(policies), key_store_db=str(self.keys_db))
        )
        self.store = KeyStore(
            open_key_store(str(self.keys_db)),
            secret=key_fingerprint.load_secret(str(self.keys_db)),
        )
        self.conn = connect(str(self.db))
        self.govern = self.named_key("ingest-govern")

    def named_key(self, name: str | None) -> str:
        _stored, raw = self.store.insert_new_key(role="decide", label="test", principal=name)
        return raw

    def grow(self, key: str | None = None, **body: Any) -> Any:
        return self.client.post(
            "/v1/growth/ingest/decide", json=_spawn(**body), headers=_h(key or self.govern)
        )

    def get(self, request_id: str, key: str | None = None) -> Any:
        return self.client.get(
            f"/v1/growth/ingest/requests/{request_id}", headers=_h(key or self.govern)
        )

    def console_holds_everything(self) -> None:
        self.conn.execute(
            "INSERT INTO growth_workflow_state (workflow, state, anchor_events, updated_at) "
            "VALUES ('ingest', 'normal', 1000000, 'now') "
            "ON CONFLICT(workflow) DO UPDATE SET anchor_events=1000000"
        )

    def set_state(self, state: str) -> None:
        self.conn.execute(
            "INSERT INTO growth_workflow_state (workflow, state, updated_at) VALUES ('ingest', ?, 'now') "
            "ON CONFLICT(workflow) DO UPDATE SET state=excluded.state",
            (state,),
        )

    def events(self) -> list[dict[str, Any]]:
        return record.events(self.conn, "ingest")


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


REQUEST = {"request": "grow:pdf", "request_grounds": "handbook-2", "evidence": {"class": "pdf"}}


def _spawn(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "spawn",
        "rule": {"id": "R-grow"},
        "condition": {
            "instrument": "parse_error_rate.pdf",
            "value": "gt:0.10",
            "window": "batch-3",
        },
        "payload": {
            "node_type": "chunker.grown",
            "parent": "root",
            "privilege": ["read", "write:chunks"],
        },
    }
    for key, value in over.items():
        body[key] = value
    return body


@pytest.fixture
def dep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Deployment:
    return Deployment(tmp_path, monkeypatch)


def _node_with_key(dep: Deployment) -> tuple[str, str]:
    """A permitted spawn the console holds, and its node key from the first GET."""
    first = dep.grow().json()
    if first["state"] == "permitted":  # the console already holds everything
        return first["node_id"], first["node_key"]
    assert first["state"] == "waiting_for_console"
    dep.console_holds_everything()
    got = dep.get(first["event_id"]).json()
    assert got["state"] == "permitted"
    return got["node_id"], got["node_key"]


# --- named keys --------------------------------------------------------------------------------


def test_a_key_name_is_kept_on_rotation_and_never_edited(dep: Deployment) -> None:
    stored, raw = dep.store.insert_new_key(role="decide", label="x", principal="svc-a")
    assert dep.store.principal_for(raw) == "svc-a"
    rotated, raw2 = dep.store.revoke_and_insert_new_key(stored.key_id, role="decide", label="x")
    assert rotated.principal == "svc-a"
    assert dep.store.principal_for(raw2) == "svc-a"
    assert dep.store.principal_for(raw) is None, "the old key is revoked"
    with pytest.raises(sqlite3.IntegrityError, match="set once"):
        dep.store._conn.execute(
            "UPDATE service_keys SET principal='svc-b' WHERE key_id=?", (rotated.key_id,)
        )


@pytest.mark.parametrize(
    "name",
    [
        "",
        "A-upper",
        ".dot-first",
        "-dash-first",
        "a" * 65,
        "has space",
        "policy:onedoor:x",
        "principal:console:c:p",
        "principal:onedoor-admin:x",
        "key-hmac:abc",
    ],
)
def test_a_bad_or_reserved_name_is_refused(dep: Deployment, name: str) -> None:
    from onedoor.service.key_store import KeyStoreError

    with pytest.raises(KeyStoreError):
        dep.store.insert_new_key(role="decide", label="x", principal=name)


@pytest.mark.parametrize("name", ["a", "a" * 64, "svc.metrics:prod_1-a", "0lead-digit"])
def test_a_good_name_loads_at_the_edges(dep: Deployment, name: str) -> None:
    stored, _raw = dep.store.insert_new_key(role="decide", label="x", principal=name)
    assert stored.principal == name


def test_only_a_decide_key_carries_a_name(dep: Deployment) -> None:
    from onedoor.service.key_store import KeyStoreError

    with pytest.raises(KeyStoreError):
        dep.store.insert_new_key(role="admin", label="x", principal="svc-a")


def test_creating_a_named_key_audits_the_admin_the_name_and_the_fingerprint(tmp_path: Path) -> None:
    from onedoor.studio.store import open_store
    from onedoor.ui import key_admin

    studio = open_store(tmp_path / "studio.db")
    store = KeyStore(open_key_store(str(tmp_path / "k.db")), secret=b"s")
    stored, raw = key_admin.create_key(
        audit_conn=studio,
        key_store=store,
        role="decide",
        label="lbl",
        actor="alice",
        principal="svc-a",
    )
    row = studio.execute("SELECT * FROM account_audit ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["actor"] == "alice"
    assert "svc-a" in row["event"]
    assert key_fingerprint.fingerprint(raw, b"s") in row["event"]
    assert raw not in row["event"]
    assert stored.principal == "svc-a"


# --- who may ask ------------------------------------------------------------------------------


def test_who_may_ask_and_the_403s(dep: Deployment) -> None:
    unnamed = dep.named_key(None)
    stranger = dep.named_key("someone-else")
    assert dep.grow(ENV_DECIDE).status_code == 403
    assert dep.grow(ENV_DECIDE).json() == {"reason": "workflow_not_allowed"}
    assert dep.grow(unnamed).json() == {"reason": "workflow_not_allowed"}
    assert dep.grow(stranger).json() == {"reason": "workflow_not_allowed"}
    unknown = dep.client.post("/v1/growth/nope/decide", json=_spawn(), headers=_h(dep.govern))
    assert (unknown.status_code, unknown.json()) == (403, {"reason": "workflow_not_allowed"})
    missing = dep.client.post("/v1/growth/ingest/decide", json=_spawn())
    assert (missing.status_code, missing.json()) == (401, {"reason": "unauthorized"})
    assert dep.grow("not-a-key").status_code == 401
    assert dep.events() == []
    refusals = dep.conn.execute("SELECT caller, status, reason FROM growth_refusals").fetchall()
    assert len(refusals) == 5
    assert all("not-a-key" not in r["caller"] and ENV_DECIDE not in r["caller"] for r in refusals)


def test_only_a_known_key_refused_is_logged(
    dep: Deployment, monkeypatch: pytest.MonkeyPatch
) -> None:
    """onedoor 0.16: a growth refusal row is written only for a key the service knows. No
    key, a made-up key and a revoked key get their 401 and write nothing; a known key of
    another role, from the key store or a key list, gets the same 401 and one row."""

    def rows() -> list[Any]:
        return dep.conn.execute(
            "SELECT caller, status, reason FROM growth_refusals ORDER BY id"
        ).fetchall()

    revoked_stored, revoked = dep.store.insert_new_key(role="decide", label="old")
    dep.store.revoke(revoked_stored.key_id)
    missing = dep.client.post("/v1/growth/ingest/decide", json=_spawn())
    assert (missing.status_code, missing.json()) == (401, {"reason": "unauthorized"})
    for key in ("made-up-key", revoked):
        resp = dep.grow(key)
        assert (resp.status_code, resp.json()) == (401, {"reason": "unauthorized"})
        assert dep.get("ingest-000000", key=key).status_code == 401
    assert rows() == []

    _stored, admin_key = dep.store.insert_new_key(role="admin", label="adm")
    monkeypatch.setenv("ONEDOOR_ENGAGE_KEYS", "env-engage-key")
    for key in (admin_key, "env-engage-key"):
        resp = dep.grow(key)
        assert (resp.status_code, resp.json()) == (401, {"reason": "unauthorized"})
    got = rows()
    assert [(r["status"], r["reason"]) for r in got] == [(401, "unauthorized")] * 2
    assert all(r["caller"].startswith(key_fingerprint.PREFIX) for r in got)
    assert got[0]["caller"] != got[1]["caller"]
    assert all(admin_key not in r["caller"] and "env-engage" not in r["caller"] for r in got)

    _node, node_key = _node_with_key(dep)
    assert dep.grow(node_key).status_code == 403
    assert [(r["status"], r["reason"]) for r in rows()][-1] == (403, "node_key_not_allowed")


def test_a_node_key_is_refused_on_every_growth_route(dep: Deployment) -> None:
    _node, node_key = _node_with_key(dep)
    resp = dep.grow(node_key)
    assert (resp.status_code, resp.json()) == (403, {"reason": "node_key_not_allowed"})
    got = dep.get("ingest-000000", key=node_key)
    assert (got.status_code, got.json()) == (403, {"reason": "node_key_not_allowed"})


def test_two_active_keys_sharing_a_name_both_ask_as_that_name(dep: Deployment) -> None:
    second = dep.named_key("ingest-govern")
    assert dep.grow().status_code == 200
    assert dep.grow(second).status_code == 200
    assert [e["requester"] for e in dep.events()] == ["ingest-govern", "ingest-govern"]


# --- the body ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {**_spawn(), "event_id": "x"},
        {**_spawn(), "requester": "x"},
        {**_spawn(), "approval": {}},
        {**_spawn(), "record": {}},
        _spawn(rule={"id": "R-grow", "version": "9"}),
        _spawn(
            condition={
                "instrument": "parse_error_rate",
                "value": "v",
                "window": "w",
                "writable_by": [],
            }
        ),
        _spawn(
            payload={
                "node_type": "chunker.grown",
                "parent": "root",
                "privilege": [],
                "node_id": "n-x",
            }
        ),
        _spawn(
            payload={
                "node_type": "chunker.grown",
                "parent": "root",
                "privilege": [],
                "answers": "x",
            }
        ),
        _spawn(
            payload={
                "node_type": "chunker.grown",
                "parent": "root",
                "privilege": [],
                "refusal_reason": "x",
            }
        ),
    ],
)
def test_an_owned_field_is_refused(dep: Deployment, body: dict[str, Any]) -> None:
    resp = dep.client.post("/v1/growth/ingest/decide", json=body, headers=_h(dep.govern))
    assert (resp.status_code, resp.json()) == (400, {"reason": "owned_field"})
    assert dep.events() == []


@pytest.mark.parametrize("extra", [3, True, None, " ", ["ok", ""], {"a": 1}])
def test_a_bad_extra_field_is_refused(dep: Deployment, extra: Any) -> None:
    payload = {"node_type": "chunker.grown", "parent": "root", "privilege": [], "drafted_by": extra}
    resp = dep.grow(payload=payload)
    assert (resp.status_code, resp.json()) == (400, {"reason": "bad_extra_field"})


def test_extra_string_fields_are_carried_verbatim(dep: Deployment) -> None:
    extra = {"specialises": "pdf", "evidence": {"class": "pdf", "batch": "3"}, "exam": "8 of 8"}
    payload = {"node_type": "chunker.grown", "parent": "root", "privilege": ["read"], **extra}
    assert dep.grow(payload=payload).status_code == 200
    written = dep.events()[0]["payload"]
    assert {k: written[k] for k in extra} == extra


@pytest.mark.parametrize("escalate", ["auto", "observe", "CONFIRM", 1])
def test_only_confirm_may_be_asked_for_as_escalation(dep: Deployment, escalate: Any) -> None:
    resp = dep.grow(escalate=escalate)
    assert (resp.status_code, resp.json()) == (400, {"reason": "bad_escalate"})


def test_a_malformed_body_is_a_bad_request(dep: Deployment) -> None:
    resp = dep.client.post("/v1/growth/ingest/decide", content=b"{not json", headers=_h(dep.govern))
    assert (resp.status_code, resp.json()) == (400, {"reason": "bad_request"})


# --- refused before any check (409) ------------------------------------------------------------


def test_the_409s_and_nothing_written(dep: Deployment) -> None:
    def ask(**over: Any) -> Any:
        return dep.grow(**over).json()

    assert ask(rule={"id": "R-install"}) == {
        "state": "refused",
        "reason": "growth_install_not_requestable",
    }
    assert ask(rule={"id": "R-specialise"}) == {"state": "refused", "reason": "growth_unknown_rule"}
    assert ask(condition={"instrument": "queue_depth", "value": "v", "window": "w"}) == {
        "state": "refused",
        "reason": "growth_unknown_instrument",
    }
    dep.set_state("stopped")
    assert ask() == {"state": "refused", "reason": "growth_stopped"}
    dep.set_state("reduced")
    assert ask() == {"state": "refused", "reason": "growth_reduced_mode"}
    dep.set_state("normal")
    killswitch.set_engaged(dep.conn, True)
    assert ask() == {"state": "refused", "reason": "growth_killswitch"}
    assert dep.events() == []


def test_shrinking_passes_reduced_mode_and_the_kill_switch_but_not_a_stop(dep: Deployment) -> None:
    node, _key = _node_with_key(dep)
    quarantine = {
        "kind": "quarantine",
        "rule": {"id": "R-requalify"},
        "condition": {"instrument": "exam_pass_rate.pdf", "value": "lt:1.0", "window": "batch-4"},
        "payload": {"node_id": node, "prior_status": "quarantine"},
    }
    dep.set_state("reduced")
    killswitch.set_engaged(dep.conn, True)
    resp = dep.client.post("/v1/growth/ingest/decide", json=quarantine, headers=_h(dep.govern))
    assert resp.json()["state"] in ("permitted", "waiting_for_console")
    dep.set_state("stopped")
    resp = dep.client.post("/v1/growth/ingest/decide", json=quarantine, headers=_h(dep.govern))
    assert resp.json() == {"state": "refused", "reason": "growth_stopped"}


# --- the tiers and the answers -----------------------------------------------------------------


def test_an_automatic_spawn_waits_for_the_console_then_gives_its_key_once(dep: Deployment) -> None:
    first = dep.grow().json()
    assert first == {"state": "waiting_for_console", "event_id": "ingest-000000"}
    assert dep.get("ingest-000000").json()["state"] == "waiting_for_console"
    dep.console_holds_everything()
    got = dep.get("ingest-000000").json()
    assert got["state"] == "permitted" and "node_key" in got
    key = got["node_key"]
    again = dep.get("ingest-000000").json()
    assert again["node_key_issued"] is True and "node_key" not in again
    stored = dep.conn.execute("SELECT key_sha256 FROM growth_node_keys").fetchall()
    assert [r["key_sha256"] for r in stored] == [hashlib.sha256(key.encode()).hexdigest()]
    assert key.encode() not in dep.db.read_bytes(), "the key itself is never stored"
    event = dep.events()[0]
    assert event["approval"]["ratifier"].startswith("policy:onedoor:")
    assert (
        event["approval"]["ratifier"].removeprefix("policy:onedoor:")
        == event["approval"]["predicate"]["version"]
    )
    assert event["condition"]["writable_by"] == ["ops-metrics"]
    assert event["requester"] == "ingest-govern"


def test_each_permitted_spawn_gets_a_new_key(dep: Deployment) -> None:
    _n1, k1 = _node_with_key(dep)
    _n2, k2 = _node_with_key(dep)
    assert k1 != k2


def test_a_spawn_that_fails_a_check_is_denied_with_its_code(dep: Deployment) -> None:
    resp = dep.grow(payload={"node_type": "chunker.grown", "parent": "root", "privilege": ["pay"]})
    assert resp.json() == {
        "state": "denied",
        "event_id": "ingest-000000",
        "code": "privilege_exceeds_meet",
    }
    assert dep.events()[0]["approval"]["verdict"] == "deny"


def test_a_requester_who_writes_the_measurement_is_refused_below_confirm(dep: Deployment) -> None:
    metrics = dep.named_key("ops-metrics")
    resp = dep.grow(metrics)
    assert resp.json()["code"] == "condition_farmable"
    escalated = dep.grow(
        metrics, escalate="confirm", payload={**_spawn()["payload"], **REQUEST}
    ).json()
    assert escalated["state"] == "waiting", "at confirm a person decides instead"


def test_escalation_writes_a_confirm_tier_propose(dep: Deployment) -> None:
    resp = dep.grow(escalate="confirm", payload={**_spawn()["payload"], **REQUEST}).json()
    assert resp == {"state": "waiting", "request_id": "ingest-000000"}
    event = dep.events()[0]
    assert (event["approval"]["tier"], event["approval"]["verdict"]) == ("confirm", "propose")


def test_a_shadow_tier_rule_proposes_and_changes_nothing(dep: Deployment) -> None:
    node, _key = _node_with_key(dep)
    remove = {
        "kind": "reverse",
        "rule": {"id": "R-remove"},
        "condition": {
            "instrument": "parse_error_rate.pdf",
            "value": "gt:0.25",
            "window": "batch-5",
        },
        "payload": {"node_id": node, "prior_status": "quarantine"},
    }
    resp = dep.client.post("/v1/growth/ingest/decide", json=remove, headers=_h(dep.govern)).json()
    assert resp["state"] == "proposed"
    status = dep.conn.execute("SELECT status FROM growth_nodes WHERE node_id=?", (node,)).fetchone()
    assert status["status"] == "quarantine"


def test_person_grow_writes_a_confirm_propose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dep = Deployment(tmp_path, monkeypatch, grow="person")
    assert dep.grow(payload={**_spawn()["payload"], **REQUEST}).json() == {
        "state": "waiting",
        "request_id": "ingest-000000",
    }


# --- a grown node through /v1/decide -----------------------------------------------------------


def _decide(dep: Deployment, key: str, action_type: str, node_id: str | None) -> Any:
    body: dict[str, Any] = {"action_type": action_type, "params": {}}
    if node_id is not None:
        body["node_id"] = node_id
    return dep.client.post("/v1/decide", json=body, headers=_h(key)).json()


def _promote(dep: Deployment, node: str) -> None:
    """Promote a node directly in the record, standing in for a confirm answer (S6)."""
    workflow = admin.load_workflow(dep.conn, "ingest")
    inputs = record.Inputs.from_replay_inputs(workflow.replay_inputs)
    state = record.replay(record.events(dep.conn, "ingest"), inputs)
    assert isinstance(state, checker.Replay)
    position, chain = record.tip(dep.conn, "ingest")
    event = admin._event(
        state=state,
        chain=chain,
        event_id=admin.event_id_for("ingest", position),
        kind="promote",
        rule_id="R-promote",
        rule=workflow.rules["R-promote"],
        ratifier="principal:console:test:p1",
        policy_version="v",
        payload={"node_id": node, "prior_status": "quarantine", "ledger_ref": "ledger:1"},
    )
    record.append(dep.conn, "ingest", event, inputs)


def _refusal_audited(dep: Deployment, reason: str) -> bool:
    row = dep.conn.execute(
        "SELECT decision, reason_code FROM actions_audit ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return (row["decision"], row["reason_code"]) == ("denied", reason)


def test_a_node_key_claiming_another_node_is_refused_and_audited(dep: Deployment) -> None:
    node, key = _node_with_key(dep)
    resp = _decide(dep, key, "doc.read", "n-somebodyelse0000")
    assert (resp["decision"], resp["reason"]) == ("denied", "growth_node_binding_mismatch")
    assert _refusal_audited(dep, "growth_node_binding_mismatch")
    assert node != "n-somebodyelse0000"


def test_a_node_key_also_listed_in_decide_keys_is_still_bound_to_its_node(
    dep: Deployment, monkeypatch: pytest.MonkeyPatch
) -> None:
    """onedoor 0.16's start-up check allows a grown node's key in ONEDOOR_DECIDE_KEYS:
    a node's key decides, so the listing gives it no second role. It must not make it a
    general decide key either. The route reads the binding from the key itself, wherever
    the key was accepted, so a decide claiming another node is still refused."""
    node, key = _node_with_key(dep)
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", f"{ENV_DECIDE},{key}")
    restarted = TestClient(
        create_app(
            db_path=str(dep.db),
            policies=str(dep.db.parent / "policies.yaml"),
            key_store_db=str(dep.keys_db),
        )
    )
    resp = restarted.post(
        "/v1/decide",
        json={"action_type": "doc.read", "params": {}, "node_id": "n-somebodyelse0000"},
        headers=_h(key),
    ).json()
    assert (resp["decision"], resp["reason"]) == ("denied", "growth_node_binding_mismatch")
    assert _refusal_audited(dep, "growth_node_binding_mismatch")
    assert node != "n-somebodyelse0000"


def test_a_quarantined_node_may_only_read_within_its_privilege(dep: Deployment) -> None:
    node, key = _node_with_key(dep)
    assert not _decide(dep, key, "doc.read", node)["reason"].startswith("growth_")
    resp = _decide(dep, key, "chunk.write", node)
    assert resp["reason"] == "growth_node_quarantined"
    assert _refusal_audited(dep, "growth_node_quarantined")


def test_a_node_promoted_between_two_decides(dep: Deployment) -> None:
    node, key = _node_with_key(dep)
    assert _decide(dep, key, "chunk.write", node)["reason"] == "growth_node_quarantined"
    _promote(dep, node)
    assert not _decide(dep, key, "chunk.write", node)["reason"].startswith("growth_")


def test_a_live_node_acts_only_within_its_privilege(dep: Deployment) -> None:
    node, key = _node_with_key(dep)
    _promote(dep, node)
    assert _decide(dep, key, "vector.write", node)["reason"] == "growth_privilege_exceeded"
    assert _decide(dep, key, "unmapped.action", node)["reason"] == "growth_privilege_exceeded"


def test_a_reversed_node_does_nothing(dep: Deployment) -> None:
    node, key = _node_with_key(dep)
    dep.conn.execute("SELECT 1")  # the node exists
    workflow = admin.load_workflow(dep.conn, "ingest")
    inputs = record.Inputs.from_replay_inputs(workflow.replay_inputs)
    state = record.replay(record.events(dep.conn, "ingest"), inputs)
    assert isinstance(state, checker.Replay)
    position, chain = record.tip(dep.conn, "ingest")
    event = admin._event(
        state=state,
        chain=chain,
        event_id=admin.event_id_for("ingest", position),
        kind="reverse",
        rule_id="R-remove",
        rule=workflow.rules["R-remove"],
        ratifier="principal:console:test:p1",
        policy_version="v",
        payload={"node_id": node, "prior_status": "quarantine"},
    )
    record.append(dep.conn, "ingest", event, inputs)
    assert _decide(dep, key, "doc.read", node)["reason"] == "growth_node_reversed"
    assert dep.conn.execute("SELECT 1 FROM growth_node_keys WHERE node_id=?", (node,)).fetchone()


def test_the_kill_switch_while_stopped_blocks_a_grown_node(dep: Deployment) -> None:
    node, key = _node_with_key(dep)
    killswitch.set_engaged(dep.conn, True)
    assert not _decide(dep, key, "doc.read", node)["reason"].startswith("growth_"), (
        "outside a stop the ordinary kill switch applies, and a read is exempt from it"
    )
    dep.set_state("stopped")
    assert _decide(dep, key, "doc.read", node)["reason"] == "growth_node_blocked"


def test_ingest_with_tools_as_privileges_cannot_run_in_shadow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By design: under tools-are-privileges the ingest policy's grown chunker gets an empty
    ceiling, so even a tier-0 read from a quarantined grown chunker is refused."""
    dep = Deployment(tmp_path, monkeypatch, tools_are_privileges=True)
    first = dep.grow(
        payload={"node_type": "chunker.grown", "parent": "root", "privilege": []}
    ).json()
    dep.console_holds_everything()
    got = dep.get(first["event_id"]).json()
    assert got["state"] == "permitted"
    resp = _decide(dep, got["node_key"], "doc.read", got["node_id"])
    assert resp["reason"] == "growth_privilege_exceeded"


def test_the_record_still_replays_after_all_of_this(dep: Deployment) -> None:
    _node_with_key(dep)
    dep.grow(escalate="confirm", payload={**_spawn()["payload"], **REQUEST})
    fixture, catalogue = admin.export(dep.conn, "ingest")
    assert checker.replay(fixture, catalogue)["outcome"] == "ok"
    assert json.dumps(fixture)  # exportable as is
    shutil.rmtree(dep.db.parent / "nothing", ignore_errors=True)


# --- a node key on /v1/report (interface 0.3 §5) ----------------------------------------
# "A node key may report on /v1/report the outcome of an intent it was permitted, and
# nothing else; the report writes nothing to the growth record."


def _reverse(dep: Deployment, node: str, prior_status: str = "quarantine") -> None:
    """Reverse a node directly in the record, standing in for a console answer."""
    workflow = admin.load_workflow(dep.conn, "ingest")
    inputs = record.Inputs.from_replay_inputs(workflow.replay_inputs)
    state = record.replay(record.events(dep.conn, "ingest"), inputs)
    assert isinstance(state, checker.Replay)
    position, chain = record.tip(dep.conn, "ingest")
    event = admin._event(
        state=state,
        chain=chain,
        event_id=admin.event_id_for("ingest", position),
        kind="reverse",
        rule_id="R-remove",
        rule=workflow.rules["R-remove"],
        ratifier="principal:console:test:p1",
        policy_version="v",
        payload={"node_id": node, "prior_status": prior_status},
    )
    record.append(dep.conn, "ingest", event, inputs)


def _report(dep: Deployment, key: str, intent: int) -> Any:
    return dep.client.post(
        "/v1/report", json={"intent_audit_id": intent, "outcome": "success"}, headers=_h(key)
    )


def _permitted_write(dep: Deployment, key: str | None, node: str | None) -> int:
    """A permit awaiting its report: a tier-1 write. (A tier-0 read is run at once, as
    `executed`, and leaves nothing pending to report on.)"""
    reply = _decide(dep, key or dep.govern, "chunk.write", node)
    assert reply.get("decision") == "permitted", reply
    assert isinstance(reply.get("intent_audit_id"), int), reply
    return int(reply["intent_audit_id"])


def _live_node_with_key(dep: Deployment) -> tuple[str, str]:
    node, key = _node_with_key(dep)
    _promote(dep, node)
    return node, key


def test_a_node_key_reports_the_outcome_of_its_own_permitted_intent(dep: Deployment) -> None:
    node, key = _live_node_with_key(dep)
    intent = _permitted_write(dep, key, node)
    assert _report(dep, key, intent).status_code == 200


def test_a_report_on_a_nodes_intent_from_any_other_key_is_refused(dep: Deployment) -> None:
    node, key = _live_node_with_key(dep)
    _other_node, other_key = _live_node_with_key(dep)
    intent = _permitted_write(dep, key, node)
    for stranger in (other_key, dep.govern):
        refused = _report(dep, stranger, intent)
        assert refused.status_code == 404, refused.text
    assert _report(dep, key, intent).status_code == 200, "still open for its own key"


def test_an_accepted_report_writes_nothing_to_the_growth_record(dep: Deployment) -> None:
    node, key = _live_node_with_key(dep)
    intent = _permitted_write(dep, key, node)
    before = dep.events()
    assert _report(dep, key, intent).status_code == 200
    assert dep.events() == before


def test_a_node_reversed_after_its_permit_still_reports_that_intent_and_nothing_else(
    dep: Deployment,
) -> None:
    node, key = _live_node_with_key(dep)
    intent = _permitted_write(dep, key, node)
    others = _permitted_write(dep, None, None)
    _reverse(dep, node, prior_status="live")
    assert _decide(dep, key, "chunk.write", node)["reason"] == "growth_node_reversed"
    assert _report(dep, key, others).status_code == 404
    assert _report(dep, key, intent).status_code == 200
