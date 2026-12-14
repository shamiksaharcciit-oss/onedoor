"""Interface 0.4's additions on onedoor's side: the graph carries a grown node's `strategy`,
each open request's `request` and the kill switch's state, and a person's yes to anything
but a removal is not written while the kill switch is engaged (closed at the console as
`not_written`, never queued)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from onedoor.growth import gate
from onedoor.guardrail import killswitch
from tests.growth.console_standin import StandIn
from tests.growth.test_growth_confirm import Setup, _grown_node, _spawn


@pytest.fixture
def standin() -> Iterator[StandIn]:
    console = StandIn()
    yield console
    console.stop()


@pytest.fixture
def s(tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch) -> Setup:
    return Setup(tmp_path, standin, monkeypatch)


def _events(s: Setup) -> int:
    return int(
        s.conn.execute("SELECT COUNT(*) FROM growth_events WHERE workflow='ingest'").fetchone()[0]
    )


def _node_keys(s: Setup) -> int:
    return int(s.conn.execute("SELECT COUNT(*) FROM growth_node_keys").fetchone()[0])


def _nodes(s: Setup) -> dict[str, dict[str, Any]]:
    return {n["node_id"]: n for n in gate.graph_view(s.conn, "ingest")["nodes"]}


def test_a_grown_node_shows_the_strategy_its_spawn_carried_and_only_then(s: Setup) -> None:
    body = _spawn()
    body["payload"]["strategy"] = "layout-aware"
    request_id = s.decide(body).event["event_id"]
    s.round()
    s.standin.say_yes("ingest", request_id)
    s.round()
    with_strategy = s.reply(request_id)["node_id"]
    without_strategy, _ = _grown_node(s)
    nodes = _nodes(s)
    assert nodes[with_strategy].get("strategy") == "layout-aware"
    assert "strategy" not in nodes[without_strategy]
    assert all("strategy" not in n for n in nodes.values() if "installed" in n)


def test_an_open_request_says_what_it_is_for(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    [open_request] = gate.graph_view(s.conn, "ingest")["open_requests"]
    assert (open_request["request_id"], open_request.get("request")) == (request_id, "grow:pdf")


def test_the_graph_carries_the_kill_switch_beside_the_state(s: Setup) -> None:
    view = gate.graph_view(s.conn, "ingest")
    assert (view["state"], view.get("kill_switch")) == ("normal", False)
    killswitch.set_engaged(s.conn, True)
    view = gate.graph_view(s.conn, "ingest")
    assert (view["state"], view.get("kill_switch")) == ("normal", True)


def test_a_yes_to_a_spawn_under_the_kill_switch_is_closed_not_written(s: Setup) -> None:
    request_id = s.decide(_spawn()).event["event_id"]
    s.round()
    killswitch.set_engaged(s.conn, True)
    s.standin.say_yes("ingest", request_id)
    before = _events(s)
    s.round()
    reply = s.reply(request_id)
    assert (reply["state"], reply.get("console_state")) == ("closed", "not_written")
    assert "node_key" not in reply and "node_id" not in reply
    assert _events(s) == before, "no permit is written"
    assert _node_keys(s) == 0, "no node key is issued"
    assert s.standin.request_state("ingest", request_id)["state"] == "not_written"


def test_a_yes_to_a_removal_under_the_kill_switch_is_still_written(s: Setup) -> None:
    node, _ = _grown_node(s)
    body = {
        "kind": "reverse",
        "rule": {"id": "R-remove"},
        "condition": {"instrument": "parse_error_rate.pdf", "value": "gt:0.3", "window": "b2"},
        "payload": {
            "node_id": node,
            "prior_status": "quarantine",
            "request": "remove:pdf",
            "request_grounds": "handbook-3",
            "evidence": {"class": "pdf"},
        },
        "escalate": "confirm",
    }
    request_id = s.decide(body).event["event_id"]
    s.round()
    killswitch.set_engaged(s.conn, True)
    s.standin.say_yes("ingest", request_id)
    s.round()
    assert s.reply(request_id)["state"] == "permitted"
    assert _nodes(s)[node]["status"] == "reversed"
