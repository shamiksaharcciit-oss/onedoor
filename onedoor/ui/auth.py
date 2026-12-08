"""The sign-in HTTP surface (design note 014, section 3): `/setup`
(one-time, consumes the setup code to create the first admin account),
`/signin`, `/signout`. `install_auth_routes` adds these directly onto the
SAME FastAPI app `onedoor.studio.server.create_app` builds -- not a
second app, not a sub-mount -- so a later slice's role gating can wrap the
one route table this slice adds to.

Before any account exists, every route except `/setup` itself redirects
to it: design note 014, section 2, "no management screen is reachable
until the first admin account is created." This is a single binary gate
(does ANY account exist yet), not the full route-to-role table -- that
finer-grained mapping is a later slice's job once there is more than one
role to map.

CSRF: the pre-auth `/setup` and `/signin` forms use a double-submit
cookie (there is no session yet to hang a token off). Every authenticated
POST (`/signout`) instead carries the session's own CSRF token
(`onedoor.ui.sessions.Session.csrf_token`), submitted as a form field and
compared against the session the request's own cookie names -- not a
second cookie.
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

from onedoor.accounts import (
    AccountError,
    AccountStore,
    RateLimiter,
    SetupCode,
    TooBusy,
    validate_new_account,
)
from onedoor.ui.backoff import Backoff
from onedoor.ui.cookies import (
    clear_auth_cookie,
    csrf_cookie_name,
    session_cookie_name,
    set_auth_cookie,
)
from onedoor.ui.csrf import csrf_matches
from onedoor.ui.sessions import Session, SessionStore

if TYPE_CHECKING:  # pragma: no cover - resolved by the type checker, not at runtime
    from fastapi import FastAPI
    from fastapi.responses import Response

# `from __future__ import annotations` makes every annotation a STRING, and FastAPI
# resolves a ROUTE HANDLER's annotations against the MODULE's globals, not any
# function's own closure -- `onedoor/studio/server.py` already hit this for real (a
# `Request` imported only inside `create_app` read as an unresolvable query parameter,
# and every browser form POST 422'd). So `Request` lives at module scope here too,
# under its real name, not an alias.
try:
    from fastapi import Request
except ImportError:  # pragma: no cover - exercised by the extra being absent
    Request = object  # type: ignore[assignment,misc]

GLOBAL_RATE_LIMIT_CAPACITY = 20
GLOBAL_RATE_LIMIT_PERIOD_SECONDS = 1.0
"""A global cap shared by every caller to /setup and /signin combined --
the defense a per-username/per-key backoff structurally cannot provide,
since a spray across many distinct keys never repeats one of them often
enough for a per-key counter to see it coming (same reasoning as
`onedoor.accounts`'s own hashing `ConcurrencyGate`, applied here at the
route level instead of the hashing call itself)."""

SETUP_BACKOFF_KEY = "setup"

_EXEMPT_PATHS = frozenset({"/setup"})
"""`/signin` is deliberately NOT exempt: before any account exists, no
credential could ever work, so `/signin` must redirect to `/setup` the
same as every other route rather than render a form that can only ever
refuse. Caught on review -- this module's own docstring already stated
"every route except `/setup` itself redirects to it," but an earlier
draft of this set included `/signin` anyway, contradicting it."""


def _parse_form(body: bytes) -> dict[str, str]:
    fields = parse_qs(body.decode("utf-8"))
    return {k: v[0] for k, v in fields.items() if v}


def _page(title: str, body: str) -> str:
    from html import escape

    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{escape(title)}</title></head><body>{body}</body></html>"
    )


def _error_html(message: str) -> str:
    from html import escape

    return f"<p class='error'>{escape(message)}</p>"


def install_pre_setup_gate(app: FastAPI, *, accounts_store: AccountStore) -> FastAPI:
    """Before any account exists, every request not aimed at `/setup`
    itself is redirected there -- design note 014, section 2's own "no
    management screen is reachable until the first admin account is
    created." Installed separately from `install_auth_routes` so a caller
    that wants the routes without the gate (a test, say) can do that."""
    from collections.abc import Awaitable, Callable

    from fastapi.responses import RedirectResponse

    @app.middleware("http")
    async def _pre_setup_gate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path not in _EXEMPT_PATHS and not accounts_store.any_exist():
            return RedirectResponse(url="/setup", status_code=303)
        return await call_next(request)

    return app


def install_auth_routes(
    app: FastAPI,
    *,
    port: int,
    accounts_store: AccountStore,
    setup_code: SetupCode,
    sessions: SessionStore | None = None,
    signin_backoff: Backoff | None = None,
    setup_backoff: Backoff | None = None,
    rate_limiter: RateLimiter | None = None,
) -> FastAPI:
    from fastapi.responses import HTMLResponse, RedirectResponse

    sessions = sessions if sessions is not None else SessionStore()
    signin_backoff = signin_backoff if signin_backoff is not None else Backoff()
    setup_backoff = setup_backoff if setup_backoff is not None else Backoff()
    rate_limiter = (
        rate_limiter
        if rate_limiter is not None
        else RateLimiter(
            capacity=GLOBAL_RATE_LIMIT_CAPACITY, period=GLOBAL_RATE_LIMIT_PERIOD_SECONDS
        )
    )

    app.state.ui_sessions = sessions
    app.state.ui_accounts = accounts_store

    session_cookie = session_cookie_name(port)
    csrf_cookie = csrf_cookie_name(port)

    def _current_session(request: Request) -> Session | None:
        session_id = request.cookies.get(session_cookie)
        if session_id is None:
            return None
        return sessions.get(session_id)

    def _csrf_form(token: str) -> str:
        from html import escape

        return f"<input type='hidden' name='csrf_token' value='{escape(token)}'>"

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page() -> Any:
        if accounts_store.any_exist():
            return RedirectResponse(url="/signin", status_code=303)
        csrf_token = secrets.token_urlsafe(32)
        body = (
            "<h1>Set up the first admin account</h1>"
            f"<form method='post' action='/setup'>{_csrf_form(csrf_token)}"
            "<label>Setup code <input name='code' autocomplete='off'></label>"
            "<label>Username <input name='username' autocomplete='off'></label>"
            "<label>Password <input name='password' type='password'></label>"
            "<button type='submit'>Create admin account</button></form>"
        )
        response = HTMLResponse(content=_page("onedoor setup", body))
        set_auth_cookie(response, csrf_cookie, csrf_token)
        return response

    @app.post("/setup", response_class=HTMLResponse)
    async def setup_submit(request: Request) -> Any:
        if accounts_store.any_exist():
            return RedirectResponse(url="/signin", status_code=303)
        if not rate_limiter.allow():
            return HTMLResponse(
                content=_page("onedoor setup", _error_html("too many attempts; try again shortly")),
                status_code=429,
            )
        if not setup_backoff.ready(SETUP_BACKOFF_KEY):
            return HTMLResponse(
                content=_page("onedoor setup", _error_html("too many attempts; try again shortly")),
                status_code=429,
            )
        fields = _parse_form(await request.body())
        cookie_csrf = request.cookies.get(csrf_cookie)
        if not csrf_matches(fields.get("csrf_token"), cookie_csrf):
            return HTMLResponse(
                content=_page(
                    "onedoor setup", _error_html("the form expired; reload and try again")
                ),
                status_code=403,
            )
        code = fields.get("code", "")
        username = fields.get("username", "")
        password = fields.get("password", "").encode("utf-8")
        # Validated BEFORE the one-time code is consumed -- found on review: a
        # bad username or password used to burn a correct code anyway (the
        # code was consumed, then `accounts_store.create` below refused), so a
        # legitimate operator with one typo had no code left and had to
        # restart `onedoor ui` for a fresh one. Validating first means a
        # rejected password never costs the code at all.
        try:
            validate_new_account(username, password)
        except AccountError as exc:
            return HTMLResponse(
                content=_page("onedoor setup", _error_html(str(exc))), status_code=400
            )
        if not setup_code.consume(code):
            setup_backoff.record_failure(SETUP_BACKOFF_KEY)
            return HTMLResponse(
                content=_page(
                    "onedoor setup", _error_html("that setup code is wrong or has expired")
                ),
                status_code=403,
            )
        try:
            account = accounts_store.create(username, password, role="admin", actor="setup")
        except AccountError as exc:
            return HTMLResponse(
                content=_page("onedoor setup", _error_html(str(exc))), status_code=400
            )
        except TooBusy:
            # Found on review: the code was already consumed above, but
            # nothing was written to the database -- `_scrypt`'s own
            # `_HASH_GATE` refused before `create()`'s own `with
            # tx(...)` block ever opened. Restoring it means a legitimate
            # retry gets to use the SAME code rather than needing a
            # restart of `onedoor ui` for a fresh one, over a transient
            # hashing-capacity refusal that created nothing.
            setup_code.restore()
            return HTMLResponse(
                content=_page(
                    "onedoor setup", _error_html("too busy right now; try again shortly")
                ),
                status_code=503,
            )
        setup_backoff.record_success(SETUP_BACKOFF_KEY)
        session = sessions.create(username=account.username, role=account.role)
        response = RedirectResponse(url="/", status_code=303)
        set_auth_cookie(response, session_cookie, session.session_id)
        clear_auth_cookie(response, csrf_cookie)
        return response

    @app.get("/signin", response_class=HTMLResponse)
    def signin_page(request: Request) -> Any:
        if _current_session(request) is not None:
            return RedirectResponse(url="/", status_code=303)
        csrf_token = secrets.token_urlsafe(32)
        body = (
            "<h1>Sign in</h1>"
            f"<form method='post' action='/signin'>{_csrf_form(csrf_token)}"
            "<label>Username <input name='username' autocomplete='username'></label>"
            "<label>Password <input name='password' type='password' autocomplete='current-password'></label>"
            "<button type='submit'>Sign in</button></form>"
        )
        response = HTMLResponse(content=_page("onedoor sign-in", body))
        set_auth_cookie(response, csrf_cookie, csrf_token)
        return response

    @app.post("/signin", response_class=HTMLResponse)
    async def signin_submit(request: Request) -> Any:
        if not rate_limiter.allow():
            return HTMLResponse(
                content=_page(
                    "onedoor sign-in", _error_html("too many attempts; try again shortly")
                ),
                status_code=429,
            )
        fields = _parse_form(await request.body())
        cookie_csrf = request.cookies.get(csrf_cookie)
        if not csrf_matches(fields.get("csrf_token"), cookie_csrf):
            return HTMLResponse(
                content=_page(
                    "onedoor sign-in", _error_html("the form expired; reload and try again")
                ),
                status_code=403,
            )
        username = fields.get("username", "")
        password = fields.get("password", "").encode("utf-8")
        if not signin_backoff.ready(username):
            return HTMLResponse(
                content=_page(
                    "onedoor sign-in", _error_html("too many attempts; try again shortly")
                ),
                status_code=429,
            )
        try:
            account = accounts_store.verify_password(username, password)
        except TooBusy:
            return HTMLResponse(
                content=_page(
                    "onedoor sign-in", _error_html("too busy right now; try again shortly")
                ),
                status_code=503,
            )
        if account is None:
            signin_backoff.record_failure(username)
            return HTMLResponse(
                content=_page("onedoor sign-in", _error_html("wrong username or password")),
                status_code=401,
            )
        signin_backoff.record_success(username)
        session = sessions.create(username=account.username, role=account.role)
        response = RedirectResponse(url="/", status_code=303)
        set_auth_cookie(response, session_cookie, session.session_id)
        clear_auth_cookie(response, csrf_cookie)
        return response

    @app.post("/signout")
    async def signout(request: Request) -> Any:
        session = _current_session(request)
        if session is not None:
            fields = _parse_form(await request.body())
            if csrf_matches(fields.get("csrf_token"), session.csrf_token):
                sessions.remove(session.session_id)
        response = RedirectResponse(url="/signin", status_code=303)
        clear_auth_cookie(response, session_cookie)
        return response

    return app
