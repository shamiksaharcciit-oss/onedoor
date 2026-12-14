"""S8: the growth gate end to end, through the decision service's HTTP routes, against a
stand-in for the console's growth API 0.1.3 with its errata (tests/growth/console_standin.py).

Each scenario drives the service as govern() would, runs the rounds the service's worker
runs (upload, read the console's answers, upload again), and ends by checking that the
console's checked copy and onedoor's record are the same events. The real console comes
later, from a pack; this module is the same walk against the stand-in.

Errata covered here: E1 (a promote's two answering events accepted while its request is
`written`, across two uploads), E2 (a 400 with a `reason` is still a refusal), E4 (the
whole ratifier string, byte for byte). E3 (fixtures compared on the fields they list) is
the conformance test's (tests/growth/test_checker_conformance.py).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from onedoor.growth import console, record
from tests.growth.console_standin import Fault, StandIn
from tests.growth.test_growth_confirm import REQUEST, Service, Setup, _promote, _spawn


@pytest.fixture
def standin() -> Iterator[StandIn]:
    console_ = StandIn()
    yield console_
    console_.stop()


class Walk:
    """The confirm deployment of test_growth_confirm (R-grow and R-promote at confirm,
    R-remove and R-requalify automatic), driven through the service's HTTP routes."""

    def __init__(self, folder: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch) -> None:
        self.setup = Setup(folder, standin, monkeypatch)
        assert self.setup.config.rules["R-grow"].tier == "confirm"
        assert self.setup.config.rules["R-remove"].tier == "auto"
        self.service = Service(self.setup, monkeypatch)
        self.standin = standin

    def round(self) -> None:
        self.setup.round()

    def read(self, request_id: str) -> dict[str, Any]:
        reply = self.service.client.get(
            f"/v1/growth/ingest/requests/{request_id}",
            headers=self.service.h(self.service.govern),
        )
        assert reply.status_code == 200, reply.text
        return dict(reply.json())

    def ask(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.service.ask(body)

    def copy_is_the_record(self) -> None:
        mine = record.events(self.setup.conn, "ingest")
        held = self.standin.workflows["ingest"].events
        assert held == mine, f"the console holds {len(held)} event(s), onedoor wrote {len(mine)}"


@pytest.fixture
def walk(tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch) -> Walk:
    return Walk(tmp_path, standin, monkeypatch)


def _confirm_spawn() -> dict[str, Any]:
    return _spawn()  # REQUEST fields included; R-grow is at confirm in this deployment


def _grown(walk: Walk) -> str:
    """A node grown through a person's yes; its id."""
    request_id = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    walk.standin.say_yes("ingest", request_id)
    walk.round()
    return str(walk.read(request_id)["node_id"])


def test_an_automatic_growth_step_end_to_end_is_held_by_the_console_when_answered(
    walk: Walk,
) -> None:
    """R-remove is automatic: the reverse is decided at once and uploaded in the same
    request; with the console reachable it is answered `permitted`, held by the copy."""
    node = _grown(walk)
    reverse = {
        "kind": "reverse",
        "rule": {"id": "R-remove"},
        "condition": {"instrument": "parse_error_rate.pdf", "value": "gt:0.3", "window": "b2"},
        "payload": {"node_id": node, "prior_status": "quarantine"},
    }
    first = walk.ask(reverse)
    assert first["state"] == "permitted", first
    assert first["event"]["kind"] == "reverse"
    walk.copy_is_the_record()


def test_a_confirm_yes_end_to_end_with_the_whole_ratifier(walk: Walk) -> None:
    request_id = walk.ask(_confirm_spawn())["request_id"]
    assert walk.read(request_id)["state"] == "waiting"
    walk.round()
    walk.standin.say_yes("ingest", request_id, pseudonym="p-41")
    walk.round()
    reply = walk.read(request_id)
    assert reply["state"] == "permitted" and "node_key" in reply
    permit = record.events(walk.setup.conn, "ingest")[-1]
    assert permit["approval"]["ratifier"] == "principal:console:standin:p-41"  # E4
    assert walk.standin.request_state("ingest", request_id)["state"] == "written"
    walk.copy_is_the_record()


def test_a_promote_s_two_answers_go_up_in_two_uploads_and_are_both_taken(
    walk: Walk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E1: the promote and its route both answer one request; the second is taken while
    the request is already `written`."""
    spawn_request = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    walk.standin.say_yes("ingest", spawn_request)
    walk.round()
    node = walk.read(spawn_request)["node_id"]
    promote_request = walk.ask(_promote(node))["request_id"]
    walk.round()
    walk.standin.say_yes("ingest", promote_request)
    monkeypatch.setattr(console, "MAX_EVENTS", 1)  # one event per upload
    walk.round()
    reply = walk.read(promote_request)
    assert [e["kind"] for e in reply.get("events", [])] == ["promote", "route"], reply
    assert walk.standin.request_state("ingest", promote_request)["state"] == "written"
    walk.copy_is_the_record()


def test_a_no_end_to_end_writes_nothing(walk: Walk) -> None:
    request_id = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    before = len(record.events(walk.setup.conn, "ingest"))
    walk.standin.say_no("ingest", request_id)
    walk.round()
    reply = walk.read(request_id)
    assert (reply["state"], reply.get("console_state")) == ("closed", "no")
    assert len(record.events(walk.setup.conn, "ingest")) == before
    walk.copy_is_the_record()


def test_a_withdraw_end_to_end_closes_it_at_the_console(walk: Walk) -> None:
    request_id = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    reply = walk.service.withdraw(request_id, walk.service.govern)
    assert reply.status_code == 200, reply.text
    assert (reply.json()["state"], reply.json().get("console_state")) == ("closed", "withdrawn")
    assert walk.standin.request_state("ingest", request_id)["state"] == "withdrawn"
    walk.round()
    walk.copy_is_the_record()


def test_an_outage_end_to_end_is_reduced_mode_then_catches_up(walk: Walk) -> None:
    request_id = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    walk.standin.faults["anchor"] = Fault(503, b"")
    walk.round()
    assert walk.setup.state() == "reduced"
    refused = walk.service.client.post(
        "/v1/growth/ingest/decide",
        json=_confirm_spawn(),
        headers=walk.service.h(walk.service.govern),
    )
    assert refused.json() == {"state": "refused", "reason": "growth_reduced_mode"}
    del walk.standin.faults["anchor"]
    walk.standin.say_yes("ingest", request_id)
    walk.round()
    assert walk.setup.state() == "normal"
    assert walk.read(request_id)["state"] == "permitted"
    walk.copy_is_the_record()


def test_a_400_with_a_reason_is_still_a_refusal_that_stops(walk: Walk) -> None:
    """E2: the console may add a `reason` to a 400; onedoor acts on the status alone. The
    fault is set before the request, whose upload is the one that meets it."""
    walk.standin.faults["events"] = Fault(
        400, b'{"error": "bad_request", "reason": "a reason the client must not need"}'
    )
    walk.ask(_confirm_spawn())
    walk.round()
    assert walk.setup.state() == "stopped"


_ = REQUEST  # the confirm fields every request above carries (test_growth_confirm.REQUEST)
