"""Playwright proof that sign-in actually works end to end, Chromium,
Firefox, and WebKit alike (design note 014, section 6): the cookie flags
section 3 sets are a cross-browser question, not an implementation detail
of one engine, so this proves it against three REAL browser engines,
never a stand-in for one. A pinned, test-only dependency (the `playwright`
extra); every test here skips cleanly if the package or its browser
binaries are not installed, rather than failing an ordinary `pytest -q`
run for every other contributor.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from onedoor.ui.launcher import _ensure_enforcer_migrated, _ux_env  # noqa: E402

ENGINES = ("chromium", "firefox", "webkit")

_SETUP_CODE_RE = re.compile(r"setup code: (\S+)")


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


@pytest.fixture(scope="module")
def browsers_available() -> None:
    """Skip the whole file, cleanly, if the browser binaries themselves
    were never installed (`playwright install`) -- the package alone is
    not enough to actually launch anything."""
    try:
        with sync_api.sync_playwright() as p:
            for name in ENGINES:
                browser = getattr(p, name).launch()
                browser.close()
    except Exception as exc:  # pragma: no cover - exercised only when binaries are absent
        pytest.skip(f"playwright browser binaries not available: {exc}")


class _UxServer:
    def __init__(self, port: int, setup_code: str) -> None:
        self.port = port
        self.setup_code = setup_code
        self.base_url = f"http://127.0.0.1:{port}"


@pytest.fixture
def ux_server(tmp_path: Path, browsers_available: None):
    db_path = str(tmp_path / "enforcer.db")
    studio_db_path = str(tmp_path / "studio.db")
    # The exact call the real launcher makes before spawning either child --
    # not a workaround (see test_launcher_migration.py).
    _ensure_enforcer_migrated(db_path)

    port = _free_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "onedoor.ui._ux_entry",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            db_path,
            "--studio-db",
            studio_db_path,
        ],
        env=_ux_env(dict(os.environ)),
        stderr=subprocess.PIPE,
        text=True,
    )

    code_holder: dict[str, str] = {}
    lines: list[str] = []

    def _drain() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            lines.append(line)
            m = _SETUP_CODE_RE.search(line)
            if m:
                code_holder["code"] = m.group(1)

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()

    try:
        assert _wait_for_port(port), "the UX did not come up in time"
        deadline = time.monotonic() + 5.0
        while "code" not in code_holder and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "code" in code_holder, f"never saw a setup code on stderr: {''.join(lines)}"
        yield _UxServer(port, code_holder["code"])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        reader.join(timeout=2)


def _create_admin_via_the_real_browser(
    page, server: _UxServer, *, username: str, password: str
) -> None:
    page.goto(f"{server.base_url}/setup")
    page.fill("input[name='code']", server.setup_code)
    page.fill("input[name='username']", username)
    page.fill("input[name='password']", password)
    page.click("button[type='submit']")
    page.wait_for_load_state("networkidle")


@pytest.mark.parametrize("engine_name", ENGINES)
def test_setup_then_signed_in_cookie_survives_a_reload(
    ux_server: _UxServer, engine_name: str
) -> None:
    """The actual sign-in happy path, driven by a real browser, each
    engine in turn: create the admin through the real `/setup` form, land
    signed in, and stay signed in across a fresh navigation -- proving the
    session cookie the server set is the one the browser is actually
    sending back, not just a header this process rendered."""
    with sync_api.sync_playwright() as p:
        browser = getattr(p, engine_name).launch()
        try:
            page = browser.new_page()
            _create_admin_via_the_real_browser(
                page, ux_server, username="alice", password="correct horse battery staple"
            )
            # setup_submit redirects to "/", and Studio's own existing "/" route
            # redirects on to "/drafts" -- both 303s, both real, landing here.
            assert page.url == f"{ux_server.base_url}/drafts"

            cookies = page.context.cookies()
            session_cookies = [c for c in cookies if c["name"].startswith("onedoor_session_")]
            assert len(session_cookies) == 1
            cookie = session_cookies[0]
            assert cookie["httpOnly"] is True
            assert cookie["secure"] is False
            if engine_name != "webkit":
                assert cookie["sameSite"] == "Strict"
            # else: Playwright's own WebKit cookie introspection reports
            # `sameSite: None` for EVERY cookie regardless of what the
            # server actually sent -- confirmed directly against the raw
            # Set-Cookie header, which does say `SameSite=Strict`
            # (test_the_session_cookie_is_httponly_strict_and_not_secure,
            # tests/ui/test_auth.py). A tooling limitation in reading the
            # attribute back, not a behavioral claim about WebKit itself,
            # and not something this test should paper over by skipping
            # the check silently -- stated here instead.

            # A real reload, same browser context: the cookie the browser holds is
            # what makes this work, not anything the test injected.
            page.goto(f"{ux_server.base_url}/drafts")
            assert "drafts" in page.url
        finally:
            browser.close()


def test_httponly_means_a_real_browser_s_own_javascript_cannot_read_the_session_cookie(
    ux_server: _UxServer,
) -> None:
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            _create_admin_via_the_real_browser(
                page, ux_server, username="alice", password="correct horse battery staple"
            )
            visible_to_js = page.evaluate("document.cookie")
            assert "onedoor_session_" not in visible_to_js
        finally:
            browser.close()


def test_a_wrong_password_shows_an_error_and_sets_no_session_cookie(ux_server: _UxServer) -> None:
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            setup_page = browser.new_page()
            _create_admin_via_the_real_browser(
                setup_page, ux_server, username="alice", password="correct horse battery staple"
            )

            # A FRESH context: its own empty cookie jar, never the one
            # setup_page just signed in -- otherwise /signin would redirect
            # straight past the form, since it is already signed in.
            attempt_page = browser.new_context().new_page()
            attempt_page.goto(f"{ux_server.base_url}/signin")
            attempt_page.fill("input[name='username']", "alice")
            attempt_page.fill("input[name='password']", "the wrong password")
            attempt_page.click("button[type='submit']")
            attempt_page.wait_for_load_state("networkidle")
            assert "wrong username or password" in attempt_page.content()
            assert not [
                c
                for c in attempt_page.context.cookies()
                if c["name"].startswith("onedoor_session_")
            ]
        finally:
            browser.close()


def test_the_setup_code_redeems_exactly_once(ux_server: _UxServer) -> None:
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            setup_page = browser.new_page()
            _create_admin_via_the_real_browser(
                setup_page, ux_server, username="alice", password="correct horse battery staple"
            )

            # A fresh, never-signed-in context: /setup is gone now that an
            # account exists, and this proves THAT, not "already signed in
            # cascades past it too" (setup_page would, which is a different,
            # also-true fact this test is not about).
            fresh_page = browser.new_context().new_page()
            fresh_page.goto(f"{ux_server.base_url}/setup")
            assert fresh_page.url == f"{ux_server.base_url}/signin"
        finally:
            browser.close()
