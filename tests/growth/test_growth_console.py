"""The console client and the workflow's state towards the console (S5), against a stand-in
that follows the console's growth API 0.1.3 and its errata (`console_standin.py`)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from onedoor.growth import admin, checker, console, gate, record, sync
from onedoor.growth.console import ConsoleClient, ConsoleConfig, ConsoleConfigError
from onedoor.guardrail import policy_loader
from onedoor.store.db import Database
from tests.growth.console_standin import Fault, StandIn

POLICIES = Path(__file__).resolve().parent / "policy_format" / "policies"
RULE = {"version": "1", "production": "p", "composition_check": "C0"}
TOKEN = "console-token-for-tests-only"
SECRET = b"fingerprint-secret"


@pytest.fixture
def standin() -> Iterator[StandIn]:
    s = StandIn()
    yield s
    s.stop()


def _boot(folder: Path, url: str) -> sqlite3.Connection:
    text = (POLICIES / "ingest-growth.yaml").read_text(encoding="utf-8")
    text = text.replace(
        "approval: {grow: person, promote: person}", "approval: {grow: auto, promote: person}"
    )
    (folder / "ingest-growth.yaml").write_text(text, encoding="utf-8")
    tiers = {
        "R-install": "confirm",
        "R-grow": "auto",
        "R-promote": "confirm",
        "R-remove": "shadow",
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
                "requesters": ["ingest-govern"],
                "capabilities": {"doc.read": "read"},
                "console": {"url": url, "token_env": "ONEDOOR_TEST_CONSOLE_TOKEN"},
            }
        },
    }
    (folder / "policies.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    db = Database(str(folder / "svc.db"))
    db.init()
    conn = db.connect()
    policy_loader.load_file(conn, folder / "policies.yaml")
    return conn


class Setup:
    def __init__(
        self,
        folder: Path,
        standin: StandIn,
        monkeypatch: pytest.MonkeyPatch,
        url: str | None = None,
    ) -> None:
        monkeypatch.setenv("ONEDOOR_TEST_CONSOLE_TOKEN", TOKEN)
        self.standin = standin
        self.conn = _boot(folder, url or standin.url)
        self.folder = folder
        self.config = admin.load_workflow(self.conn, "ingest")
        if "ingest" not in standin.workflows:  # a second deployment keeps the held copy
            standin.register("ingest", TOKEN, self.config.replay_inputs)
        self.client = ConsoleClient("ingest", self.config.console)

    def install(self) -> None:
        version = policy_loader.current_version(self.conn) or "v"
        admin.install(
            self.conn, "ingest", admin_username="alice", secret=SECRET, policy_version=version
        )

    def with_store(self, fn: Any) -> Any:
        return fn(self.conn)

    def sync(self) -> str:
        return sync.sync("ingest", self.client, self.with_store)

    def state(self) -> sqlite3.Row:
        row = self.conn.execute(
            "SELECT * FROM growth_workflow_state WHERE workflow='ingest'"
        ).fetchone()
        assert row is not None
        return row

    def decide(self, body: dict[str, Any]) -> gate.Decided:
        return gate.decide(
            self.conn,
            self.config,
            requester="ingest-govern",
            body=body,
            policy_version=policy_loader.current_version(self.conn) or "v",
            kill_switch=False,
        )


def _spawn() -> dict[str, Any]:
    return {
        "kind": "spawn",
        "rule": {"id": "R-grow"},
        "condition": {"instrument": "parse_error_rate.pdf", "value": "gt:0.1", "window": "b1"},
        "payload": {"node_type": "chunker.grown", "parent": "root", "privilege": ["read"]},
    }


def _reverse(node: str, prior: str) -> dict[str, Any]:
    return {
        "kind": "reverse",
        "rule": {"id": "R-remove"},
        "condition": {"instrument": "parse_error_rate.pdf", "value": "gt:0.25", "window": "b2"},
        "payload": {"node_id": node, "prior_status": prior},
    }


@pytest.fixture
def setup(tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch) -> Setup:
    return Setup(tmp_path, standin, monkeypatch)


# --- uploading -------------------------------------------------------------------------------


def test_the_record_is_uploaded_and_the_anchor_kept(setup: Setup) -> None:
    setup.install()
    assert setup.sync() == "normal"
    state = setup.state()
    assert state["anchor_events"] == 6
    assert setup.standin.workflows["ingest"].events == record.events(setup.conn, "ingest")
    assert setup.sync() == "normal", "a second round sends nothing new and agrees"


def test_a_permit_is_reported_acting_once_the_console_holds_it(setup: Setup) -> None:
    setup.install()
    decided = setup.decide(_spawn())
    assert (
        gate.answer(setup.conn, "ingest", decided.event, decided.position)["state"]
        == "waiting_for_console"
    )
    setup.sync()
    reply = gate.answer(setup.conn, "ingest", decided.event, decided.position)
    assert reply["state"] == "permitted" and "node_key" in reply


def test_more_than_a_hundred_events_go_up_in_parts(setup: Setup) -> None:
    setup.install()
    node = record.events(setup.conn, "ingest")[0]["payload"]["node_id"]
    for _ in range(150):
        setup.decide(_reverse(node, "live"))  # shadow tier: a propose each, nothing changes
    assert setup.sync() == "normal"
    sends = [c for c in setup.standin.calls if c == ("POST", "events")]
    assert len(sends) == 2
    assert setup.state()["anchor_events"] == 156


def test_parts_split_at_a_hundred_events_and_carry_their_own_anchor() -> None:
    events = [{"event_id": f"e{i}", "approval": {}, "pad": "x"} for i in range(250)]
    split = console.parts(None, events, lambda e: "d-" + e["event_id"])
    assert [len(p) for _a, p in split] == [100, 100, 50]
    assert [a["events"] for a, _p in split] == [100, 200, 250]
    assert split[1][0]["last_event_id"] == "e199" and split[1][0]["chain"] == "d-e199"


def test_parts_split_under_two_mebibytes() -> None:
    big = "y" * (600 * 1024)
    events = [{"event_id": f"e{i}", "blob": big} for i in range(5)]
    split = console.parts(None, events, lambda e: e["event_id"])
    assert all(
        len(json.dumps({"anchor": a, "events": p}).encode()) < console.MAX_BYTES for a, p in split
    )
    assert sum(len(p) for _a, p in split) == 5


# --- refusals and faults ---------------------------------------------------------------------


def _held_by_another(standin: StandIn, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The console already holds a record of this workflow written by another admin, so its
    genesis differs from ours."""
    other = Setup(folder, standin, monkeypatch)
    version = policy_loader.current_version(other.conn) or "v"
    admin.install(other.conn, "ingest", admin_username="bob", secret=SECRET, policy_version=version)
    assert other.sync() == "normal"


