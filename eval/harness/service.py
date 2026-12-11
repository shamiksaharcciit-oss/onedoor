"""Starts onedoor 0.10.2's real decision service, locally, on 127.0.0.1 only --
never on 0.0.0.0 and never on any other interface -- and gives the runner a
decide client and an admin client against it.

Loads the shipped payments pack (``onedoor/templates/payments/policies.yaml``)
and the eval's own extra policies (``eval/policies/eval_extra.yaml``) into one
database before the app starts, so every category but ``permits`` (which runs
in-process -- see ``permits.py``) uses the one running service.
"""

from __future__ import annotations

import contextlib
import os
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import uvicorn

from onedoor.guardrail import policy_loader
from onedoor.integrations.decide_client import DecideKeyClient
from onedoor.service.app import create_app
from onedoor.store.db import Database

REPO_ROOT = Path(__file__).resolve().parents[2]
PAYMENTS_PACK = REPO_ROOT / "onedoor" / "templates" / "payments" / "policies.yaml"
EVAL_EXTRA = REPO_ROOT / "eval" / "policies" / "eval_extra.yaml"

DECIDE_KEY = "eval-decide-key"
ADMIN_KEY = "eval-admin-key"
ISSUER = "https://eval.onedoor.example/issuer"

DEFAULT_STARTUP_TIMEOUT_SECONDS = 60.0
"""How long `start()` polls the service's own `/v1/health` before giving up.
Overridable per call (the `startup_timeout_seconds` parameter) or for every
call via `ONEDOOR_EVAL_SERVICE_STARTUP_TIMEOUT` (seconds, a float). Was a
fixed 10s wait with no way to raise it and a message that never said how
long had actually passed; a slower machine (or one under load from a
concurrent heavy run) could time out on a service that was about to come up."""


def _startup_timeout_seconds() -> float:
    raw = os.environ.get("ONEDOOR_EVAL_SERVICE_STARTUP_TIMEOUT")
    return float(raw) if raw else DEFAULT_STARTUP_TIMEOUT_SECONDS


SERVICE_THREAD_NAME = "onedoor-eval-service"
STOP_TIMEOUT_SECONDS = 5.0
"""How long stopping the service waits for its thread before failing loudly."""

_ENV_KEYS = (
    "ONEDOOR_DECIDE_KEYS",
    "ONEDOOR_ADMIN_KEYS",
    "ONEDOOR_APPROVAL_TTL",
    "ONEDOOR_ISSUER",
)
"""Every environment variable `start()` sets or removes. Each is saved before and
restored after -- on close and on any failure -- so a test that starts the service
leaves the process environment exactly as it found it."""


def _restore_env(saved: dict[str, str | None]) -> None:
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _stop(server: uvicorn.Server, thread: threading.Thread) -> None:
    """Ask the server to exit and wait for its thread; a thread still running after
    the wait is an error, never a silent leftover holding a port and a database."""
    server.should_exit = True
    thread.join(timeout=STOP_TIMEOUT_SECONDS)
    if thread.is_alive():
        raise RuntimeError(
            f"the eval service thread did not stop within {STOP_TIMEOUT_SECONDS:.1f}s"
        )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class RunningService:
    base_url: str
    db_path: str
    decide: DecideKeyClient
    admin: httpx.Client
    _server: uvicorn.Server
    _thread: threading.Thread

    def admin_set_killswitch(self, engaged: bool) -> None:
        r = self.admin.post("/v1/killswitch", json={"engaged": engaged})
        r.raise_for_status()

    def admin_approve(self, approval_id: int) -> dict:
        r = self.admin.post(f"/v1/approvals/{approval_id}/approve")
        r.raise_for_status()
        return r.json()

    def admin_deny(self, approval_id: int) -> None:
        r = self.admin.post(f"/v1/approvals/{approval_id}/deny")
        r.raise_for_status()

    def close(self) -> None:
        try:
            self.decide.close()
            self.admin.close()
        finally:
            _stop(self._server, self._thread)


@contextlib.contextmanager
def start(
    db_path: str,
    *,
    approval_ttl_seconds: int | None = None,
    issuer: str | None = ISSUER,
    startup_timeout_seconds: float | None = None,
) -> Iterator[RunningService]:
    db = Database(db_path)
    db.init()
    conn = db.connect()
    policy_loader.load_file(conn, EVAL_EXTRA)
    conn.close()

    saved_env = {key: os.environ.get(key) for key in _ENV_KEYS}
    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None
    svc: RunningService | None = None
    try:
        os.environ["ONEDOOR_DECIDE_KEYS"] = DECIDE_KEY
        os.environ["ONEDOOR_ADMIN_KEYS"] = ADMIN_KEY
        if approval_ttl_seconds is not None:
            os.environ["ONEDOOR_APPROVAL_TTL"] = str(approval_ttl_seconds)
        else:
            os.environ.pop("ONEDOOR_APPROVAL_TTL", None)
        if issuer is not None:
            os.environ["ONEDOOR_ISSUER"] = issuer
        else:
            os.environ.pop("ONEDOOR_ISSUER", None)
        port = _free_port()
        app = create_app(db_path=db_path, policies=str(PAYMENTS_PACK))
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True, name=SERVICE_THREAD_NAME)
        thread.start()
        svc = _wait_until_up(server, thread, port, db_path, startup_timeout_seconds)
        yield svc
    finally:
        try:
            if svc is not None:
                svc.close()
            elif server is not None and thread is not None:
                _stop(server, thread)
        finally:
            _restore_env(saved_env)


def _wait_until_up(
    server: uvicorn.Server,
    thread: threading.Thread,
    port: int,
    db_path: str,
    startup_timeout_seconds: float | None,
) -> RunningService:
    """Poll `/v1/health` until the service answers, then build its clients. Raises
    on timeout; `start()`'s own `finally` stops the thread and restores the
    environment either way."""
    timeout = (
        startup_timeout_seconds
        if startup_timeout_seconds is not None
        else _startup_timeout_seconds()
    )
    base_url = f"http://127.0.0.1:{port}"
    # `started_at`/`deadline` are set only once `httpx.Client()` -- not free; its first
    # construction in a process pays for TLS/certifi setup, ~0.5s measured cold on this
    # machine -- already exists, and the wait below always tries the health check at least
    # once before ever consulting the deadline. Getting either of those backwards (a
    # deadline measured before that setup cost, or a deadline checked before the first real
    # attempt) lets the function give up without the service ever having had a real chance
    # to answer: on a slow-to-construct-httpx.Client machine, a near-zero timeout could
    # previously expire before the wait's very first condition check ran, so "the service
    # did not come up" was really "nothing ever asked" -- found diagnosing CI run 45166369479,
    # where a 0.01s bound meant to force this exact path instead raced the real server on a
    # host where that one-time cost happens to be cheap.
    with httpx.Client() as probe:
        started_at = time.monotonic()
        deadline = started_at + timeout
        while True:
            try:
                if probe.get(f"{base_url}/v1/health", timeout=0.5).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() >= deadline:
                waited = time.monotonic() - started_at
                raise RuntimeError(
                    f"service did not come up within {timeout:.1f}s (waited {waited:.1f}s)"
                )
            time.sleep(0.05)

    decide = DecideKeyClient.connect(base_url, DECIDE_KEY)
    try:
        admin = httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {ADMIN_KEY}"})
    except BaseException:
        decide.close()
        raise
    return RunningService(
        base_url=base_url,
        db_path=db_path,
        decide=decide,
        admin=admin,
        _server=server,
        _thread=thread,
    )
