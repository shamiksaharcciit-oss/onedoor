"""Spawns `onedoor ui`'s two real child processes (not stand-ins) and proves
the UX actually answers HTTP, with the Host/Origin guard installed, before
tearing both down. Slow relative to the rest of this slice's tests (two real
uvicorn boots) -- kept to exactly one case; the pieces each have their own
fast unit tests elsewhere in this directory, including the migration fix
(`test_launcher_migration.py`), which this test now uses for real rather
than working around.
"""

from __future__ import annotations

import os
import socket
import subprocess
import time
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


def test_the_ux_child_answers_http_with_the_rebinding_guard_installed(
    tmp_path: Path,
) -> None:
    from onedoor.ui.launcher import _ensure_enforcer_migrated, _service_env, _spawn, _ux_env

    policies_path = tmp_path / "policies.yaml"
    policies_path.write_text("policies: []\n", encoding="utf-8")
    db_path = str(tmp_path / "enforcer.db")
    studio_db_path = str(tmp_path / "studio.db")
    # The exact call `run_ui` makes before spawning either child -- not a
    # workaround. The service and the UX both touch the SAME enforcer db on
    # startup; migrating it here once, synchronously, before either process
    # exists is what makes starting both at once against a brand-new file
    # safe (see `onedoor/ui/launcher.py` and `test_launcher_migration.py`).
    _ensure_enforcer_migrated(db_path)

    service_port = _free_port()
    ux_port = _free_port()
    base_env = dict(os.environ)

    service_proc = _spawn(
        "onedoor.ui._service_entry",
        [
            "--host",
            "127.0.0.1",
            "--port",
            str(service_port),
            "--db",
            db_path,
            "--policies",
            str(policies_path),
        ],
        _service_env(base_env),
    )
    ux_proc = _spawn(
        "onedoor.ui._ux_entry",
        [
            "--host",
            "127.0.0.1",
            "--port",
            str(ux_port),
            "--db",
            db_path,
            "--studio-db",
            studio_db_path,
        ],
        _ux_env(base_env),
    )
    try:
        assert _wait_for_port(ux_port), "the UX did not come up in time"
        assert _wait_for_port(service_port), "the service did not come up in time"

        # The legitimate request: right Host, no rebinding guard objection.
        req = urllib.request.Request(
            f"http://127.0.0.1:{ux_port}/policies",
            headers={"Host": f"127.0.0.1:{ux_port}"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200

        # A forged Host is refused by the guard this slice installs, not by
        # Studio's own routing (which would 404, not 400).
        req = urllib.request.Request(
            f"http://127.0.0.1:{ux_port}/policies",
            headers={"Host": "evil.example"},
        )
        try:
            urllib.request.urlopen(req, timeout=10)
            raise AssertionError("expected the forged Host to be refused")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    finally:
        service_proc.terminate()
        ux_proc.terminate()
        try:
            service_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            service_proc.kill()
        try:
            ux_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            ux_proc.kill()
