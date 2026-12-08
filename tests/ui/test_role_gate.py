"""`install_role_gate` enforces `onedoor.ui.roles.ROUTE_ROLES` against
real requests (design note 014, section 3, slice 4): fails closed for an
unmapped route, refuses an unauthenticated or under-privileged request,
and lets a sufficiently-privileged session through -- the legacy ratify
route included, at the same role as its replacement.
"""

from __future__ import annotations

import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient

from onedoor.accounts import AccountStore, SetupCode
from onedoor.studio import server
from onedoor.ui.auth import install_auth_routes, install_pre_setup_gate
from onedoor.ui.cookies import session_cookie_name
from onedoor.ui.role_gate import install_role_gate
from onedoor.ui.sessions import SessionStore

PORT = 8787
SESSION_COOKIE = session_cookie_name(PORT)


def _app(tmp_path):
    state = server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    accounts_store = AccountStore(state.studio)
    sessions = SessionStore()
    app = server.create_app(state)
    install_auth_routes(
        app,
        port=PORT,
        accounts_store=accounts_store,
        setup_code=SetupCode.generate(),
        sessions=sessions,
    )
    install_role_gate(app, port=PORT, sessions=sessions, accounts_store=accounts_store)
    return app, state, sessions, accounts_store


def _signed_in_client(
    app: FastAPI, sessions: SessionStore, accounts_store: AccountStore, *, role: str
) -> TestClient:
    """Found on review: role_gate now re-reads the account behind every
    session rather than trusting `Session.role` -- a session minted
    directly, as every test here does to skip a real sign-in, needs a
    real, active, same-role account behind it too, or role_gate would
    treat it as a session whose account vanished and drop it."""
    username = f"a-{role}"
    if accounts_store.get(username) is None:
        accounts_store.create(username, b"a-twelve-char-password", role=role, actor="test")
    client = TestClient(app)
    session = sessions.create(username=username, role=role)
    client.cookies.set(SESSION_COOKIE, session.session_id)
    return client


