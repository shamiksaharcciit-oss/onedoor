"""`eval.harness.service`: starting the eval service leaves nothing behind.

Three properties, each tested on its own:
- the process environment is exactly what it was before `start()`, after a normal
  close and after a startup failure;
- a startup timeout stops the server thread it began;
- stopping the service checks that its thread really stopped, and fails loudly if not.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import httpx
import pytest

from eval.harness import service

PRESET = {
    "ONEDOOR_DECIDE_KEYS": "decide-keys-set-before",
    "ONEDOOR_ADMIN_KEYS": "admin-keys-set-before",
    "ONEDOOR_APPROVAL_TTL": "4242",
    "ONEDOOR_ISSUER": "https://set-before.example/issuer",
}


def _service_threads() -> list[threading.Thread]:
    return [
        t for t in threading.enumerate() if t.name == service.SERVICE_THREAD_NAME and t.is_alive()
    ]


def _never_ready(self: httpx.Client, *args: object, **kwargs: object) -> httpx.Response:
    raise httpx.TransportError("planted: the health probe never succeeds in this test")


@pytest.mark.parametrize("preset", [True, False], ids=["preset", "unset"])
def test_the_environment_is_identical_after_start_and_close(
    preset: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key in service._ENV_KEYS:
        if preset:
            monkeypatch.setenv(key, PRESET[key])
        else:
            monkeypatch.delenv(key, raising=False)
    before = dict(os.environ)
    with service.start(str(tmp_path / "onedoor.db"), approval_ttl_seconds=60) as svc:
        assert os.environ["ONEDOOR_APPROVAL_TTL"] == "60"
        assert svc.base_url.startswith("http://127.0.0.1:")
    assert dict(os.environ) == before
    assert _service_threads() == []


def test_a_startup_timeout_stops_its_thread_and_restores_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key in service._ENV_KEYS:
        monkeypatch.setenv(key, PRESET[key])
    monkeypatch.setattr(httpx.Client, "get", _never_ready)
    before = dict(os.environ)
    with pytest.raises(RuntimeError, match="did not come up"):
        with service.start(str(tmp_path / "onedoor.db"), startup_timeout_seconds=0.2):
            pass  # pragma: no cover
    assert _service_threads() == [], "the timed-out service's thread is still running"
    assert dict(os.environ) == before


class _Closable:
    def close(self) -> None:
        pass


class _ServerThatIgnoresExit:
    should_exit = False


def test_stopping_fails_loudly_when_the_thread_does_not_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "STOP_TIMEOUT_SECONDS", 0.1)
    release = threading.Event()
    stuck = threading.Thread(target=release.wait, daemon=True)
    stuck.start()
    svc = service.RunningService(
        base_url="http://127.0.0.1:1",
        db_path="unused.db",
        decide=_Closable(),  # type: ignore[arg-type]
        admin=_Closable(),  # type: ignore[arg-type]
        _server=_ServerThatIgnoresExit(),  # type: ignore[arg-type]
        _thread=stuck,
    )
    try:
        with pytest.raises(RuntimeError, match="did not stop within 0.1s"):
            svc.close()
    finally:
        release.set()
        stuck.join(timeout=5)
