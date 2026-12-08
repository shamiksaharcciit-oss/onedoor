"""The key-management screen (design note 014, section 1 / slice 7):
create/rotate/revoke a service key through the real combined app (Studio's
routes, sign-in, and the role gate) -- step-up (password re-entry) for
create and rotate, none for revoke, admin-only even for operator sessions,
and a created/rotated key's raw value shown exactly once.
"""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from onedoor.accounts import AccountStore, RateLimiter, SetupCode
from onedoor.service import keys as key_fingerprint
from onedoor.service.key_store import KeyStore
from onedoor.service.key_store import open_store as open_key_store
from onedoor.studio import server
from onedoor.ui.auth import install_auth_routes
from onedoor.ui.backoff import Backoff
from onedoor.ui.cookies import session_cookie_name
from onedoor.ui.key_routes import install_key_routes
from onedoor.ui.role_gate import install_role_gate
from onedoor.ui.sessions import SessionStore

PORT = 8787
SESSION_COOKIE = session_cookie_name(PORT)
ADMIN_PASSWORD = b"correct-horse-battery-staple"


def _app_and_state(
    tmp_path,
    *,
    rate_limiter: RateLimiter | None = None,
    step_up_backoff: Backoff | None = None,
):
    state = server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    accounts_store = AccountStore(state.studio)
    accounts_store.create("alice", ADMIN_PASSWORD, role="admin", actor="setup")
    # `check_same_thread=False`, same reason `StudioState` needs it: the
    # TestClient runs a route handler in a different thread than this
    # fixture's own.
    key_store_conn = open_key_store(str(tmp_path / "keys.db"), check_same_thread=False)
    key_store = KeyStore(
        key_store_conn, secret=key_fingerprint.load_secret(str(tmp_path / "keys.db"))
    )
    sessions = SessionStore()
    app = server.create_app(state)
    install_auth_routes(
        app,
        port=PORT,
        accounts_store=accounts_store,
        setup_code=SetupCode.generate(),
        sessions=sessions,
        signin_backoff=step_up_backoff,
        rate_limiter=rate_limiter,
    )
    install_key_routes(
        app,
        accounts_store=accounts_store,
        key_store=key_store,
        audit_conn=state.studio,
        rate_limiter=rate_limiter,
        step_up_backoff=step_up_backoff,
    )
    install_role_gate(app, port=PORT, sessions=sessions, accounts_store=accounts_store)
    return app, state, key_store_conn, key_store, sessions, accounts_store


def _extract_csrf(html: str) -> str:
    m = re.search(r"name='csrf_token' value='([^']+)'", html)
    assert m is not None, "no csrf_token field in the rendered /keys page"
    return m.group(1)


def _extract_revealed_key(html: str) -> str:
    m = re.search(r"New key \(shown once, never again\): <code>([^<]+)</code>", html)
    assert m is not None, "no revealed key on the response page"
    return m.group(1)


def test_an_admin_session_sees_the_create_form(tmp_path) -> None:
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        resp = client.get("/keys")
        assert resp.status_code == 200
        assert "Create a key" in resp.text
    finally:
        key_store_conn.close()
        state.close()


def test_an_operator_session_is_refused_not_just_a_viewer(tmp_path) -> None:
    """roles.py states keys management is admin-only with no
    operator-level reading at all -- checked directly here, not just
    inferred from the generic role_gate test suite."""
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        accounts_store.create("bob", b"bobs-password-also-12-chars", role="operator", actor="setup")
        session = sessions.create(username="bob", role="operator")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        resp = client.get("/keys")
        assert resp.status_code == 403
    finally:
        key_store_conn.close()
        state.close()


def test_creating_a_key_requires_the_right_step_up_password(tmp_path) -> None:
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf(client.get("/keys").text)

        resp = client.post(
            "/keys",
            data={
                "csrf_token": csrf,
                "role": "decide",
                "label": "ci-runner",
                "password": "wrong-password",
            },
        )
        assert resp.status_code == 403
        assert key_store.list_all() == []
    finally:
        key_store_conn.close()
        state.close()


def test_a_step_up_failure_and_a_signin_failure_share_one_backoff(tmp_path) -> None:
    """Review ask: `/signin` and both step-up checks share ONE
    per-username `Backoff` (and one global `RateLimiter`) -- before this
    fix, `/signin` had its own, separate pair from step-up's, so a
    failure at one surface never counted against the other, even though
    both are the same password-guessing defense against the same
    account."""
    backoff = Backoff(cap_seconds=60.0)
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(
        tmp_path, rate_limiter=RateLimiter(capacity=1000, period=1.0), step_up_backoff=backoff
    )
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf(client.get("/keys").text)

        step_up_fail = client.post(
            "/keys",
            data={"csrf_token": csrf, "role": "decide", "label": "x", "password": "wrong"},
        )
        assert step_up_fail.status_code == 403

        signin_client = TestClient(app)
        signin_page = signin_client.get("/signin")
        signin_csrf = _extract_csrf(signin_page.text)
        signin_attempt = signin_client.post(
            "/signin",
            data={
                "csrf_token": signin_csrf,
                "username": "alice",
                "password": ADMIN_PASSWORD.decode("utf-8"),
            },
        )
        assert signin_attempt.status_code == 429
        assert "too many attempts" in signin_attempt.text
    finally:
        key_store_conn.close()
        state.close()


