"""A stand-in for the console's growth API 0.1.3 (with its errata), for onedoor's tests.

It follows the contract as written: a bearer token per workflow; a checked copy of each
workflow's record, replayed under the format's checker (onedoor's own, standing in for the
console's pinned one) with the registered replay inputs; the anchor computed from that
copy; identical resends accepted; a refusal all or nothing; at most 100 events or 2 MiB per
call. A propose carrying `payload.request` registers a waiting request. An event carrying
`payload.answers` at `confirm` tier is taken only if its request is in `yes` or `written`
(errata E1) and its `approval.ratifier` is, byte for byte, the whole
`principal:console:<console id>:<pseudonym>` the console returned (errata E4).

Tests drive the person's side directly (`say_yes`, `say_no`), and can make any endpoint
answer what the contract's error table and onedoor's own additions to it cover: a 3xx, a 2xx
that is not JSON, a 429, a 5xx, a 401 or 303 with a text body (what the console's dev build
answers on its unbuilt routes), or a hang past the client's timeout.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from onedoor.growth import checker

CONSOLE_ID = "standin"


@dataclass
class Workflow:
    token: str
    inputs: dict[str, Any]
    events: list[dict[str, Any]] = field(default_factory=list)
    requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    next_order: int = 1

    def anchor(self) -> dict[str, Any] | None:
        if not self.events:
            return None
        last = self.events[-1]
        return {
            "events": len(self.events),
            "last_event_id": last["event_id"],
            "chain": checker.event_digest(last),
        }


@dataclass
class Fault:
    status: int
    body: bytes = b""
    content_type: str = "text/plain"
    hang_seconds: float = 0.0
    remaining: int = 1_000_000


class StandIn:
    def __init__(self) -> None:
        self.workflows: dict[str, Workflow] = {}
        self.faults: dict[str, Fault] = {}
        """endpoint name ('anchor', 'events', 'request', 'close') -> the fault it answers."""
        self.calls: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def register(self, workflow: str, token: str, replay_inputs: dict[str, Any]) -> None:
        self.workflows[workflow] = Workflow(token, replay_inputs)

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # --- the person's side, driven by tests ---------------------------------------------

    def ratifier(self, pseudonym: str) -> str:
        return f"principal:console:{CONSOLE_ID}:{pseudonym}"

    def say_yes(self, workflow: str, request_id: str, pseudonym: str = "p-1") -> None:
        with self._lock:
            wf = self.workflows[workflow]
            req = wf.requests[request_id]
            req.update(state="yes", ratifier=self.ratifier(pseudonym), order=wf.next_order)
            wf.next_order += 1

    def say_no(self, workflow: str, request_id: str) -> None:
        with self._lock:
            self.workflows[workflow].requests[request_id].update(state="no")

    # --- the contract ---------------------------------------------------------------------

    def _replay(self, wf: Workflow, events: list[dict[str, Any]]) -> dict[str, Any]:
        fixture = {
            "root_privilege": wf.inputs["root_privilege"],
            "budgets": wf.inputs["budgets"],
            "events": events,
        }
        return checker.replay(fixture, wf.inputs["catalogue"])

    def take(self, workflow: str, body: Any) -> tuple[int, dict[str, Any]]:
        wf = self.workflows[workflow]
        if not isinstance(body, dict) or "events" not in body or "anchor" not in body:
            return 400, {"error": "bad_request"}
        events = body["events"]
        if len(events) > 100:
            return 413, {"error": "too_large"}
        with self._lock:
            copy = list(wf.events)
            requests = {k: dict(v) for k, v in wf.requests.items()}
            held = len(copy)
            start = (body["anchor"] or {}).get("events", 0) - len(events) if body["anchor"] else 0
            for offset, event in enumerate(events):
                position = start + offset
                if position < held:
                    if copy[position] != event:
                        if position == 0:
                            return 409, {"error": "different_genesis"}
                        return 409, {
                            "error": "refused_from_copy",
                            "event_id": event.get("event_id", ""),
                            "reason": "differs from the held event",
                        }
                    continue
                trial = copy + [event]
                result = self._replay(wf, trial)
                if result["outcome"] != "ok":
                    return 409, {
                        "error": "refused_from_copy",
                        "event_id": event.get("event_id", ""),
                        "reason": json.dumps(result),
                    }
                answers = event.get("payload", {}).get("answers")
                if answers is not None and event["approval"]["tier"] == "confirm":
                    req = requests.get(answers)
                    if req is None or req["state"] not in ("yes", "written"):
                        return 409, {
                            "error": "refused_from_copy",
                            "event_id": event["event_id"],
                            "reason": "no recorded yes",
                        }
                    if event["approval"]["ratifier"] != req.get("ratifier"):
                        return 409, {
                            "error": "refused_from_copy",
                            "event_id": event["event_id"],
                            "reason": "ratifier is not the yes-sayer's",
                        }
                    req["state"] = "written"
                if event["approval"]["verdict"] == "propose" and "request" in event.get(
                    "payload", {}
                ):
                    requests[event["event_id"]] = {"state": "waiting", "reported": False}
                copy = trial
            reading = (
                None
                if not copy
                else {
                    "events": len(copy),
                    "last_event_id": copy[-1]["event_id"],
                    "chain": checker.event_digest(copy[-1]),
                }
            )
            if reading != body["anchor"]:
                return 409, {"error": "anchor_mismatch", "anchor": wf.anchor()}
            wf.events = copy
            wf.requests = requests
            return 200, {"anchor": wf.anchor()}

    def request_state(self, workflow: str, request_id: str) -> dict[str, Any]:
        wf = self.workflows[workflow]
        with self._lock:
            req = wf.requests.get(request_id)
            if req is None:
                return {"state": "unknown"}
            out = {k: v for k, v in req.items() if k != "reported"}
            out["reported"] = req.get("reported", False)
            if req["state"] in ("no", "withdrawn", "not_written"):
                req["reported"] = True
            return out

    def close(self, workflow: str, request_id: str) -> dict[str, Any]:
        wf = self.workflows[workflow]
        with self._lock:
            req = wf.requests.get(request_id)
            if req is None:
                return {"state": "unknown"}
            if req["state"] == "waiting":
                req["state"] = "withdrawn"
            elif req["state"] == "yes":
                req["state"] = "not_written"
            return {"state": req["state"]}


def _handler(standin: StandIn) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return

        def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if 300 <= status < 400:
                self.send_header("Location", "/login")
            self.end_headers()
            self.wfile.write(body)

        def _route(self, method: str) -> None:
            # The whole body is read first, before any answer, refusals and faults
            # included, as a server must. One that answers and closes with the body still
            # unread makes Windows reset the connection, and the client can lose the answer:
            # it read an outage where this stand-in had answered 409.
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            parts = self.path.strip("/").split("/")
            # v1 / growth / <workflow> / <endpoint ...>
            if len(parts) < 4 or parts[:2] != ["v1", "growth"]:
                return self._send(404, b'{"error": "unknown_workflow"}')
            workflow, endpoint = parts[2], parts[3]
            name = "request" if endpoint == "requests" and len(parts) == 5 else endpoint
            if endpoint == "requests" and len(parts) == 6 and parts[5] == "close":
                name = "close"
            standin.calls.append((method, name))
            fault = standin.faults.get(name)
            if fault is not None and fault.remaining > 0:
                fault.remaining -= 1
                if fault.hang_seconds:
                    time.sleep(fault.hang_seconds)
                return self._send(fault.status, fault.body, fault.content_type)
            wf = standin.workflows.get(workflow)
            if wf is None:
                return self._send(404, b'{"error": "unknown_workflow"}')
            if self.headers.get("Authorization") != f"Bearer {wf.token}":
                return self._send(401, b'{"error": "unauthorized"}')
            if length > 2 * 1024 * 1024:
                return self._send(413, b'{"error": "too_large"}')
            if name == "anchor" and method == "GET":
                return self._send(200, json.dumps({"anchor": wf.anchor()}).encode())
            if name == "events" and method == "POST":
                status, body = standin.take(workflow, json.loads(raw or b"null"))
                return self._send(status, json.dumps(body).encode())
            if name == "request" and method == "GET":
                return self._send(
                    200, json.dumps(standin.request_state(workflow, parts[4])).encode()
                )
            if name == "close" and method == "POST":
                return self._send(200, json.dumps(standin.close(workflow, parts[4])).encode())
            return self._send(400, b'{"error": "bad_request"}')

        def do_GET(self) -> None:  # noqa: N802 - the stdlib's own name
            self._route("GET")

        def do_POST(self) -> None:  # noqa: N802 - the stdlib's own name
            self._route("POST")

    return Handler
