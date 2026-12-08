"""The sign-in HTTP surface (design note 014, section 3): `/setup`,
`/signin`, `/signout`, and the pre-setup gate that redirects every other
route to `/setup` until the first account exists.
"""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from onedoor.accounts import AccountStore, RateLimiter, SetupCode
from onedoor.studio import server
from onedoor.ui.auth import install_auth_routes, install_pre_setup_gate
from onedoor.ui.backoff import Backoff
from onedoor.ui.cookies import csrf_cookie_name, session_cookie_name

PORT = 8787
SESSION_COOKIE = session_cookie_name(PORT)
CSRF_COOKIE = csrf_cookie_name(PORT)


@pytest.fixture
def state(tmp_path):
    st = server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    try:
        yield st
    finally:
        st.close()


@pytest.fixture
def accounts_store(state) -> AccountStore:
    return AccountStore(state.studio)


@pytest.fixture
def setup_code() -> SetupCode:
    return SetupCode.generate()


def _bare_app(accounts_store: AccountStore, setup_code: SetupCode) -> FastAPI:
    """Just the auth routes -- no Studio routes, no pre-setup gate. Most
    tests below want exactly this, so the gate's own behavior gets its own
    dedicated tests instead of being incidentally exercised everywhere."""
    app = FastAPI()
    install_auth_routes(app, port=PORT, accounts_store=accounts_store, setup_code=setup_code)
    return app


def _extract_csrf(html: str) -> str:
    m = re.search(r"name='csrf_token' value='([^']+)'", html)
    assert m is not None, "no csrf_token field in the rendered form"
    return m.group(1)


# --- /setup --------------------------------------------------------------------------


def test_setup_page_renders_a_form_with_a_csrf_cookie(accounts_store, setup_code) -> None:
    client = TestClient(_bare_app(accounts_store, setup_code))
    resp = client.get("/setup")
    assert resp.status_code == 200
    assert CSRF_COOKIE in resp.cookies
    assert "name='code'" in resp.text


def test_setup_with_the_right_code_creates_the_admin_and_signs_in(
    accounts_store, setup_code
) -> None:
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/setup")
    token = _extract_csrf(page.text)

    resp = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "alice",
            "password": "correct horse battery staple",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    assert SESSION_COOKIE in resp.cookies
    account = accounts_store.get("alice")
    assert account is not None
    assert account.role == "admin"


def test_setup_with_the_wrong_code_is_refused_and_creates_no_account(
    accounts_store, setup_code
) -> None:
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/setup")
    token = _extract_csrf(page.text)

    resp = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": "not-the-real-code",
            "username": "alice",
            "password": "correct horse battery staple",
        },
    )
    assert resp.status_code == 403
    assert accounts_store.get("alice") is None


def test_setup_without_a_matching_csrf_cookie_is_refused(accounts_store, setup_code) -> None:
    client = TestClient(_bare_app(accounts_store, setup_code))
    client.get("/setup")  # sets the csrf cookie, but we submit a different token
    resp = client.post(
        "/setup",
        data={
            "csrf_token": "forged",
            "code": setup_code.code,
            "username": "alice",
            "password": "correct horse battery staple",
        },
    )
    assert resp.status_code == 403
    assert accounts_store.get("alice") is None


def test_setup_is_one_time_a_second_account_is_refused_once_one_exists(
    accounts_store, setup_code
) -> None:
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/setup")
    token = _extract_csrf(page.text)
    client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "alice",
            "password": "correct horse battery staple",
        },
    )

    resp = client.get("/setup", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/signin"


def test_setup_with_a_bad_password_does_not_burn_the_code(accounts_store, setup_code) -> None:
    """Review ask: a rejected password must not burn the code. Before this
    fix, `setup_submit` consumed the one-time code BEFORE validating the
    username/password, so a single typo cost the operator their only
    code and forced a restart of `onedoor ui` for a fresh one."""
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/setup")
    token = _extract_csrf(page.text)

    bad = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "alice",
            "password": "too-short",
        },
    )
    assert bad.status_code == 400
    assert accounts_store.get("alice") is None
    assert setup_code.expired() is False

    page = client.get("/setup")
    token = _extract_csrf(page.text)
    good = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "alice",
            "password": "correct horse battery staple",
        },
        follow_redirects=False,
    )
    assert good.status_code == 303
    assert accounts_store.get("alice") is not None


def test_setup_with_a_bad_username_does_not_burn_the_code_either(
    accounts_store, setup_code
) -> None:
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/setup")
    token = _extract_csrf(page.text)

    bad = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "Not Valid!",
            "password": "correct horse battery staple",
        },
    )
    assert bad.status_code == 400
    assert accounts_store.get("alice") is None

    page = client.get("/setup")
    token = _extract_csrf(page.text)
    good = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "alice",
            "password": "correct horse battery staple",
        },
        follow_redirects=False,
    )
    assert good.status_code == 303
    assert accounts_store.get("alice") is not None