def test_a_different_genesis_is_answered_409_and_stops_the_workflow(
    tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "other").mkdir()
    (tmp_path / "mine").mkdir()
    _held_by_another(standin, tmp_path / "other", monkeypatch)
    mine = Setup(tmp_path / "mine", standin, monkeypatch)
    mine.install()
    # The console misreads its copy as empty once, so onedoor sends from its own genesis.
    standin.faults["anchor"] = Fault(200, b'{"anchor": null}', "application/json", remaining=1)
    assert mine.sync() == "stopped"
    assert "different_genesis" in (mine.state()["stopped_reason"] or "")
    assert standin.workflows["ingest"].events[0] != record.events(mine.conn, "ingest")[0]


def test_an_anchor_that_is_not_a_prefix_of_our_record_stops_the_workflow(
    tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "other").mkdir()
    (tmp_path / "mine").mkdir()
    _held_by_another(standin, tmp_path / "other", monkeypatch)
    mine = Setup(tmp_path / "mine", standin, monkeypatch)
    mine.install()
    assert mine.sync() == "stopped"
    assert "prefix" in (mine.state()["stopped_reason"] or "")


@pytest.mark.parametrize(
    ("fault", "state"),
    [
        (Fault(303, b"See /login", "text/plain"), "stopped"),
        (Fault(301, b"", "text/plain"), "stopped"),
        (Fault(200, b"<html>not json</html>", "text/html"), "stopped"),
        (Fault(200, b'{"something": "else"}'), "stopped"),
        (Fault(401, b"Unauthorized", "text/plain"), "stopped"),
        (Fault(400, b'{"error": "bad_request"}'), "stopped"),
        (Fault(404, b'{"error": "unknown_workflow"}'), "stopped"),
        (Fault(413, b'{"error": "too_large"}'), "stopped"),
        (Fault(418, b"teapot", "text/plain"), "stopped"),
        (Fault(429, b"slow down", "text/plain"), "reduced"),
        (Fault(500, b"oops", "text/plain"), "reduced"),
        (Fault(503, b""), "reduced"),
    ],
)
def test_each_answer_maps_to_its_state(setup: Setup, fault: Fault, state: str) -> None:
    setup.install()
    setup.standin.faults["anchor"] = fault
    assert setup.sync() == state


