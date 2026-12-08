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

from fastapi.testclient import TestClient

from onedoor.accounts import AccountStore, SetupCode
from onedoor.studio import server
from onedoor.ui import killswitch_routes
from onedoor.ui.auth import install_auth_routes
from onedoor.ui.cookies import session_cookie_name
from onedoor.ui.killswitch_routes import install_killswitch_routes
from onedoor.ui.role_gate import install_role_gate
from onedoor.ui.sessions import SessionStore

PORT = 8788
SESSION_COOKIE = session_cookie_name(PORT)
ADMIN_PASSWORD = b"correct-horse-battery-staple"


def _app_and_state(tmp_path, *, engage_key: str | None = "the-engage-key"):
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
    )
    install_role_gate(app, port=PORT, sessions=sessions)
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