def test_unauthenticated_get_to_a_viewer_route_redirects_to_signin(tmp_path) -> None:
    app, state, _sessions, _accounts_store = _app(tmp_path)
    try:
        client = TestClient(app)
        resp = client.get("/drafts", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/signin"
    finally:
        state.close()


def test_unauthenticated_post_to_an_admin_route_is_refused_401(tmp_path) -> None:
    app, state, _sessions, _accounts_store = _app(tmp_path)
    try:
        client = TestClient(app)
        resp = client.post("/drafts", data={"title": "x"})
        assert resp.status_code == 401
    finally:
        state.close()


def test_a_viewer_session_may_read_but_not_author_a_draft(tmp_path) -> None:
    app, state, sessions, accounts_store = _app(tmp_path)
    try:
        client = _signed_in_client(app, sessions, accounts_store, role="viewer")
        assert client.get("/drafts").status_code == 200
        resp = client.post("/drafts", data={"title": "x"})
        assert resp.status_code == 403
    finally:
        state.close()


def test_an_operator_session_may_ratify_but_not_author_a_draft(tmp_path) -> None:
    app, state, sessions, accounts_store = _app(tmp_path)
    try:
        client = _signed_in_client(app, sessions, accounts_store, role="operator")
        resp = client.post("/drafts", data={"title": "x"})
        assert resp.status_code == 403

        # The ratify route itself: reaches past the ROLE check (it may still
        # 404/refuse for its own reasons -- there is no real draft here --
        # but it must never be 403).
        ratify_resp = client.post("/drafts/nonexistent-draft/ratify")
        assert ratify_resp.status_code != 403
    finally:
        state.close()


def test_an_admin_session_may_author_and_also_reaches_operator_and_viewer_routes(tmp_path) -> None:
    app, state, sessions, accounts_store = _app(tmp_path)
    try:
        client = _signed_in_client(app, sessions, accounts_store, role="admin")
        assert client.get("/drafts").status_code == 200
        assert client.post("/drafts", data={"title": "x"}).status_code in (200, 303)
        ratify_resp = client.post("/drafts/nonexistent-draft/ratify")
        assert ratify_resp.status_code != 403
    finally:
        state.close()


def test_public_routes_stay_reachable_regardless_of_session(tmp_path) -> None:
    app, state, _sessions, _accounts_store = _app(tmp_path)
    try:
        client = TestClient(app)
        assert client.get("/signin").status_code == 200
    finally:
        state.close()


def test_the_legacy_ratify_route_enforces_the_same_role_as_its_replacement(tmp_path) -> None:
    app, state, sessions, accounts_store = _app(tmp_path)
    try:
        viewer = _signed_in_client(app, sessions, accounts_store, role="viewer")
        legacy_as_viewer = viewer.post("/draft/nonexistent-draft/ratify", params={"session": "x"})
        modern_as_viewer = viewer.post("/drafts/nonexistent-draft/ratify")
        assert legacy_as_viewer.status_code == 403
        assert modern_as_viewer.status_code == 403

        operator = _signed_in_client(app, sessions, accounts_store, role="operator")
        legacy_as_operator = operator.post(
            "/draft/nonexistent-draft/ratify", params={"session": "x"}
        )
        modern_as_operator = operator.post("/drafts/nonexistent-draft/ratify")
        assert legacy_as_operator.status_code != 403
        assert modern_as_operator.status_code != 403
    finally:
        state.close()


def test_an_unmapped_route_fails_closed_with_500_not_open(tmp_path) -> None:
    """A fresh, minimal app with one deliberately-unmapped route, isolated
    from the real Studio route table so this proves the GATE's own
    fail-closed behavior directly, independent of whether the real app
    happens to have a gap (test_roles.py's completeness test already
    guards that separately)."""
    app = FastAPI()
    sessions = SessionStore()
    # Never queried: the unmapped-route path returns 500 before any
    # session/account lookup runs at all, so a schema-less in-memory
    # connection is enough to satisfy the now-required parameter.
    accounts_store = AccountStore(sqlite3.connect(":memory:"))

    @app.get("/not-in-the-table")
    def _unmapped() -> dict[str, bool]:
        return {"reached": True}

    install_role_gate(app, port=PORT, sessions=sessions, accounts_store=accounts_store)
    client = TestClient(app)
    resp = client.get("/not-in-the-table")
    assert resp.status_code == 500


def test_a_deactivated_accounts_session_is_dropped_on_its_very_next_request(tmp_path) -> None:
    """Review ask: role_gate re-reads the account on every request --
    before this fix, a session cached `role` at sign-in time and nothing
    after that moment ever revisited it, so a deactivated account's
    existing session kept working until it aged out on its own."""
    app, state, sessions, accounts_store = _app(tmp_path)
    try:
        client = _signed_in_client(app, sessions, accounts_store, role="viewer")
        assert client.get("/drafts").status_code == 200

        accounts_store.deactivate("a-viewer", actor="test")

        resp = client.get("/drafts", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/signin"
    finally:
        state.close()


def test_role_gate_enforces_the_stores_role_not_the_sessions_cached_one(tmp_path) -> None:
    """Review ask: the role enforced comes from `AccountStore`, not from
    `Session.role` -- a role change made through the key-management
    screen (or the CLI) takes effect on the very next request against an
    EXISTING session, never requiring a fresh sign-in first."""
    app, state, sessions, accounts_store = _app(tmp_path)
    try:
        client = _signed_in_client(app, sessions, accounts_store, role="viewer")
        resp = client.post("/drafts", data={"title": "x"})
        assert resp.status_code == 403

        accounts_store.set_role("a-viewer", "admin", actor="test")

        resp = client.post("/drafts", data={"title": "x"})
        assert resp.status_code in (200, 303)
    finally:
        state.close()


def test_both_gates_together_redirect_to_setup_not_signin_before_any_account_exists(
    tmp_path,
) -> None:
    """The real deployed wiring (`onedoor/ui/_ux_entry.py`): role_gate
    installed BEFORE pre_setup_gate, so pre_setup_gate ends up outermost
    and gets the first and final say while no account exists at all --
    role_gate must never intercept first and redirect to /signin instead,
    which would still be a real screen reachable before setup, in letter
    if not in spirit.
    """
    state = server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    try:
        accounts_store = AccountStore(state.studio)
        sessions = SessionStore()
        app = server.create_app(state)
        install_auth_routes(
            app,
            port=PORT,
            accounts_store=accounts_store,
            setup_code=SetupCode.generate(),
            sessions=sessions,
        )
        # Same order _ux_entry.py uses, and in the same place in the file --
        # not incidental to getting this test to pass.
        install_role_gate(app, port=PORT, sessions=sessions, accounts_store=accounts_store)
        install_pre_setup_gate(app, accounts_store=accounts_store)

        client = TestClient(app)
        for path in ("/drafts", "/signin", "/history", "/state"):
            resp = client.get(path, follow_redirects=False)
            assert resp.status_code == 303, f"{path} did not redirect at all"
            assert resp.headers["location"] == "/setup", (
                f"{path} redirected to {resp.headers['location']!r}, not /setup"
            )
    finally:
        state.close()
