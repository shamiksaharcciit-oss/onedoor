"""The engage-only kill-switch control (design note 014, section 4 / slice
8), through the real combined app (Studio's routes, sign-in, and the role
gate) -- admin-only, step-up (password re-entry) the same shape create/
rotate on the key-management screen already require, and the actual call
to the service stubbed here (this app has no real service process behind
it) so these stay fast, in-process tests; the real cross-process call is
proven once, for real, in `test_launcher_end_to_end.py`.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from onedoor.accounts import AccountStore, RateLimiter, SetupCode
from onedoor.studio import server
from onedoor.ui import killswitch_routes
from onedoor.ui.auth import install_auth_routes
from onedoor.ui.backoff import Backoff
from onedoor.ui.cookies import session_cookie_name
from onedoor.ui.killswitch_routes import install_killswitch_routes
from onedoor.ui.role_gate import install_role_gate
from onedoor.ui.sessions import SessionStore

PORT = 8788
SESSION_COOKIE = session_cookie_name(PORT)
ADMIN_PASSWORD = b"correct-horse-battery-staple"


def _app_and_state(
    tmp_path,
    *,
    engage_key: str | None = "the-engage-key",
    rate_limiter: RateLimiter | None = None,
    step_up_backoff: Backoff | None = None,
):
    state = server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    accounts_store = AccountStore(state.studio)
    accounts_store.create("alice", ADMIN_PASSWORD, role="admin", actor="setup")
    accounts_store.create("bob", b"bobs-password-also-12-chars", role="operator", actor="setup")
    sessions = SessionStore()
    app = server.create_app(state)
    install_auth_routes(
        app,
        port=PORT,
        accounts_store=accounts_store,
        setup_code=SetupCode.generate(),
        sessions=sessions,
    )
    install_killswitch_routes(
        app,
        accounts_store=accounts_store,
        service_base_url="http://127.0.0.1:0",  # never actually dialed in this file
        engage_key=engage_key,
        rate_limiter=rate_limiter,
        step_up_backoff=step_up_backoff,
    )
    install_role_gate(app, port=PORT, sessions=sessions, accounts_store=accounts_store)
    return app, state, sessions, accounts_store


def _extract_csrf_from_state(html: str) -> str:
    m = re.search(r"name='csrf_token' value='([^']+)'", html)
    assert m is not None, "no csrf_token field on the /state page -- expected the engage form"
    return m.group(1)


def test_an_admin_session_sees_the_engage_control(tmp_path) -> None:
    app, state, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        resp = client.get("/state")
        assert resp.status_code == 200
        assert "/state/engage" in resp.text
    finally:
        state.close()


def test_a_demoted_admins_session_loses_the_engage_control_on_the_next_request(
    tmp_path,
) -> None:
    """Review ask: role_gate hands handlers the REFRESHED role, not the
    role a session cached at sign-in -- before this fix, `/state`'s own
    `can_engage` read `session.role` directly, which role_gate's rebuilt
    session object did not touch, so a demoted admin kept seeing the
    Engage form (though role_gate's own route-level check already
    refused an admin-only POST from that same session -- this is about
    what a role-wide route like `/state` sees, not route access itself)."""
    app, state, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        first = client.get("/state")
        assert first.status_code == 200
        assert "/state/engage" in first.text

        accounts_store.set_role("alice", "operator", actor="test")

        second = client.get("/state")
        assert second.status_code == 200
        assert "/state/engage" not in second.text
    finally:
        state.close()


def test_an_operator_session_does_not_see_the_engage_control(tmp_path) -> None:
    app, state, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="bob", role="operator")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        resp = client.get("/state")
        assert resp.status_code == 200
        assert "/state/engage" not in resp.text
    finally:
        state.close()


def test_engaging_requires_the_right_step_up_password(tmp_path, monkeypatch) -> None:
    called = False

    def _never_called(**_kwargs):
        nonlocal called
        called = True
        return True, ""

    monkeypatch.setattr(killswitch_routes, "_engage_via_service", _never_called)
    app, state, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf_from_state(client.get("/state").text)

        resp = client.post(
            "/state/engage",
            data={"csrf_token": csrf, "password": "wrong-password"},
            follow_redirects=False,
        )
        assert resp.status_code == 403
        assert called is False
    finally:
        state.close()


def test_step_up_backoff_refuses_rapid_repeats_against_one_username(tmp_path, monkeypatch) -> None:
    """Review ask: step-up password checks (keys create/rotate, engage)
    use a per-username `Backoff` -- found missing entirely before this
    fix. Shares the test shape `test_key_routes.py` uses for its own
    identical throttle on the SAME two routers' step-up check."""
    called = False

    def _never_called(**_kwargs):
        nonlocal called
        called = True
        return True, ""

    monkeypatch.setattr(killswitch_routes, "_engage_via_service", _never_called)
    backoff = Backoff(cap_seconds=60.0)
    app, state, sessions, accounts_store = _app_and_state(
        tmp_path, rate_limiter=RateLimiter(capacity=1000, period=1.0), step_up_backoff=backoff
    )
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf_from_state(client.get("/state").text)

        first = client.post(
            "/state/engage", data={"csrf_token": csrf, "password": "wrong-password"}
        )
        assert first.status_code == 403

        second = client.post(
            "/state/engage",
            data={"csrf_token": csrf, "password": ADMIN_PASSWORD.decode("utf-8")},
        )
        assert second.status_code == 403
        assert "too many attempts" in second.text
        assert called is False
    finally:
        state.close()


