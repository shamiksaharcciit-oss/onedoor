"""A Studio app behind sign-in and the role gate, as `onedoor ui` serves it, for tests.

From onedoor 0.16 the Studio's ratify routes answer only a signed-in session. A test that
ratifies over HTTP wraps its app here: the same two installs `onedoor ui`'s UX process
makes, with one admin account and its session cookie already set, so no test has to
drive the sign-in form. `tests/ui/test_ratify_authenticated.py` builds the same app and
tests the sign-in itself.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from onedoor.accounts import AccountStore, SetupCode
from onedoor.ui.auth import install_auth_routes
from onedoor.ui.cookies import session_cookie_name
from onedoor.ui.role_gate import install_role_gate
from onedoor.ui.sessions import SessionStore

PORT = 8787
USERNAME = "alice"


def signed_in_client(app: Any, state: Any) -> TestClient:
    """`app` with sign-in and the role gate installed, and a client signed in as an admin."""
    accounts_store = AccountStore(state.studio)
    accounts_store.create(USERNAME, b"alices-password-12-chars", role="admin", actor="setup")
    sessions = SessionStore()
    install_auth_routes(
        app,
        port=PORT,
        accounts_store=accounts_store,
        setup_code=SetupCode.generate(),
        sessions=sessions,
    )
    install_role_gate(app, port=PORT, sessions=sessions, accounts_store=accounts_store)
    client = TestClient(app)
    session = sessions.create(username=USERNAME, role="admin")
    client.cookies.set(session_cookie_name(PORT), session.session_id)
    return client