def test_step_up_backoff_refuses_rapid_repeats_against_one_username(tmp_path) -> None:
    """Review ask: step-up password checks use a per-username `Backoff` --
    found missing entirely before this fix, the one password-guessing
    surface in this process with no throttle of its own."""
    backoff = Backoff(cap_seconds=60.0)
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(
        tmp_path, rate_limiter=RateLimiter(capacity=1000, period=1.0), step_up_backoff=backoff
    )
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf(client.get("/keys").text)

        first = client.post(
            "/keys",
            data={"csrf_token": csrf, "role": "decide", "label": "x", "password": "wrong"},
        )
        assert first.status_code == 403

        second = client.post(
            "/keys",
            data={
                "csrf_token": csrf,
                "role": "decide",
                "label": "x",
                "password": ADMIN_PASSWORD.decode("utf-8"),
            },
        )
        assert second.status_code == 403
        assert "too many attempts" in second.text
        assert key_store.list_all() == []
    finally:
        key_store_conn.close()
        state.close()


def test_step_up_global_rate_limit_refuses_once_exhausted(tmp_path) -> None:
    """Review ask: step-up password checks use the global `RateLimiter`
    too -- a spray across many distinct usernames, which a per-username
    `Backoff` alone cannot catch."""
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(
        tmp_path, rate_limiter=RateLimiter(capacity=1, period=60.0), step_up_backoff=Backoff()
    )
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf(client.get("/keys").text)

        first = client.post(
            "/keys",
            data={"csrf_token": csrf, "role": "decide", "label": "x", "password": "wrong"},
        )
        assert first.status_code == 403

        second = client.post(
            "/keys",
            data={
                "csrf_token": csrf,
                "role": "decide",
                "label": "x",
                "password": ADMIN_PASSWORD.decode("utf-8"),
            },
        )
        assert second.status_code == 403
        assert "too many attempts" in second.text
        assert key_store.list_all() == []
    finally:
        key_store_conn.close()
        state.close()


def test_creating_a_key_with_the_right_password_shows_it_once_and_it_checks_true(
    tmp_path,
) -> None:
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf(client.get("/keys").text)

        resp = client.post(
            "/keys",
            data={
                "csrf_token": csrf,
                "role": "decide",
                "label": "ci-runner",
                "password": ADMIN_PASSWORD.decode("utf-8"),
            },
        )
        assert resp.status_code == 200
        raw_key = _extract_revealed_key(resp.text)
        assert key_store.check(raw_key, role="decide") is True

        # Reloading the page never shows it again.
        reload = client.get("/keys")
        assert "shown once" not in reload.text or raw_key not in reload.text
    finally:
        key_store_conn.close()
        state.close()


def test_creating_a_key_with_the_wrong_csrf_token_is_refused(tmp_path) -> None:
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        resp = client.post(
            "/keys",
            data={
                "csrf_token": "not-the-real-token",
                "role": "decide",
                "label": "ci-runner",
                "password": ADMIN_PASSWORD.decode("utf-8"),
            },
        )
        assert resp.status_code == 403
        assert key_store.list_all() == []
    finally:
        key_store_conn.close()
        state.close()


def test_rotating_with_the_wrong_password_leaves_the_old_key_untouched(tmp_path) -> None:
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf(client.get("/keys").text)
        create_resp = client.post(
            "/keys",
            data={
                "csrf_token": csrf,
                "role": "decide",
                "label": "ci-runner",
                "password": ADMIN_PASSWORD.decode("utf-8"),
            },
        )
        old_raw_key = _extract_revealed_key(create_resp.text)
        key_id = key_store.list_all()[0].key_id

        resp = client.post(
            f"/keys/{key_id}/rotate",
            data={"csrf_token": csrf, "password": "wrong-password"},
        )
        assert resp.status_code == 403
        assert key_store.check(old_raw_key, role="decide") is True
    finally:
        key_store_conn.close()
        state.close()


def test_rotating_with_the_right_password_revokes_the_old_key_and_shows_the_new_one(
    tmp_path,
) -> None:
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf(client.get("/keys").text)
        create_resp = client.post(
            "/keys",
            data={
                "csrf_token": csrf,
                "role": "decide",
                "label": "ci-runner",
                "password": ADMIN_PASSWORD.decode("utf-8"),
            },
        )
        old_raw_key = _extract_revealed_key(create_resp.text)
        key_id = key_store.list_all()[0].key_id

        resp = client.post(
            f"/keys/{key_id}/rotate",
            data={"csrf_token": csrf, "password": ADMIN_PASSWORD.decode("utf-8")},
        )
        assert resp.status_code == 200
        new_raw_key = _extract_revealed_key(resp.text)

        assert key_store.check(old_raw_key, role="decide") is False
        assert key_store.check(new_raw_key, role="decide") is True
    finally:
        key_store_conn.close()
        state.close()


def test_revoking_needs_no_password_and_takes_effect_immediately(tmp_path) -> None:
    app, state, key_store_conn, key_store, sessions, accounts_store = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)
        csrf = _extract_csrf(client.get("/keys").text)
        create_resp = client.post(
            "/keys",
            data={
                "csrf_token": csrf,
                "role": "decide",
                "label": "ci-runner",
                "password": ADMIN_PASSWORD.decode("utf-8"),
            },
        )
        raw_key = _extract_revealed_key(create_resp.text)
        key_id = key_store.list_all()[0].key_id

        resp = client.post(
            f"/keys/{key_id}/revoke",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert key_store.check(raw_key, role="decide") is False

        events = state.studio.execute(
            "SELECT event, actor FROM account_audit WHERE username = 'ci-runner' ORDER BY id"
        ).fetchall()
        assert [(r["event"], r["actor"]) for r in events][-1] == (
            "service key revoked (decide)",
            "alice",
        )
    finally:
        key_store_conn.close()
        state.close()