def test_step_up_global_rate_limit_refuses_once_exhausted(tmp_path, monkeypatch) -> None:
    called = False

    def _never_called(**_kwargs):
        nonlocal called
        called = True
        return True, ""

    monkeypatch.setattr(killswitch_routes, "_engage_via_service", _never_called)
    app, state, sessions, accounts_store = _app_and_state(
        tmp_path, rate_limiter=RateLimiter(capacity=1, period=60.0), step_up_backoff=Backoff()
    )
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf_from_state(client.get("/state").text)

        first = client.post(
            "/state/engage", data={"csrf_token": csrf, "password": "wrong-password"}
        )
        assert first.status_code == 403

        second = client.post(
            "/state/engage",
            data={"csrf_token": csrf, "password": ADMIN_PASSWORD.decode("utf-8")},
        )
        assert second.status_code == 403
        assert "too many attempts" in second.text
        assert called is False
    finally:
        state.close()


def test_engaging_with_the_wrong_csrf_token_is_refused(tmp_path, monkeypatch) -> None:
    called = False

    def _never_called(**_kwargs):
        nonlocal called
        called = True
        return True, ""

    monkeypatch.setattr(killswitch_routes, "_engage_via_service", _never_called)
    app, state, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        resp = client.post(
            "/state/engage",
            data={"csrf_token": "not-the-real-token", "password": ADMIN_PASSWORD.decode("utf-8")},
            follow_redirects=False,
        )
        assert resp.status_code == 403
        assert called is False
    finally:
        state.close()


def test_an_operator_session_is_refused_not_just_hidden(tmp_path) -> None:
    """roles.py states the engage control is admin-only -- checked
    directly against the real route, not just inferred from it being
    absent from an operator's own rendered page."""
    app, state, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="bob", role="operator")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        resp = client.post(
            "/state/engage",
            data={"csrf_token": "whatever", "password": "whatever"},
            follow_redirects=False,
        )
        assert resp.status_code == 403
    finally:
        state.close()


def test_engaging_with_the_right_password_calls_the_service_and_redirects(
    tmp_path, monkeypatch
) -> None:
    seen: dict[str, object] = {}

    def _fake_engage(*, service_base_url: str, engage_key: str, timeout: float = 5.0):
        seen["service_base_url"] = service_base_url
        seen["engage_key"] = engage_key
        return True, ""

    monkeypatch.setattr(killswitch_routes, "_engage_via_service", _fake_engage)
    app, state, sessions, accounts_store = _app_and_state(tmp_path, engage_key="the-engage-key")
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf_from_state(client.get("/state").text)

        resp = client.post(
            "/state/engage",
            data={"csrf_token": csrf, "password": ADMIN_PASSWORD.decode("utf-8")},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/state"
        assert seen["engage_key"] == "the-engage-key"
    finally:
        state.close()


def test_the_service_refusing_the_call_is_shown_not_hidden(tmp_path, monkeypatch) -> None:
    def _fake_engage(**_kwargs):
        return False, "the service refused (403): key lacks admin role"

    monkeypatch.setattr(killswitch_routes, "_engage_via_service", _fake_engage)
    app, state, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf_from_state(client.get("/state").text)

        resp = client.post(
            "/state/engage",
            data={"csrf_token": csrf, "password": ADMIN_PASSWORD.decode("utf-8")},
            follow_redirects=False,
        )
        assert resp.status_code == 502
        assert "the service refused" in resp.text
    finally:
        state.close()


# --- _engage_via_service: no proxies ------------------------------------------------


def test_engage_via_service_ignores_http_proxy_and_reaches_the_real_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review ask: `_engage_via_service` must never honor `HTTP_PROXY`/
    `HTTPS_PROXY` from the environment -- the module-level
    `urllib.request.urlopen` does, by default. A real loopback HTTP
    server stands in for the service; `HTTP_PROXY` points at an address
    nothing listens on. Before the fix (the module-level `urlopen`), this
    request would have been sent to the bogus proxy address instead and
    failed; after the fix (an opener built with `ProxyHandler({})`), it
    reaches the real server directly and the proxy env var is never
    consulted at all."""
    import http.server
    import threading

    received: dict[str, object] = {}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's own naming
            length = int(self.headers.get("Content-Length", "0"))
            received["body"] = self.rfile.read(length)
            received["authorization"] = self.headers.get("Authorization")
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: object) -> None:  # pragma: no cover - quiets stderr
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[0], server.server_address[1]
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")

        ok, detail = killswitch_routes._engage_via_service(
            service_base_url=f"http://{host}:{port}",
            engage_key="the-engage-key",
            timeout=5.0,
        )
        assert ok is True, detail
        assert received.get("authorization") == "Bearer the-engage-key"
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_with_no_engage_key_configured_the_route_refuses_cleanly(tmp_path) -> None:
    app, state, sessions, accounts_store = _app_and_state(tmp_path, engage_key=None)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = session.csrf_token

        resp = client.post(
            "/state/engage",
            data={"csrf_token": csrf, "password": ADMIN_PASSWORD.decode("utf-8")},
            follow_redirects=False,
        )
        assert resp.status_code == 503
    finally:
        state.close()
