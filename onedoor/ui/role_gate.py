"""Enforces `onedoor.ui.roles.ROUTE_ROLES` against every real request
(design note 014, section 3, slice 4). A route with no entry at all in
the table refuses (500) rather than defaulting open -- the same
fail-closed shape the table itself promises, applied for real rather
than only documented.

Matches the request's PATH TEMPLATE (e.g. `/drafts/{draft_id}`), not its
raw URL, using Starlette's own route-matching -- middleware added via
`@app.middleware("http")` runs OUTSIDE normal routing, so the resolved
route is not yet on `request.scope` at this point the way it would be
inside a dependency. Re-deriving it by walking `app.routes` and asking
each one `.matches(scope)` is what lets this gate read the SAME path
strings `onedoor.ui.roles.ROUTE_ROLES` is keyed by, rather than every
concrete `{draft_id}` value a route table could never enumerate.

Re-reads the account behind every session on every request, rather than
trusting the role a session cached at sign-in: a deactivated account's
session is dropped on its very next request, and a role change (made
through `onedoor.ui.key_routes` or the CLI) takes effect on its very
next request too -- both read from `AccountStore`, never from
`Session.role`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import MutableMapping
from typing import TYPE_CHECKING, Any

from onedoor.accounts import AccountStore
from onedoor.ui import roles
from onedoor.ui.cookies import session_cookie_name
from onedoor.ui.sessions import SessionStore

if TYPE_CHECKING:  # pragma: no cover - resolved by the type checker, not at runtime
    from fastapi import FastAPI
    from fastapi.responses import Response

try:
    from fastapi import Request
except ImportError:  # pragma: no cover - exercised by the extra being absent
    Request = object  # type: ignore[assignment,misc]

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _route_path_template(app: FastAPI, scope: MutableMapping[str, Any]) -> str | None:
    """The path TEMPLATE of whichever registered route matches `scope`,
    or `None` if nothing does (a genuine 404 -- not this gate's concern;
    it is let through to FastAPI's own routing to say so)."""
    from starlette.routing import Match

    for route in app.routes:
        match, _ = route.matches(scope)
        if match == Match.FULL:
            return getattr(route, "path", None)
    return None


def install_role_gate(
    app: FastAPI, *, port: int, sessions: SessionStore, accounts_store: AccountStore
) -> FastAPI:
    from collections.abc import Awaitable, Callable

    from fastapi.responses import JSONResponse, RedirectResponse

    session_cookie = session_cookie_name(port)

    @app.middleware("http")
    async def _role_gate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        template = _route_path_template(app, request.scope)
        if template is None:
            return await call_next(request)  # a genuine 404; not this gate's concern

        try:
            required = roles.role_for(request.method, template)
        except roles.NoRouteTableEntry as exc:
            return JSONResponse(status_code=500, content={"detail": str(exc)})

        if required == roles.PUBLIC:
            return await call_next(request)
        assert isinstance(required, roles.Role)  # narrows past PUBLIC for the type checker

        session_id = request.cookies.get(session_cookie)
        session = sessions.get(session_id) if session_id else None
        account = accounts_store.get(session.username) if session is not None else None
        # Found on review: this used to trust `session.role`, cached at
        # sign-in time and never looked at again -- a role change or a
        # deactivation made after that moment had no effect on a session
        # already in hand until it aged out on its own (up to the absolute
        # timeout). Re-reading the account on every request means a
        # deactivated account's session is dropped on its very next request,
        # and a role change takes effect on its very next request too --
        # both read from the store, never from what the session happened to
        # cache when it was created.
        if session is not None and (account is None or not account.active):
            sessions.remove(session.session_id)
            session = None
            account = None

        if session is None:
            if request.method not in _STATE_CHANGING_METHODS:
                return RedirectResponse(url="/signin", status_code=303)
            return JSONResponse(status_code=401, content={"detail": "sign in required"})

        assert account is not None  # a live session always has a just-checked, active account
        if not roles.satisfies(account.role, required):
            return JSONResponse(status_code=403, content={"detail": "insufficient role"})

        # Found on review: a handler reading `session.role` directly (e.g.
        # `/state`'s own `can_engage`) saw the role cached at SIGN-IN time,
        # the same staleness this gate's own account re-read above already
        # fixed for the ROLE-GATE'S OWN check -- a demoted admin still saw
        # the Engage control on `/state` until signing out and back in, even
        # though role_gate itself would already refuse an admin-only POST
        # from that same session. Rebuilding the session with the just-read
        # `account.role` before handing it to the route means every reader
        # of `request.state.onedoor_session.role` sees the live role too,
        # not only this gate's own check.
        request.state.onedoor_session = dataclasses.replace(session, role=account.role)
        return await call_next(request)

    return app
