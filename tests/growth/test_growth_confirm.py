"""Confirm-tier requests (S6), against interface 0.2 §4-§8 and a stand-in that follows the
console's growth API 0.1.3 and its errata (`console_standin.py`)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from onedoor.growth import admin, answers, checker, gate, record, sync
from onedoor.growth.console import ConsoleClient
from onedoor.guardrail import policy_loader
from onedoor.store.db import Database
from tests.growth.console_standin import StandIn

POLICIES = Path(__file__).resolve().parent / "policy_format" / "policies"
RULE = {"version": "1", "production": "p", "composition_check": "C0"}
TOKEN = "console-token-for-tests-only"
SECRET = b"fingerprint-secret"
REQUEST = {"request": "grow:pdf", "request_grounds": "handbook-2", "evidence": {"class": "pdf"}}


@pytest.fixture
def standin() -> Iterator[StandIn]:
    s = StandIn()
    yield s
    s.stop()


class Setup:
    def __init__(self, folder: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ONEDOOR_TEST_CONSOLE_TOKEN", TOKEN)
        shutil_copy(POLICIES / "ingest-growth.yaml", folder / "ingest-growth.yaml")
        tiers = {
            "R-install": "confirm",
            "R-grow": "confirm",
            "R-promote": "confirm",
            "R-remove": "auto",
            "R-requalify": "auto",
        }
        doc = {
            "policies": [],
            "growth": {
                "ingest": {
                    "oneloop_policy": "ingest-growth.yaml",
                    "tools_are_privileges": False,
                    "instruments": {
                        "parse_error_rate": ["ops-metrics"],
                        "exam_pass_rate": ["ops-metrics"],
                        "operator.install": ["operator"],
                    },
                    "rules": {r: {**RULE, "tier": t} for r, t in tiers.items()},
                    "requesters": ["ingest-govern", "other-service"],
                    "capabilities": {"doc.read": "read"},
                    "console": {"url": standin.url, "token_env": "ONEDOOR_TEST_CONSOLE_TOKEN"},
                }
            },
        }
        (folder / "policies.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
        db = Database(str(folder / "svc.db"))
        db.init()
        self.conn = db.connect()
        policy_loader.load_file(self.conn, folder / "policies.yaml")
        self.folder = folder
        self.standin = standin
        self.config = admin.load_workflow(self.conn, "ingest")
        standin.register("ingest", TOKEN, self.config.replay_inputs)
        self.client = ConsoleClient("ingest", self.config.console)
        version = policy_loader.current_version(self.conn) or "v"
        admin.install(
            self.conn, "ingest", admin_username="alice", secret=SECRET, policy_version=version
        )

    def with_store(self, fn: Any) -> Any:
        return fn(self.conn)

    def round(self) -> None:
        """What the service's worker does each round."""
        sync.sync("ingest", self.client, self.with_store)
        answers.poll(self.config, self.client, self.with_store)
        sync.sync("ingest", self.client, self.with_store)

    def decide(self, body: dict[str, Any], requester: str = "ingest-govern") -> gate.Decided:
        return gate.decide(
            self.conn,
            self.config,
            requester=requester,
            body=body,
            policy_version=policy_loader.current_version(self.conn) or "v",
            kill_switch=False,
        )

    def reply(self, request_id: str) -> dict[str, Any]:
        found = gate.find(self.conn, "ingest", request_id)
        assert found is not None
        return gate.answer(self.conn, "ingest", found[0], found[1])

    def state(self) -> str:
        row = self.conn.execute(
            "SELECT state FROM growth_workflow_state WHERE workflow='ingest'"
        ).fetchone()
        return "normal" if row is None else str(row["state"])


def shutil_copy(src: Path, dst: Path) -> None:
    dst.write_bytes(src.read_bytes())


def _spawn() -> dict[str, Any]:
    return {
        "kind": "spawn",
        "rule": {"id": "R-grow"},
        "condition": {"instrument": "parse_error_rate.pdf", "value": "gt:0.1", "window": "b1"},
        "payload": {
            "node_type": "chunker.grown",
            "parent": "root",
            "privilege": ["read"],
            "specialises": "pdf",
            **REQUEST,
        },
    }


