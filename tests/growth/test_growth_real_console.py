"""S8 against the real console: the walks of test_growth_end_to_end.py, opt-in.

Kept out of every default run: each walk skips, naming what is missing, unless an unpacked
onetrace-console pack, its venv's python and a folder on a second volume are given
(tests/growth/real_console.py names the three environment variables). Given them, each walk
starts a fresh console from the pack and drives the decision service against it exactly as
the stand-in walks do.

Two differences from the stand-in walks, each for a stated reason:

- E4: the console's ids are its own (a random console id and pseudonym), so the permit's
  ratifier is compared with the whole string the console returned for that answer, byte
  for byte, not with a fixed value.
- E2 (a 400 carrying a reason): tested against the stand-in only. The real console cannot
  be made to answer a 400 on demand.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from onedoor.growth import console, record
from tests.growth.console_standin import Fault
from tests.growth.real_console import RealConsole, missing
from tests.growth.test_growth_confirm import _promote
from tests.growth.test_growth_end_to_end import Walk, _confirm_spawn, _grown


@pytest.fixture
def standin(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Any]:
    lacking = missing(tmp_path)
    if lacking:
        pytest.skip("opt-in S8 against the real console; not given: " + "; ".join(lacking))
    folder = tmp_path / "console"
    folder.mkdir()
    real = RealConsole(folder, request.node.name)
    yield real
    real.stop()


@pytest.fixture
def walk(tmp_path: Path, standin: Any, monkeypatch: pytest.MonkeyPatch) -> Walk:
    folder = tmp_path / "onedoor"
    folder.mkdir()
    return Walk(folder, standin, monkeypatch)


def test_an_automatic_growth_step_against_the_real_console(walk: Walk) -> None:
    node = _grown(walk)
    reverse = {
        "kind": "reverse",
        "rule": {"id": "R-remove"},
        "condition": {"instrument": "parse_error_rate.pdf", "value": "gt:0.3", "window": "b2"},
        "payload": {"node_id": node, "prior_status": "quarantine"},
    }
    first = walk.ask(reverse)
    assert first["state"] == "permitted", first
    walk.copy_is_the_record()


def test_a_confirm_yes_carries_the_consoles_whole_ratifier(walk: Walk) -> None:
    """E4, byte for byte against the string the console returned for this answer."""
    request_id = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    returned = walk.standin.say_yes("ingest", request_id)
    walk.round()
    reply = walk.read(request_id)
    assert reply["state"] == "permitted" and "node_key" in reply
    permit = record.events(walk.setup.conn, "ingest")[-1]
    assert returned.startswith("principal:console:")
    assert permit["approval"]["ratifier"] == returned
    assert walk.standin.request_state("ingest", request_id)["state"] == "written"
    walk.copy_is_the_record()


def test_a_promote_s_two_answers_over_two_uploads_against_the_real_console(
    walk: Walk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E1."""
    spawn_request = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    walk.standin.say_yes("ingest", spawn_request)
    walk.round()
    node = walk.read(spawn_request)["node_id"]
    promote_request = walk.ask(_promote(node))["request_id"]
    walk.round()
    walk.standin.say_yes("ingest", promote_request)
    monkeypatch.setattr(console, "MAX_EVENTS", 1)
    walk.round()
    reply = walk.read(promote_request)
    assert [e["kind"] for e in reply.get("events", [])] == ["promote", "route"], reply
    assert walk.standin.request_state("ingest", promote_request)["state"] == "written"
    walk.copy_is_the_record()


def test_a_no_against_the_real_console(walk: Walk) -> None:
    request_id = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    before = len(record.events(walk.setup.conn, "ingest"))
    walk.standin.say_no("ingest", request_id)
    walk.round()
    reply = walk.read(request_id)
    assert (reply["state"], reply.get("console_state")) == ("closed", "no")
    assert len(record.events(walk.setup.conn, "ingest")) == before
    walk.copy_is_the_record()


def test_a_withdraw_against_the_real_console(walk: Walk) -> None:
    request_id = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    reply = walk.service.withdraw(request_id, walk.service.govern)
    assert reply.status_code == 200, reply.text
    assert (reply.json()["state"], reply.json().get("console_state")) == ("closed", "withdrawn")
    assert walk.standin.request_state("ingest", request_id)["state"] == "withdrawn"
    walk.round()
    walk.copy_is_the_record()


def test_a_real_outage_then_catch_up(walk: Walk) -> None:
    request_id = walk.ask(_confirm_spawn())["request_id"]
    walk.round()
    walk.standin.faults["anchor"] = Fault(503, b"")  # the console process is stopped
    walk.round()
    assert walk.setup.state() == "reduced"
    refused = walk.service.client.post(
        "/v1/growth/ingest/decide",
        json=_confirm_spawn(),
        headers=walk.service.h(walk.service.govern),
    )
    assert refused.json() == {"state": "refused", "reason": "growth_reduced_mode"}
    del walk.standin.faults["anchor"]  # and started again
    walk.standin.say_yes("ingest", request_id)
    walk.round()
    assert walk.setup.state() == "normal"
    assert walk.read(request_id)["state"] == "permitted"
    walk.copy_is_the_record()


@pytest.mark.skip(
    reason="E2 is tested against the stand-in only (test_growth_end_to_end.py): the real "
    "console cannot be made to answer a 400 carrying a reason on demand"
)
def test_a_400_with_a_reason_against_the_real_console() -> None:  # pragma: no cover
    """Kept so the walks stay seven, with the reason this one does not run here."""