def test_setup_restores_the_code_when_create_raises_too_busy_after_consuming_it(
    accounts_store, setup_code, monkeypatch
) -> None:
    """Review ask: the setup code must not be burned when `create()`
    raises `TooBusy` AFTER the code was already consumed -- nothing was
    ever written to the database in that case (the hash-capacity gate
    refused before `create()`'s own write), so a retry with the SAME
    code is the first attempt that actually succeeds, not a reuse."""
    from onedoor.accounts import TooBusy

    real_create = accounts_store.create
    calls = {"n": 0}

    def _flaky_create(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TooBusy("simulated hashing-capacity refusal")
        return real_create(*args, **kwargs)

    monkeypatch.setattr(accounts_store, "create", _flaky_create)
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/setup")
    token = _extract_csrf(page.text)

    busy = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "alice",
            "password": "correct horse battery staple",
        },
    )
    assert busy.status_code == 503
    assert accounts_store.get("alice") is None

    page = client.get("/setup")
    token = _extract_csrf(page.text)
    good = client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "alice",
            "password": "correct horse battery staple",
        },
        follow_redirects=False,
    )
    assert good.status_code == 303
    assert accounts_store.get("alice") is not None
    assert calls["n"] == 2


# --- /signin -------------------------------------------------------------------------


def test_signin_with_the_right_password_succeeds(accounts_store, setup_code) -> None:
    accounts_store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/signin")
    token = _extract_csrf(page.text)

    resp = client.post(
        "/signin",
        data={"csrf_token": token, "username": "alice", "password": "correct horse battery staple"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    assert SESSION_COOKIE in resp.cookies


def test_signin_with_the_wrong_password_is_refused(accounts_store, setup_code) -> None:
    accounts_store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/signin")
    token = _extract_csrf(page.text)

    resp = client.post(
        "/signin", data={"csrf_token": token, "username": "alice", "password": "wrong"}
    )
    assert resp.status_code == 401
    assert SESSION_COOKIE not in resp.cookies


def test_signin_without_a_matching_csrf_cookie_is_refused(accounts_store, setup_code) -> None:
    accounts_store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    client = TestClient(_bare_app(accounts_store, setup_code))
    client.get("/signin")
    resp = client.post(
        "/signin",
        data={
            "csrf_token": "forged",
            "username": "alice",
            "password": "correct horse battery staple",
        },
    )
    assert resp.status_code == 403


def test_signin_already_signed_in_redirects_to_root_instead_of_the_form(
    accounts_store, setup_code
) -> None:
    accounts_store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/signin")
    token = _extract_csrf(page.text)
    client.post(
        "/signin",
        data={"csrf_token": token, "username": "alice", "password": "correct horse battery staple"},
    )
    resp = client.get("/signin", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"


def test_signin_backoff_refuses_rapid_repeats_against_one_username(
    accounts_store, setup_code
) -> None:
    accounts_store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    backoff = Backoff(cap_seconds=60.0)
    app = FastAPI()
    install_auth_routes(
        app,
        port=PORT,
        accounts_store=accounts_store,
        setup_code=setup_code,
        signin_backoff=backoff,
        rate_limiter=RateLimiter(capacity=1000, period=1.0),  # isolate the per-username path
    )
    client = TestClient(app)
    page = client.get("/signin")
    token = _extract_csrf(page.text)

    first = client.post(
        "/signin", data={"csrf_token": token, "username": "alice", "password": "wrong"}
    )
    assert first.status_code == 401

    second = client.post(
        "/signin",
        data={"csrf_token": token, "username": "alice", "password": "correct horse battery staple"},
    )
    assert second.status_code == 429, (
        "a second attempt immediately after a failure must be throttled"
    )


def test_signin_backoff_is_per_username_not_global(accounts_store, setup_code) -> None:
    accounts_store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    accounts_store.create("bob", b"correct horse battery staple", role="viewer", actor="cli")
    backoff = Backoff(cap_seconds=60.0)
    app = FastAPI()
    install_auth_routes(
        app,
        port=PORT,
        accounts_store=accounts_store,
        setup_code=setup_code,
        signin_backoff=backoff,
        rate_limiter=RateLimiter(capacity=1000, period=1.0),
    )
    client = TestClient(app)
    page = client.get("/signin")
    token = _extract_csrf(page.text)

    client.post("/signin", data={"csrf_token": token, "username": "alice", "password": "wrong"})
    resp = client.post(
        "/signin",
        data={"csrf_token": token, "username": "bob", "password": "correct horse battery staple"},
        follow_redirects=False,
    )
    assert resp.status_code == 303, "bob's own attempt must not be throttled by alice's failure"


def test_global_rate_limit_refuses_once_exhausted(accounts_store, setup_code) -> None:
    """Capacity 1: the first POST (to /signin) consumes it regardless of
    its own outcome, so the very next POST (to /setup, a DIFFERENT route
    sharing the SAME global limiter) must be refused before the limiter
    even looks at what it's for."""
    app = FastAPI()
    install_auth_routes(
        app,
        port=PORT,
        accounts_store=accounts_store,
        setup_code=setup_code,
        rate_limiter=RateLimiter(capacity=1, period=60.0),
    )
    client = TestClient(app)
    page = client.get("/signin")
    token = _extract_csrf(page.text)

    first = client.post(
        "/signin", data={"csrf_token": token, "username": "nobody", "password": "whatever12"}
    )
    assert first.status_code == 401  # consumed the one slot, failing for its own reason

    page = client.get("/setup")
    token = _extract_csrf(page.text)
    resp = client.post(
        "/setup",
        data={"csrf_token": token, "code": "x", "username": "a", "password": "x" * 12},
    )
    assert resp.status_code == 429


# --- cookie shape ----------------------------------------------------------------------


def test_the_session_cookie_is_httponly_strict_and_not_secure(accounts_store, setup_code) -> None:
    accounts_store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    client = TestClient(_bare_app(accounts_store, setup_code))
    page = client.get("/signin")
    token = _extract_csrf(page.text)
    resp = client.post(
        "/signin",
        data={"csrf_token": token, "username": "alice", "password": "correct horse battery staple"},
        follow_redirects=False,
    )
    set_cookie_header = resp.headers.get("set-cookie", "")
    assert SESSION_COOKIE in set_cookie_header
    assert "httponly" in set_cookie_header.lower()
    assert "samesite=strict" in set_cookie_header.lower()
    assert "secure" not in set_cookie_header.lower()


# --- /signout ------------------------------------------------------------------------


def test_signout_clears_the_session(accounts_store, setup_code) -> None:
    accounts_store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    app = FastAPI()

    from onedoor.ui.sessions import SessionStore

    sessions = SessionStore()
    install_auth_routes(
        app, port=PORT, accounts_store=accounts_store, setup_code=setup_code, sessions=sessions
    )
    client = TestClient(app)
    page = client.get("/signin")
    token = _extract_csrf(page.text)
    client.post(
        "/signin",
        data={"csrf_token": token, "username": "alice", "password": "correct horse battery staple"},
    )
    session_id = client.cookies.get(SESSION_COOKIE)
    assert session_id is not None
    session = sessions.get(session_id)
    assert session is not None

    resp = client.post("/signout", data={"csrf_token": session.csrf_token}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/signin"
    assert sessions.get(session_id) is None


# --- the pre-setup gate, against the REAL Studio app ----------------------------------


def test_the_pre_setup_gate_redirects_every_other_route_before_any_account_exists(
    state, accounts_store, setup_code
) -> None:
    app = server.create_app(state)
    install_auth_routes(app, port=PORT, accounts_store=accounts_store, setup_code=setup_code)
    install_pre_setup_gate(app, accounts_store=accounts_store)
    client = TestClient(app)

    resp = client.get("/drafts", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/setup"

    # /setup itself is the only route that stays reachable.
    assert client.get("/setup").status_code == 200


def test_signin_itself_redirects_to_setup_before_any_account_exists(
    state, accounts_store, setup_code
) -> None:
    """No credential could ever work before the first account exists, so
    `/signin` is not exempt from the pre-setup gate either -- it must not
    render a form that can only ever refuse."""
    app = server.create_app(state)
    install_auth_routes(app, port=PORT, accounts_store=accounts_store, setup_code=setup_code)
    install_pre_setup_gate(app, accounts_store=accounts_store)
    client = TestClient(app)

    resp = client.get("/signin", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/setup"


def test_the_pre_setup_gate_stops_blocking_once_the_first_account_exists(
    state, accounts_store, setup_code
) -> None:
    app = server.create_app(state)
    install_auth_routes(app, port=PORT, accounts_store=accounts_store, setup_code=setup_code)
    install_pre_setup_gate(app, accounts_store=accounts_store)
    client = TestClient(app)

    page = client.get("/setup")
    token = _extract_csrf(page.text)
    client.post(
        "/setup",
        data={
            "csrf_token": token,
            "code": setup_code.code,
            "username": "alice",
            "password": "correct horse battery staple",
        },
    )

    resp = client.get("/drafts", follow_redirects=False)
    assert resp.status_code == 200, (
        "an existing Studio route must work again once an account exists"
    )