def test_a_refusal_from_the_copy_stops_the_workflow(setup: Setup) -> None:
    setup.install()
    setup.standin.faults["events"] = Fault(
        409, b'{"error": "refused_from_copy", "event_id": "x", "reason": "r"}'
    )
    assert setup.sync() == "stopped"
    assert "refused_from_copy" in setup.state()["stopped_reason"]


def test_a_faulted_route_reads_the_whole_body_before_answering(
    standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stand-in reads a request's whole body before it answers, faults included, as a
    server must. Answering first and closing on the unread body made Windows reset the
    connection, and the client then read an outage where the stand-in had answered 409:
    the likely cause of one failure of the refusal test above in a full run. Twenty large
    uploads to a faulted route all get their 409."""
    monkeypatch.setenv("ONEDOOR_TEST_CONSOLE_TOKEN", TOKEN)
    client = ConsoleClient(
        "ingest", ConsoleConfig(url=standin.url, token_env="ONEDOOR_TEST_CONSOLE_TOKEN")
    )
    standin.faults["events"] = Fault(
        409, b'{"error": "refused_from_copy", "event_id": "x", "reason": "r"}'
    )
    anchor = {"events": 1, "last_event_id": "e", "chain": "c"}
    answers = [client.send(anchor, [{"event_id": "e", "pad": "x" * 1_000_000}]) for _ in range(20)]
    assert [(a.kind, a.status) for a in answers] == [("stopped", 409)] * 20


def test_a_timeout_is_reduced_mode(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    setup.install()
    monkeypatch.setattr(console, "TIMEOUT_SECONDS", 0.3)
    setup.standin.faults["anchor"] = Fault(200, b'{"anchor": null}', hang_seconds=1.5, remaining=1)
    assert setup.sync() == "reduced"


def test_no_connection_is_reduced_mode(
    tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = Setup(tmp_path, standin, monkeypatch, url="http://127.0.0.1:9")
    s.install()
    assert s.sync() == "reduced"


def test_a_certificate_that_does_not_verify_stops(
    tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    https_to_plain = standin.url.replace("http://", "https://")
    s = Setup(tmp_path, standin, monkeypatch, url=https_to_plain)
    s.install()
    assert s.sync() == "stopped"


# --- reduced mode, stopped, and start-up -----------------------------------------------------


def test_reduced_mode_shrinks_only_and_ends_when_the_console_answers(setup: Setup) -> None:
    setup.install()
    setup.sync()
    setup.standin.faults["anchor"] = Fault(503, b"", remaining=1)
    assert setup.sync() == "reduced"
    with pytest.raises(gate.GrowthRefused) as refused:
        setup.decide(_spawn())
    assert refused.value.reason == "growth_reduced_mode"
    node = record.events(setup.conn, "ingest")[0]["payload"]["node_id"]
    setup.decide(_reverse(node, "live"))
    assert setup.sync() == "normal"
    assert setup.state()["anchor_events"] == 7, "what was written meanwhile went up"


def test_a_stop_holds_until_an_admin_clears_it(setup: Setup) -> None:
    setup.install()
    setup.standin.faults["anchor"] = Fault(401, b"Unauthorized", "text/plain", remaining=1)
    assert setup.sync() == "stopped"
    assert setup.sync() == "stopped", "a stopped workflow stays stopped"
    node = record.events(setup.conn, "ingest")[0]["payload"]["node_id"]
    with pytest.raises(gate.GrowthRefused) as refused:
        setup.decide(_reverse(node, "live"))
    assert refused.value.reason == "growth_stopped"
    written = admin.clear_stop(
        setup.conn,
        "ingest",
        admin_username="alice",
        secret=SECRET,
        policy_version="v",
        kill_switch=False,
    )
    assert written == []
    assert setup.sync() == "normal"
    log = [
        (r["command"], r["outcome"]) for r in setup.conn.execute("SELECT * FROM growth_admin_log")
    ]
    assert ("clear-stop", "written") in log


def test_clearing_is_refused_when_not_stopped(setup: Setup) -> None:
    setup.install()
    setup.sync()
    with pytest.raises(admin.GrowthAdminError):
        admin.clear_stop(
            setup.conn,
            "ingest",
            admin_username="a",
            secret=SECRET,
            policy_version="v",
            kill_switch=False,
        )


def test_clearing_under_the_kill_switch_quarantines_the_live_grown_nodes(setup: Setup) -> None:
    setup.install()
    setup.sync()
    decided = setup.decide(_spawn())
    grown = decided.event["payload"]["node_id"]
    inputs = record.Inputs.from_replay_inputs(setup.config.replay_inputs)
    state = record.replay(record.events(setup.conn, "ingest"), inputs)
    assert isinstance(state, checker.Replay)
    position, chain = record.tip(setup.conn, "ingest")
    promote = admin._event(
        state=state,
        chain=chain,
        event_id=admin.event_id_for("ingest", position),
        kind="promote",
        rule_id="R-promote",
        rule=setup.config.rules["R-promote"],
        ratifier="principal:console:s:p",
        policy_version="v",
        payload={"node_id": grown, "prior_status": "quarantine", "ledger_ref": "l"},
    )
    record.append(setup.conn, "ingest", promote, inputs)
    setup.conn.execute("UPDATE growth_workflow_state SET state='stopped' WHERE workflow='ingest'")
    written = admin.clear_stop(
        setup.conn,
        "ingest",
        admin_username="alice",
        secret=SECRET,
        policy_version="v",
        kill_switch=True,
    )
    assert len(written) == 1
    last = record.events(setup.conn, "ingest")[-1]
    assert (last["kind"], last["payload"]["node_id"]) == ("quarantine", grown)
    status = setup.conn.execute(
        "SELECT status FROM growth_nodes WHERE node_id=?", (grown,)
    ).fetchone()
    assert status["status"] == "quarantine"
    installed_live = setup.conn.execute(
        "SELECT count(*) FROM growth_nodes WHERE status='live' AND birth_rule='R-install'"
    ).fetchone()[0]
    assert installed_live == 2, "installed nodes are not grown components"


def test_no_record_and_no_console_starts_nothing(
    tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = Setup(tmp_path, standin, monkeypatch, url="http://127.0.0.1:9")
    assert s.sync() == "reduced"
    with pytest.raises(gate.GrowthRefused) as refused:
        s.decide(_spawn())
    assert refused.value.reason == "growth_reduced_mode"


# --- configuration and the token -------------------------------------------------------------


@pytest.mark.parametrize(
    "config",
    [
        ConsoleConfig(url="http://localhost:9", token_env="X"),
        ConsoleConfig(url="http://example.org", token_env="X"),
        ConsoleConfig(url="ftp://127.0.0.1", token_env="X"),
        ConsoleConfig(url="https://console.example", token_env="X", token_file="f"),
        ConsoleConfig(url="https://console.example"),
    ],
)
def test_console_settings_onedoor_refuses(config: ConsoleConfig) -> None:
    with pytest.raises(ConsoleConfigError):
        config.validate()


@pytest.mark.parametrize(
    "url", ["https://console.example", "http://127.0.0.1:8080", "http://[::1]:8080"]
)
def test_console_settings_onedoor_accepts(url: str) -> None:
    ConsoleConfig(url=url, token_env="X").validate()


def test_the_token_is_never_stored(setup: Setup) -> None:
    setup.install()
    setup.sync()
    setup.conn.close()
    assert TOKEN.encode() not in (setup.folder / "svc.db").read_bytes()
    assert TOKEN.encode() not in (setup.folder / "policies.yaml").read_bytes()


def test_the_service_reports_a_permit_in_the_same_response_when_the_console_holds_it(
    tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from onedoor.service import keys as key_fingerprint
    from onedoor.service.app import create_app
    from onedoor.service.key_store import KeyStore
    from onedoor.service.key_store import open_store as open_key_store

    s = Setup(tmp_path, standin, monkeypatch)
    s.install()
    s.conn.close()
    monkeypatch.setenv("ONEDOOR_GROWTH_SYNC_SECONDS", "3600")  # the inline upload only
    monkeypatch.delenv("ONEDOOR_DECIDE_KEYS", raising=False)
    keys_db = tmp_path / "keys.db"
    client = TestClient(
        create_app(
            db_path=str(tmp_path / "svc.db"),
            policies=str(tmp_path / "policies.yaml"),
            key_store_db=str(keys_db),
        )
    )
    store = KeyStore(open_key_store(str(keys_db)), secret=key_fingerprint.load_secret(str(keys_db)))
    _stored, raw = store.insert_new_key(role="decide", label="t", principal="ingest-govern")
    reply = client.post(
        "/v1/growth/ingest/decide", json=_spawn(), headers={"Authorization": f"Bearer {raw}"}
    )
    body = reply.json()
    assert reply.status_code == 200 and body["state"] == "permitted", body
    assert "node_key" in body
    assert len(standin.workflows["ingest"].events) == 7
