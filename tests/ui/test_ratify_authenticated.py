"""The ceremony, through the REAL combined app (Studio's routes plus
sign-in and the role gate): an authenticated session ratifies as itself,
design note 014, section 5 -- no declared-string fallback, the ceremony
page asks for nothing further, and the receipt (and its rendering) names
the authenticated user, never a session note.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from onedoor.accounts import AccountStore, SetupCode
from onedoor.guardrail import policy_loader
from onedoor.guardrail.models import Bounds, Policy, Tier
from onedoor.studio import server
from onedoor.ui.auth import install_auth_routes
from onedoor.ui.cookies import session_cookie_name
from onedoor.ui.role_gate import install_role_gate
from onedoor.ui.sessions import SessionStore

PORT = 8787
SESSION_COOKIE = session_cookie_name(PORT)


def _app_and_state(tmp_path):
    state = server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    policy_loader.upsert(
        state.enforcer,
        Policy(
            action_type="demo.restore",
            tier=Tier.AUTO,
            dry_run=False,
            compensating_command="demo.restore",
            bounds=Bounds(strict_params=False),
        ),
    )
    accounts_store = AccountStore(state.studio)
    accounts_store.create("alice", b"alices-password-12-chars", role="admin", actor="setup")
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
    install_role_gate(app, port=PORT, sessions=sessions, accounts_store=accounts_store)
    return app, state, sessions


def _open_draft(client: TestClient) -> str:
    response = client.post(
        "/drafts",
        content=b"title=over+http",
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return response.headers["location"].rsplit("/", 1)[-1]


def test_the_ceremony_page_offers_no_session_note_when_authenticated(tmp_path) -> None:
    app, state, sessions = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        draft_id = _open_draft(client)
        page = client.get(f"/drafts/{draft_id}/ratify")
        assert page.status_code == 200
        assert "Ratifying as" in page.text
        assert "alice" in page.text
        assert 'name="session"' not in page.text
    finally:
        state.close()


def test_ratifying_authenticated_needs_no_session_field_and_records_the_user(tmp_path) -> None:
    app, state, sessions = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        draft_id = _open_draft(client)
        response = client.post(f"/drafts/{draft_id}/ratify")
        assert response.status_code == 200
        assert "signed in as alice" in response.text

        row = state.enforcer.execute(
            "SELECT ratified_by_session, ratified_by_user FROM ratifications ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        assert row["ratified_by_session"] is None
        assert row["ratified_by_user"] == "alice"
    finally:
        state.close()


def test_an_operator_session_is_sufficient_to_ratify(tmp_path) -> None:
    """Design note 014, section 3: ratify is operator's own distinguishing
    capability -- admin is not required. Authoring the draft itself is
    admin-only (an operator approves what someone else prepared), so the
    draft is opened by an admin session and ratified by a separate
    operator one -- the two-person shape this table encodes."""
    app, state, sessions = _app_and_state(tmp_path)
    try:
        admin_session = sessions.create(username="alice", role="admin")
        admin_client = TestClient(app)
        admin_client.cookies.set(SESSION_COOKIE, admin_session.session_id)
        draft_id = _open_draft(admin_client)

        operator_session = sessions.create(username="bob", role="operator")
        operator_client = TestClient(app)
        operator_client.cookies.set(SESSION_COOKIE, operator_session.session_id)
        response = operator_client.post(f"/drafts/{draft_id}/ratify")
        assert response.status_code == 200
        assert "signed in as bob" in response.text
    finally:
        state.close()


def test_the_legacy_route_also_records_the_authenticated_user_not_a_session(tmp_path) -> None:
    app, state, sessions = _app_and_state(tmp_path)
    try:
        session = sessions.create(username="alice", role="admin")
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, session.session_id)

        draft_id = _open_draft(client)
        response = client.post(f"/draft/{draft_id}/ratify")
        assert response.status_code == 200
        body = response.json()
        assert body["ratified_by_user"] == "alice"
        assert body["ratified_by_session"] is None
    finally:
        state.close()


def test_the_legacy_route_still_needs_a_session_when_unauthenticated(tmp_path) -> None:
    """No regression against the deprecated launcher's own unauthenticated
    callers: no session cookie at all means role_gate itself already
    refuses with 401 before the route body ever runs (the draft need not
    even be real -- the gate runs first)."""
    app, state, _sessions = _app_and_state(tmp_path)
    try:
        client = TestClient(app)
        response = client.post("/draft/nonexistent-draft/ratify", params={"session": "desk-1"})
        assert response.status_code == 401
    finally:
        state.close()