def _promote(node: str) -> dict[str, Any]:
    return {
        "kind": "promote",
        "rule": {"id": "R-promote"},
        "condition": {
            "instrument": "parse_error_rate.pdf",
            "value": "lt:0.05",
            "window": "shadow-3",
        },
        "payload": {
            "node_id": node,
            "prior_status": "quarantine",
            "ledger_ref": "ledger:7",
            **{**REQUEST, "request": "promote:pdf"},
        },
    }


@pytest.fixture
def s(tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch) -> Setup:
    return Setup(tmp_path, standin, monkeypatch)


def _grown_node(s: Setup) -> tuple[str, str]:
    """A confirm-tier spawn a person said yes to: (the answer's node id, its request id)."""
    request_id = s.decide(_spawn()).event["event_id"]
    s.round()
    s.standin.say_yes("ingest", request_id)
    s.round()
    reply = s.reply(request_id)
    assert reply["state"] == "permitted", reply
    return reply["node_id"], request_id


# --- the yes path ------------------------------------------------------------------------------


def test_a_yes_writes_the_permit_with_the_consoles_whole_ratifier(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    assert s.reply(request_id) == {"state": "waiting", "request_id": request_id}
    s.round()
    s.standin.say_yes("ingest", request_id, pseudonym="p-7")
    s.round()
    answer = record.events(s.conn, "ingest")[-1]
    assert answer["payload"]["answers"] == request_id
    assert answer["approval"]["ratifier"] == "principal:console:standin:p-7"
    assert (answer["approval"]["tier"], answer["approval"]["verdict"]) == ("confirm", "permit")
    assert answer["event_id"] != request_id
    assert answer["payload"]["node_id"] == checker.node_id_for(answer["event_id"])
    assert s.state() == "normal", "the console took the answer"
    reply = s.reply(request_id)
    assert reply["state"] == "permitted" and "node_key" in reply
    later = s.reply(request_id)
    assert later["node_key_issued"] is True and "node_key" not in later


def test_an_answer_with_the_bare_pseudonym_is_refused_by_the_console(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    s.round()
    s.standin.say_yes("ingest", request_id, pseudonym="p-7")
    found = gate.find(s.conn, "ingest", request_id)
    assert found is not None
    answers.write_answer(s.conn, s.config, found[0], "p-7")  # the bare pseudonym (errata E4)
    sync.sync("ingest", s.client, s.with_store)
    assert s.state() == "stopped"
    row = s.conn.execute("SELECT stopped_reason FROM growth_workflow_state").fetchone()
    assert "refused_from_copy" in row["stopped_reason"]


def test_answers_are_written_in_the_consoles_order(s: Setup) -> None:
    first = s.decide(_spawn()).event["event_id"]
    second = s.decide(_spawn()).event["event_id"]
    s.round()
    s.standin.say_yes("ingest", second, pseudonym="p-2")  # order 1
    s.standin.say_yes("ingest", first, pseudonym="p-1")  # order 2
    s.round()
    answered = [
        e["payload"]["answers"]
        for e in record.events(s.conn, "ingest")
        if "answers" in e["payload"]
    ]
    assert answered == [second, first]


# --- promote then route (§6) ---------------------------------------------------------------------


def test_a_promote_yes_writes_the_promote_and_its_route(s: Setup) -> None:
    node, _ = _grown_node(s)
    request_id = s.decide(_promote(node)).event["event_id"]
    s.round()
    s.standin.say_yes("ingest", request_id)
    s.round()
    promote, route = record.events(s.conn, "ingest")[-2:]
    assert (promote["kind"], route["kind"]) == ("promote", "route")
    assert promote["payload"]["answers"] == route["payload"]["answers"] == request_id
    assert (route["payload"]["from"], route["payload"]["to"]) == ("root", node)
    assert route["approval"] == promote["approval"] and route["rule"] == promote["rule"]
    assert s.state() == "normal", "the console took both answers (errata E1)"
    reply = s.reply(request_id)
    assert reply["state"] == "permitted"
    assert [e["kind"] for e in reply["events"]] == ["promote", "route"]


def test_a_route_that_fails_its_checks_is_denied_and_the_node_stays_promoted(
    s: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    node, _ = _grown_node(s)
    request_id = s.decide(_promote(node)).event["event_id"]
    s.round()
    s.standin.say_yes("ingest", request_id)
    real = checker.first_refusal

    def route_fails(event: dict[str, Any], *args: Any) -> str | None:
        if event["kind"] == "route" and event["payload"]["to"] == node:
            return "route_to_non_live"
        return real(event, *args)

    monkeypatch.setattr(checker, "first_refusal", route_fails)
    s.round()
    promote, route = record.events(s.conn, "ingest")[-2:]
    assert promote["approval"]["verdict"] == "permit"
    assert (route["approval"]["verdict"], route["payload"]["refusal_reason"]) == (
        "deny",
        "route_to_non_live",
    )
    assert route["payload"]["answers"] == request_id
    status = s.conn.execute("SELECT status FROM growth_nodes WHERE node_id=?", (node,)).fetchone()
    assert status["status"] == "live"
    assert not s.conn.execute(
        "SELECT 1 FROM growth_edges WHERE kind='route' AND to_node=?", (node,)
    ).fetchone()
    assert [e["kind"] for e in s.reply(request_id)["events"]] == ["promote", "route"]


# --- a changed graph, no, withdrawn, not written -------------------------------------------------


def test_a_graph_changed_between_propose_and_yes_is_a_deny_with_the_formats_code(s: Setup) -> None:
    node, _ = _grown_node(s)
    request_id = s.decide(_promote(node)).event["event_id"]
    s.round()
    reverse = {
        "kind": "reverse",
        "rule": {"id": "R-remove"},
        "condition": {"instrument": "parse_error_rate.pdf", "value": "gt:0.25", "window": "b9"},
        "payload": {"node_id": node, "prior_status": "quarantine"},
    }
    s.decide(reverse)  # automatic: the node is reversed before anyone says yes
    s.standin.say_yes("ingest", request_id)
    s.round()
    reply = s.reply(request_id)
    assert (reply["state"], reply.get("code")) == ("denied", "prior_status_mismatch")


def test_a_no_writes_nothing_and_reads_closed(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    s.round()
    before = len(record.events(s.conn, "ingest"))
    s.standin.say_no("ingest", request_id)
    s.round()
    assert len(record.events(s.conn, "ingest")) == before
    assert s.reply(request_id) == {
        "state": "closed",
        "request_id": request_id,
        "console_state": "no",
    }


# --- answers the contract does not list, and `unknown` ------------------------------------------


def test_an_unlisted_status_writes_nothing_and_stops_nothing(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    s.round()
    s.standin.workflows["ingest"].requests[request_id]["state"] = "pending-review"
    before = len(record.events(s.conn, "ingest"))
    s.round()
    assert len(record.events(s.conn, "ingest")) == before
    assert s.reply(request_id) == {"state": "waiting_for_console", "request_id": request_id}
    assert s.state() == "normal"


def test_unknown_within_the_anchor_stops_the_workflow(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    s.round()
    del s.standin.workflows["ingest"].requests[request_id]
    s.round()
    assert s.state() == "stopped"
    with pytest.raises(gate.GrowthRefused) as refused:
        s.decide(_spawn())
    assert (refused.value.status, refused.value.reason) == (409, "growth_stopped")


def test_a_request_outside_the_anchor_is_not_asked_about(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    answers.poll(s.config, s.client, s.with_store)  # not uploaded yet
    assert ("GET", "request") not in s.standin.calls
    assert s.reply(request_id)["state"] == "waiting"


_ABSENT = object()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("request", _ABSENT, id="request-missing"),
        pytest.param("request_grounds", _ABSENT, id="grounds-missing"),
        pytest.param("evidence", _ABSENT, id="evidence-missing"),
        pytest.param("evidence", {}, id="evidence-empty"),
        pytest.param("evidence", "handbook-2", id="evidence-a-string"),
        pytest.param("evidence", ["handbook-2"], id="evidence-a-list"),
    ],
)
def test_a_confirm_request_without_its_request_fields_is_refused(
    s: Setup, monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    """A confirm-tier propose carries the request, its grounds and a non-empty evidence
    object, since the person at the console decides from them; without any of them it is
    refused 400 bad_request and nothing is written."""
    svc = Service(s, monkeypatch)
    body = _spawn()
    if value is _ABSENT:
        del body["payload"][field]
    else:
        body["payload"][field] = value
    before = len(record.events(s.conn, "ingest"))
    resp = svc.client.post("/v1/growth/ingest/decide", json=body, headers=svc.h(svc.govern))
    assert (resp.status_code, resp.json()) == (400, {"reason": "bad_request"})
    assert len(record.events(s.conn, "ingest")) == before


# --- the graph (§7) -------------------------------------------------------------------------------


def test_the_graph_names_installed_nodes_and_open_requests(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    view = gate.graph_view(s.conn, "ingest")
    assert sorted(n["installed"] for n in view["nodes"]) == ["chunker-generic", "embedder"]
    assert view["open_requests"] == [
        {
            "request_id": request_id,
            "kind": "spawn",
            "node_id": checker.node_id_for(request_id),
            "request": "grow:pdf",
            "request_grounds": "handbook-2",
        }
    ]
    assert view["state"] == "normal"


def test_a_grown_node_shows_the_class_it_specialises(s: Setup) -> None:
    node, _ = _grown_node(s)
    nodes = {n["node_id"]: n for n in gate.graph_view(s.conn, "ingest")["nodes"]}
    assert nodes[node]["specialises"] == "pdf" and "installed" not in nodes[node]


# --- node keys (§5) --------------------------------------------------------------------------------


def test_a_lost_node_key_response_leaves_no_usable_key_and_no_second_one(s: Setup) -> None:
    """The key is created when the first permitted response is built; if that response never
    reaches the caller, the key is gone: a restart finds only its hash, reads say it was
    issued, and no key for that node works. Interface 0.2 §5: reverse the node and grow
    it again."""
    request_id = s.decide(_spawn()).event["event_id"]
    s.round()
    s.standin.say_yes("ingest", request_id)
    s.round()
    lost = s.reply(request_id)  # built, then "never sent"
    node = lost["node_id"]
    s.conn.close()
    conn = Database(str(s.folder / "svc.db")).connect()
    stored = conn.execute(
        "SELECT key_sha256 FROM growth_node_keys WHERE node_id=?", (node,)
    ).fetchall()
    assert len(stored) == 1
    found = gate.find(conn, "ingest", request_id)
    assert found is not None
    again = gate.answer(conn, "ingest", found[0], found[1])
    assert again.get("node_key_issued") is True and "node_key" not in again
    assert (
        len(conn.execute("SELECT 1 FROM growth_node_keys WHERE node_id=?", (node,)).fetchall()) == 1
    )
    for guess in ("", "n-key", node, "a" * 43, json.dumps(again)):
        assert gate.binding_for(conn, guess) is None
    assert lost["node_key"].encode() not in (s.folder / "svc.db").read_bytes()


def test_a_crash_creating_a_named_key_leaves_the_audit_row_and_no_key_or_name(
    tmp_path: Path,
) -> None:
    from onedoor.service.key_store import KeyStore
    from onedoor.service.key_store import open_store as open_key_store
    from onedoor.studio.store import open_store
    from onedoor.ui import key_admin

    studio = open_store(tmp_path / "studio.db")
    real = KeyStore(open_key_store(str(tmp_path / "k.db")), secret=b"s")

    class Crashing:
        new_raw_key = staticmethod(KeyStore.new_raw_key)

        def fingerprint(self, raw_key: str) -> str:
            return real.fingerprint(raw_key)

        def insert_new_key(self, **_kw: object) -> object:
            raise RuntimeError("simulated crash between the audit write and the key write")

    with pytest.raises(RuntimeError, match="simulated crash"):
        key_admin.create_key(
            audit_conn=studio,
            key_store=Crashing(),  # type: ignore[arg-type]
            role="decide",
            label="lbl",
            actor="alice",
            principal="svc-a",
        )
    events = [r["event"] for r in studio.execute("SELECT event FROM account_audit")]
    assert len(events) == 1 and "named svc-a" in events[0] and "fingerprint key-hmac:" in events[0]
    assert real.list_all() == []
    assert (
        real._conn.execute("SELECT count(*) FROM service_keys WHERE principal='svc-a'").fetchone()[
            0
        ]
        == 0
    )


# --- the service routes: withdraw and graph ----------------------------------------------------------

GROWTH_WORKER = "onedoor-growth-sync"


class _NotStarted:
    def start(self) -> None:
        return None


def without_the_growth_worker(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Keep the service's growth worker thread from starting, for tests that run its rounds
    themselves (`Setup.round`). `create_app` starts the worker, which runs one round at once
    and only then sleeps `ONEDOOR_GROWTH_SYNC_SECONDS`, so 3600 alone leaves that first
    round racing the test: on a loaded machine it can come after a test has set a console
    fault, meet the fault meant for the test's own request, and stop the workflow first.
    `ONEDOOR_GROWTH_SYNC_SECONDS=0` is no answer, since it turns the inline upload off too.

    Only `onedoor.service.app`'s own `threading` name is replaced, and only the thread
    named `GROWTH_WORKER` is held back; every other thread starts as usual. Returns the
    names held back, so a caller can check the worker really was the one asked for."""
    import threading
    import types

    from onedoor.service import app as app_module

    held: list[str] = []
    real_thread = threading.Thread

    def thread(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("name") == GROWTH_WORKER:
            held.append(GROWTH_WORKER)
            return _NotStarted()
        return real_thread(*args, **kwargs)

    shim = types.SimpleNamespace(Lock=threading.Lock, Event=threading.Event, Thread=thread)
    monkeypatch.setattr(app_module, "threading", shim)
    return held


class Service:
    def __init__(self, s: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
        from fastapi.testclient import TestClient

        from onedoor.service import keys as key_fingerprint
        from onedoor.service.app import create_app
        from onedoor.service.key_store import KeyStore
        from onedoor.service.key_store import open_store as open_key_store

        monkeypatch.setenv("ONEDOOR_GROWTH_SYNC_SECONDS", "3600")  # the inline upload only
        monkeypatch.delenv("ONEDOOR_DECIDE_KEYS", raising=False)
        held = without_the_growth_worker(monkeypatch)
        keys_db = s.folder / "keys.db"
        self.client = TestClient(
            create_app(
                db_path=str(s.folder / "svc.db"),
                policies=str(s.folder / "policies.yaml"),
                key_store_db=str(keys_db),
            )
        )
        assert held == [GROWTH_WORKER], held
        store = KeyStore(
            open_key_store(str(keys_db)), secret=key_fingerprint.load_secret(str(keys_db))
        )
        self.govern = store.insert_new_key(role="decide", label="g", principal="ingest-govern")[1]
        self.other = store.insert_new_key(role="decide", label="o", principal="other-service")[1]
        self.unlisted = store.insert_new_key(role="decide", label="u", principal="not-listed")[1]

    def h(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def ask(self, body: dict[str, Any]) -> dict[str, Any]:
        reply = self.client.post("/v1/growth/ingest/decide", json=body, headers=self.h(self.govern))
        assert reply.status_code == 200, reply.text
        return dict(reply.json())

    def withdraw(self, request_id: str, key: str) -> Any:
        return self.client.post(
            f"/v1/growth/ingest/requests/{request_id}/withdraw",
            json={"reason": "its grounds changed"},
            headers=self.h(key),
        )


def test_the_service_under_test_runs_no_growth_worker_of_its_own(
    s: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tests run the worker's rounds themselves (`Setup.round`); a worker thread of the
    service's own would race them (see `without_the_growth_worker`). The service did ask
    for one, so the growth wiring is still live; it was held back, and no thread of that
    name was started (threads an earlier test's own service left asleep are not counted)."""
    import threading

    before = set(threading.enumerate())
    svc = Service(s, monkeypatch)
    assert svc.ask(_spawn())["state"] == "waiting"
    started = [t.name for t in threading.enumerate() if t not in before]
    assert GROWTH_WORKER not in started, started


def test_withdrawing_reads_closed_withdrawn_and_only_the_requester_may(
    s: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = Service(s, monkeypatch)
    request_id = svc.ask(_spawn())["request_id"]
    refused = svc.withdraw(request_id, svc.other)
    assert (refused.status_code, refused.json()) == (403, {"reason": "workflow_not_allowed"})
    done = svc.withdraw(request_id, svc.govern)
    assert done.json() == {
        "state": "closed",
        "request_id": request_id,
        "console_state": "withdrawn",
    }


def test_a_named_key_not_among_the_requesters_is_refused_on_get_withdraw_and_graph(
    s: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interface 0.2 §3 and §4: a key not in the workflow's requesters gets 403
    workflow_not_allowed on every growth route, and changes nothing. GET and the graph
    carry the check on their own; withdraw is also refused by its requester-only rule."""
    svc = Service(s, monkeypatch)
    request_id = svc.ask(_spawn())["request_id"]
    path = f"/v1/growth/ingest/requests/{request_id}"
    for resp in (
        svc.client.get(path, headers=svc.h(svc.unlisted)),
        svc.withdraw(request_id, svc.unlisted),
        svc.client.get("/v1/growth/ingest/graph", headers=svc.h(svc.unlisted)),
    ):
        assert (resp.status_code, resp.json()) == (403, {"reason": "workflow_not_allowed"})
    assert svc.client.get(path, headers=svc.h(svc.govern)).json()["state"] == "waiting"


def test_a_yes_then_a_close_reads_closed_not_written(
    s: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = Service(s, monkeypatch)
    request_id = svc.ask(_spawn())["request_id"]
    s.standin.say_yes("ingest", request_id)
    done = svc.withdraw(request_id, svc.govern)
    assert done.json() == {
        "state": "closed",
        "request_id": request_id,
        "console_state": "not_written",
    }


def test_the_graph_route_and_a_node_key_on_it(s: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = Service(s, monkeypatch)
    view = svc.client.get("/v1/growth/ingest/graph", headers=svc.h(svc.govern)).json()
    assert sorted(n.get("installed") for n in view["nodes"]) == ["chunker-generic", "embedder"]
    request_id = svc.ask(_spawn())["request_id"]
    s.standin.say_yes("ingest", request_id)
    conn2 = Database(str(s.folder / "svc.db")).connect()
    config = admin.load_workflow(conn2, "ingest")
    client = ConsoleClient("ingest", config.console)

    def with_store(fn: Any) -> Any:
        return fn(conn2)

    sync.sync("ingest", client, with_store)
    answers.poll(config, client, with_store)
    sync.sync("ingest", client, with_store)
    got = svc.client.get(
        f"/v1/growth/ingest/requests/{request_id}", headers=svc.h(svc.govern)
    ).json()
    assert got["state"] == "permitted"
    node_key = got["node_key"]
    for path in ("/v1/growth/ingest/graph", f"/v1/growth/ingest/requests/{request_id}"):
        resp = svc.client.get(path, headers=svc.h(node_key))
        assert (resp.status_code, resp.json()) == (403, {"reason": "node_key_not_allowed"})
    resp = svc.withdraw(request_id, node_key)
    assert (resp.status_code, resp.json()) == (403, {"reason": "node_key_not_allowed"})
    _ = sqlite3
