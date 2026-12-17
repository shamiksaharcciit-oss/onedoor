"""The client fixture (`python -m tests.growth.serve_for_client`), driven as a growth client
would drive it. Opt-in: it starts a real server process, so it runs only with
`ONEDOOR_SERVE_FOR_CLIENT=1`; otherwise it skips, saying so."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.growth.test_growth_confirm import _spawn

ROOT = Path(__file__).resolve().parents[2]
OPT_IN = "ONEDOOR_SERVE_FOR_CLIENT"

pytestmark = pytest.mark.skipif(
    os.environ.get(OPT_IN) != "1",
    reason=f"opt-in: set {OPT_IN}=1 to start the client fixture as a server process",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _Fixture:
    def __init__(self) -> None:
        self.port = _free_port()
        self.proc = subprocess.Popen(  # noqa: S603 - a fixed argv
            [sys.executable, "-m", "tests.growth.serve_for_client", "--port", str(self.port)],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.values: dict[str, str] = {}
        assert self.proc.stdout is not None
        while len(self.values) < 3:
            line = self.proc.stdout.readline()
            assert line, f"the fixture exited before printing its values (code {self.proc.poll()})"
            name, _, value = line.strip().partition(": ")
            if name in ("base_url", "workflow", "decide_key"):
                self.values[name] = value
        self._wait_ready()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(f"{self.values['base_url']}/v1/health", timeout=1)  # noqa: S310
                return
            except urllib.error.HTTPError:
                return
            except OSError:
                time.sleep(0.2)
        raise AssertionError("the fixture did not answer within 30 s")

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310
            self.values["base_url"] + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.values['decide_key']}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:  # noqa: S310
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read() or b"null")

    def answer(self, line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()


@pytest.fixture
def fixture() -> Iterator[_Fixture]:
    started = _Fixture()
    yield started
    started.stop()


def test_the_fixture_serves_a_workflow_a_client_can_grow_through(fixture: _Fixture) -> None:
    assert fixture.values["workflow"] == "ingest"
    status, graph = fixture.call("GET", "/v1/growth/ingest/graph")
    assert status == 200, graph
    assert [n for n in graph["nodes"] if "installed" in n], "installed nodes are written at start"

    status, asked = fixture.call("POST", "/v1/growth/ingest/decide", _spawn())
    assert (status, asked["state"]) == (200, "waiting"), asked
    request_id = asked["request_id"]
    fixture.answer(f"yes {request_id}")
    deadline = time.monotonic() + 30
    reply: Any = None
    while time.monotonic() < deadline:
        _status, reply = fixture.call("GET", f"/v1/growth/ingest/requests/{request_id}")
        if reply.get("state") == "permitted":
            break
        time.sleep(0.5)
    assert reply.get("state") == "permitted" and "node_key" in reply, reply


def test_each_start_makes_fresh_values() -> None:
    first = _Fixture()
    try:
        key_one = first.values["decide_key"]
    finally:
        first.stop()
    second = _Fixture()
    try:
        key_two = second.values["decide_key"]
    finally:
        second.stop()
    assert key_one != key_two
