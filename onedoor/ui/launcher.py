"""`onedoor ui` -- spawns the service and the management UX as two separate
OS processes (design note 014, section 2 / v3 amendment 1), prints the UX's
URL, and opens it in the system browser.

Two separate OS processes, not two listeners sharing one process: the
boundary that keeps a decide key from ever rewriting policy is a process
boundary today (`onedoor.service` vs `onedoor.studio`), and this launcher
keeps it one rather than collapsing it into threads or tasks for
convenience. The UX child's own environment is built fresh for it, never
inherited wholesale from this process -- it never carries
`ONEDOOR_DECIDE_KEYS` or `ONEDOOR_ADMIN_KEYS`, even when this process's own
environment does.

This process also migrates the enforcer db exactly once, synchronously,
before spawning either child. The service and Studio both bring up their
own enforcer db when run standalone, and starting both at once against the
same brand-new file is a real race (`sqlite3.OperationalError: duplicate
column name`, since each sees no migration applied yet and both run it).
Migrating here first, before either child exists, removes the race by
construction rather than by timing: the service's own later `Database(...)
.init()` call finds everything already applied and does nothing, and the
UX never calls `.init()` on the enforcer db at all (see
`onedoor/ui/_ux_entry.py`). The same race still exists for two independently
started standalone launchers (`uvicorn onedoor.service.app:create_app` and
`python -m onedoor.studio` against the same fresh file at once) -- out of
scope here, carried as a backlog item.
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import webbrowser

DECIDE_ADMIN_ENV_VARS = ("ONEDOOR_DECIDE_KEYS", "ONEDOOR_ADMIN_KEYS")


def _service_env(base_env: dict[str, str]) -> dict[str, str]:
    """The service child's own environment: a full copy of the parent's.
    It legitimately needs `ONEDOOR_DECIDE_KEYS`/`ONEDOOR_ADMIN_KEYS` --
    deciding, and only deciding, is its whole job."""
    return dict(base_env)


def _ux_env(base_env: dict[str, str]) -> dict[str, str]:
    """The UX child's own environment: built from a copy of the parent's,
    with `ONEDOOR_DECIDE_KEYS`/`ONEDOOR_ADMIN_KEYS` always removed, even if
    present. The UX edits policy and ratifies; it must never be able to
    decide, and a leaked UX process must never be able to mint a decide-role
    bearer token it was never given."""
    env = dict(base_env)
    for key in DECIDE_ADMIN_ENV_VARS:
        env.pop(key, None)
    return env


def _ensure_enforcer_migrated(db_path: str) -> list[str]:
    """Apply any pending enforcer-db migrations, once, before either child
    exists. Idempotent: a db already fully migrated returns `[]`."""
    from onedoor.store.db import Database

    return Database(db_path).init()


def _spawn(module: str, args: list[str], env: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-m", module, *args], env=env)


def _wait_for_port(host: str, port: int, *, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def run_ui(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onedoor ui")
    parser.add_argument("--db", default="onedoor.db")
    parser.add_argument("--studio-db", default="studio.db")
    parser.add_argument("--key-store-db", default=None)
    parser.add_argument("--policies", default="config/policies.yaml")
    parser.add_argument("--service-host", default="127.0.0.1")
    parser.add_argument("--service-port", type=int, default=8099)
    parser.add_argument("--host", default="127.0.0.1", help="the UX listener")
    parser.add_argument("--port", type=int, default=8787, help="the UX listener")
    parser.add_argument("--no-browser", action="store_true", help="print the URL; never open one")
    args = parser.parse_args(argv)

    _ensure_enforcer_migrated(args.db)

    # Resolved once, here, and passed EXPLICITLY to both children -- the
    # same default-from---db convention `onedoor.ui._ux_entry` and
    # `onedoor.service.app.EngineState` each fall back to on their own,
    # but resolving it in exactly one place is what guarantees both
    # children agree on the same file even if either default ever
    # changed independently.
    key_store_db = args.key_store_db or args.db + ".keys"

    base_env = dict(os.environ)
    service_proc = _spawn(
        "onedoor.ui._service_entry",
        [
            "--host",
            args.service_host,
            "--port",
            str(args.service_port),
            "--db",
            args.db,
            "--policies",
            args.policies,
            "--key-store-db",
            key_store_db,
        ],
        _service_env(base_env),
    )
    ux_proc = _spawn(
        "onedoor.ui._ux_entry",
        [
            "--host",
            args.host,
            "--port",
            str(args.port),
            "--db",
            args.db,
            "--studio-db",
            args.studio_db,
            "--key-store-db",
            key_store_db,
        ],
        _ux_env(base_env),
    )

    try:
        if not _wait_for_port(args.host, args.port):
            print("onedoor ui: the UX did not come up in time", file=sys.stderr)
            service_proc.terminate()
            ux_proc.terminate()
            return 1
        url = f"http://{args.host}:{args.port}/"
        print(f"onedoor ui: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        while True:
            if service_proc.poll() is not None:
                ux_proc.terminate()
                return service_proc.returncode or 0
            if ux_proc.poll() is not None:
                service_proc.terminate()
                return ux_proc.returncode or 0
            time.sleep(0.2)
    except KeyboardInterrupt:
        service_proc.terminate()
        ux_proc.terminate()
        return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] != "ui":
        print("usage: onedoor ui [options]", file=sys.stderr)
        return 2
    return run_ui(argv[1:])


if __name__ == "__main__":  # pragma: no cover - exercised via the console script
    raise SystemExit(main())
