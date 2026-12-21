"""Interface 0.5 (the growth interface text agreed at sha256 34bf1fe4...b998) on
onedoor's side.

1. `key_read` (§5, §7): until a grown node's key is issued, the graph names the read that
   issues it -- the confirm-tier spawn's `request_id`, or an automatic spawn's permit
   `event_id`. Absent once the key is issued and on installed nodes. Shown only in the
   graph read with the workflow's own authenticated key: never to another workflow's key
   or to no key, and in no wider view, export or log.
2. No key for a reversed node (§5, §8): a spawn whose node is reversed before its first
   `permitted` response is still reported `permitted`, with
   `"node_key_refused": "node_reversed"` in place of `node_key`; no key is issued or
   stored, on that read or any later one.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from onedoor.growth import admin, gate
from onedoor.viewer.page import build_page
from tests.growth.console_standin import StandIn
from tests.growth.test_growth_confirm import Setup, _spawn
from tests.growth.test_growth_service import Deployment, _h


@pytest.fixture
def standin() -> Iterator[StandIn]:
    console = StandIn()
    yield console
    console.stop()


@pytest.fixture
def s(tmp_path: Path, standin: StandIn, monkeypatch: pytest.MonkeyPatch) -> Setup:
    return Setup(tmp_path, standin, monkeypatch)


@pytest.fixture
def dep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Deployment:
    return Deployment(tmp_path, monkeypatch)


def _nodes(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["node_id"]: n for n in view["nodes"]}


def _keys_for(conn: Any, node_id: str) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM growth_node_keys WHERE workflow='ingest' AND node_id=?",
            (node_id,),
        ).fetchone()[0]
    )


def _confirmed_not_read(s: Setup) -> tuple[str, str]:
    """A confirm-tier spawn a person said yes to, its permit written, and no response yet
    that reports it `permitted`: (the permit's node id, the request id)."""
    request_id = s.decide(_spawn()).event["event_id"]
    s.round()
    s.standin.say_yes("ingest", request_id)
    s.round()
    permit = next(
        e
        for e in (
            json.loads(r["event_json"])
            for r in s.conn.execute(
                "SELECT event_json FROM growth_events WHERE workflow='ingest' AND kind='spawn' "
                "AND verdict='permit'"
            )
        )
        if e["payload"].get("answers") == request_id
    )
    return permit["payload"]["node_id"], request_id


def _reverse(s: Setup, node_id: str) -> None:
    """R-remove is automatic here: the node is reversed at once."""
    s.decide(
        {
            "kind": "reverse",
            "rule": {"id": "R-remove"},
            "condition": {"instrument": "parse_error_rate.pdf", "value": "gt:0.25", "window": "b9"},
            "payload": {"node_id": node_id, "prior_status": "quarantine"},
        }
    )


# --- 1. key_read ----------------------------------------------------------------------------


def test_an_automatic_spawn_waiting_for_the_console_names_its_permit_as_key_read(
    dep: Deployment,
) -> None:
    """Test 1: `key_read` is the permit's own event id, and reading it once the console
    holds the permit issues the key."""
    first = dep.grow().json()
    assert first["state"] == "waiting_for_console", first
    graph = dep.client.get("/v1/growth/ingest/graph", headers=_h(dep.govern)).json()
    grown = [n for n in graph["nodes"] if "installed" not in n]
    assert len(grown) == 1
    assert grown[0].get("key_read") == first["event_id"]
    dep.console_holds_everything()
    got = dep.get(grown[0]["key_read"]).json()
    assert got["state"] == "permitted" and "node_key" in got, got
    assert got["node_id"] == grown[0]["node_id"]


def test_a_confirm_tier_spawn_after_its_yes_names_its_request_as_key_read(s: Setup) -> None:
    """Test 2: the request id the permit answers, not the permit's own id."""
    node_id, request_id = _confirmed_not_read(s)
    node = _nodes(gate.graph_view(s.conn, "ingest"))[node_id]
    assert node.get("key_read") == request_id


def test_key_read_is_gone_once_the_key_is_issued_and_never_on_an_installed_node(
    s: Setup,
) -> None:
    """Test 3."""
    node_id, request_id = _confirmed_not_read(s)
    reply = s.reply(request_id)
    assert reply["state"] == "permitted" and "node_key" in reply, reply
    nodes = _nodes(gate.graph_view(s.conn, "ingest"))
    assert "key_read" not in nodes[node_id]
    installed = [n for n in nodes.values() if "installed" in n]
    assert installed, "the deployment must have installed nodes"
    assert all("key_read" not in n for n in installed)


def test_key_read_is_shown_only_to_the_workflow_s_own_key(
    dep: Deployment, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Test 5 (the addition to the proposal): another workflow's key and no key see no
    `key_read`, and neither do the growth record's export, the growth views or the service's
    logs."""
    caplog.set_level(logging.DEBUG)
    first = dep.grow().json()
    assert first["state"] == "waiting_for_console", first
    own = dep.client.get("/v1/growth/ingest/graph", headers=_h(dep.govern))
    assert own.status_code == 200
    assert "key_read" in own.text, "the positive control: the workflow's own key sees it"

    other = dep.client.get("/v1/growth/ingest/graph", headers=_h(dep.named_key("not-a-requester")))
    assert other.status_code == 403
    assert "key_read" not in other.text
    nobody = dep.client.get("/v1/growth/ingest/graph")
    assert nobody.status_code == 401
    assert "key_read" not in nobody.text

    fixture, catalogue = admin.export(dep.conn, "ingest")
    assert "key_read" not in json.dumps(fixture) + json.dumps(catalogue)
    assert "key_read" not in build_page(dep.conn)
    from onedoor.growth import view as growth_view

    assert "key_read" not in repr(growth_view.workflow_states(dep.conn))
    assert "key_read" not in caplog.text


# --- 2. no key for a reversed node -------------------------------------------------------


def test_a_spawn_reversed_before_its_first_permitted_read_gets_no_key(s: Setup) -> None:
    """Proposal 2, test 1: `permitted`, `node_key_refused: node_reversed`, nothing stored."""
    node_id, request_id = _confirmed_not_read(s)
    _reverse(s, node_id)
    reply = s.reply(request_id)
    assert reply["state"] == "permitted", reply
    assert reply.get("node_key_refused") == "node_reversed"
    assert "node_key" not in reply and "node_key_issued" not in reply
    assert _keys_for(s.conn, node_id) == 0


def test_every_later_read_of_a_reversed_spawn_says_the_same(s: Setup) -> None:
    """Proposal 2, test 2."""
    node_id, request_id = _confirmed_not_read(s)
    _reverse(s, node_id)
    first = s.reply(request_id)
    again = s.reply(request_id)
    assert again.get("node_key_refused") == first.get("node_key_refused") == "node_reversed"
    assert "node_key" not in again and "node_key_issued" not in again
    assert _keys_for(s.conn, node_id) == 0


def test_a_node_still_in_quarantine_gets_its_key_as_before(s: Setup) -> None:
    """Proposal 2, test 3: the status check refuses only a reversed node."""
    node_id, request_id = _confirmed_not_read(s)
    reply = s.reply(request_id)
    assert reply["state"] == "permitted" and "node_key" in reply, reply
    assert "node_key_refused" not in reply
    assert _keys_for(s.conn, node_id) == 1
    assert s.reply(request_id).get("node_key_issued") is True
