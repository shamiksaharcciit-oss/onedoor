"""Spawns `onedoor ui`'s two real child processes (not stand-ins) and proves
the UX actually answers HTTP, with the Host/Origin guard installed, before
tearing both down. Slow relative to the rest of this slice's tests (two real
uvicorn boots) -- kept to exactly one case; the pieces each have their own
fast unit tests elsewhere in this directory, including the migration fix
(`test_launcher_migration.py`), which this test now uses for real rather
than working around.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import socket
import subprocess
import sys
import threading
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


_SETUP_CODE_RE = re.compile(r"setup code: (\S+)")


def _read_setup_code(proc: subprocess.Popen[str], *, timeout: float = 20.0) -> str:
    """Reads the UX child's own stderr, in a background thread, until the
    one line `onedoor.ui._ux_entry` prints the setup code on (or the
    timeout elapses) -- the real server keeps running after printing it,
    so this cannot simply `communicate()`, which would wait for exit."""
    found: list[str] = []

    def _reader() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            m = _SETUP_CODE_RE.search(line)
            if m:
                found.append(m.group(1))
                return

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    assert found, "the UX child never printed a setup code to stderr"
    return found[0]


def test_engaging_the_kill_switch_from_the_ux_reaches_the_real_service(tmp_path: Path) -> None:
    """The real slice-8 flow, end to end: `onedoor.ui.launcher` mints one
    engage-only credential and hands it to both real child processes; a
    freshly set-up admin signs in, re-enters their password on `/state`,
    and the service's OWN `/v1/health` (read directly, never trusting the
    UX's own say-so) shows the switch now engaged. Slow, like the other
    case in this file -- kept to exactly one, the real cross-process proof
    the fast, stubbed-service tests in `test_killswitch_routes.py`
    deliberately do not attempt.
    """
    from onedoor.ui.launcher import (
        ENGAGE_ENV_VAR,
        _engage_key,
        _ensure_enforcer_migrated,
        _service_env,
        _spawn,
        _ux_env,
    )

    policies_path = tmp_path / "policies.yaml"
    policies_path.write_text("policies: []\n", encoding="utf-8")
    db_path = str(tmp_path / "enforcer.db")
    studio_db_path = str(tmp_path / "studio.db")
    _ensure_enforcer_migrated(db_path)

    service_port = _free_port()
    ux_port = _free_port()
    base_env = dict(os.environ)
    engage_key = _engage_key(base_env)
    service_env = _service_env(base_env)
    service_env[ENGAGE_ENV_VAR] = engage_key
    ux_env = _ux_env(base_env)
    ux_env[ENGAGE_ENV_VAR] = engage_key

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
        service_env,
    )
    ux_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "onedoor.ui._ux_entry",
            "--host",
            "127.0.0.1",
            "--port",
            str(ux_port),
            "--db",
            db_path,
            "--studio-db",
            studio_db_path,
            "--service-host",
            "127.0.0.1",
            "--service-port",
            str(service_port),
        ],
        env=ux_env,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        setup_code = _read_setup_code(ux_proc)
        assert _wait_for_port(ux_port), "the UX did not come up in time"
        assert _wait_for_port(service_port), "the service did not come up in time"

        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        ux_url = f"http://127.0.0.1:{ux_port}"
        # The rebinding guard (onedoor/ui/rebinding.py) requires a matching
        # Origin header on every state-changing request -- a real browser
        # sets this itself; this stdlib client has to set it explicitly.
        same_origin = {"Origin": ux_url}

        setup_page = opener.open(f"{ux_url}/setup", timeout=10).read().decode("utf-8")
        csrf = re.search(r"name='csrf_token' value='([^']+)'", setup_page)
        assert csrf is not None
        opener.open(
            urllib.request.Request(
                f"{ux_url}/setup",
                data=(
                    f"csrf_token={csrf.group(1)}&code={setup_code}"
                    "&username=alice&password=correct-horse-battery-staple"
                ).encode(),
                headers=same_origin,
                method="POST",
            ),
            timeout=10,
        ).read()

        state_page = opener.open(f"{ux_url}/state", timeout=10).read().decode("utf-8")
        engage_csrf = re.search(r"name='csrf_token' value='([^']+)'", state_page)
        assert engage_csrf is not None, "no engage form on /state for a freshly set-up admin"

        opener.open(
            urllib.request.Request(
                f"{ux_url}/state/engage",
                data=(
                    f"csrf_token={engage_csrf.group(1)}&password=correct-horse-battery-staple"
                ).encode(),
                headers=same_origin,
                method="POST",
            ),
            timeout=10,
        ).read()

        health = json.loads(
            urllib.request.urlopen(f"http://127.0.0.1:{service_port}/v1/health", timeout=10)
            .read()
            .decode("utf-8")
        )
        assert health["kill_switch"] is True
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
