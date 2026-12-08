"""The service child's own rebinding guard, against a REAL spawned
process (`onedoor.ui._service_entry`), not a stand-in (design note 014,
slice 8's own review): under `onedoor ui`, the service is reached by
bearer-key callers -- curl, an SDK, an agent -- and none of those
legitimately send an `Origin` header at all. A valid decide key with no
`Origin` must be accepted; a forged `Origin` must still be refused. The
fast, in-process coverage of every combination lives in
`test_rebinding.py`; this file proves the one real-process case that
actually caught the bug: `_service_entry`'s own wiring, for real, over a
real socket.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_port(port: int, *, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _decide(port: int, *, origin: str | None) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json", "Authorization": "Bearer dkey"}
    if origin is not None:
        headers["Origin"] = origin
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/decide",
        data=json.dumps(
            {"action_type": "demo.toggle", "params": {"target": "demo.lamp", "state": "on"}}
        ).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_a_valid_decide_key_with_no_origin_header_is_accepted(tmp_path: Path) -> None:
    """The exact case this review caught: an SDK/curl/agent-shaped call
    -- a real bearer key, no Origin header at all -- must reach the
    engine, not be refused by the rebinding guard before routing."""
    from onedoor.ui.launcher import _service_env, _spawn

    policies_path = tmp_path / "policies.yaml"
    policies_path.write_text("policies: []\n", encoding="utf-8")
    db_path = str(tmp_path / "enforcer.db")
    port = _free_port()

    base_env = dict(os.environ)
    base_env["ONEDOOR_DECIDE_KEYS"] = "dkey"
    proc = _spawn(
        "onedoor.ui._service_entry",
        [
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            db_path,
            "--policies",
            str(policies_path),
        ],
        _service_env(base_env),
    )
    try:
        assert _wait_for_port(port), "the service did not come up in time"
        status, body = _decide(port, origin=None)
        assert status == 200, body
        assert json.loads(body)["decision"] in ("permitted", "denied", "proposed")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_a_wrong_origin_is_still_refused(tmp_path: Path) -> None:
    """Looser on absence, never on a forged value -- a present, mismatched
    Origin is refused exactly as it always was."""
    from onedoor.ui.launcher import _service_env, _spawn

    policies_path = tmp_path / "policies.yaml"
    policies_path.write_text("policies: []\n", encoding="utf-8")
    db_path = str(tmp_path / "enforcer.db")
    port = _free_port()

    base_env = dict(os.environ)
    base_env["ONEDOOR_DECIDE_KEYS"] = "dkey"
    proc = _spawn(
        "onedoor.ui._service_entry",
        [
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            db_path,
            "--policies",
            str(policies_path),
        ],
        _service_env(base_env),
    )
    try:
        assert _wait_for_port(port), "the service did not come up in time"
        status, body = _decide(port, origin="http://evil.example")
        assert status == 400, body
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
