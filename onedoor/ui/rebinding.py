"""The Host/Origin DNS-rebinding defense `onedoor ui` installs on both of its
own listeners (design note 014, section 4 / v3 amendment 1).

A loopback bind alone does not stop a page an operator's browser already has
open from being re-pointed at the local listener after the fact (classic DNS
rebinding) -- the listener itself has to refuse what the bind refusal can't
see. Every request's `Host` header must equal exactly `127.0.0.1:<port>` or
`localhost:<port>`, whichever this listener is actually bound to; anything
else is refused before routing. Every state-changing request (every POST,
PUT, PATCH or DELETE) additionally requires an `Origin` header present and
exactly matching that same origin -- a browser sets `Origin` itself, never a
page's own script, so a cookie tossed by another process sharing this same
loopback address's cookie jar can never forge a matching one.

This wraps an app rather than living inside `onedoor.service.app.create_app`
or `onedoor.studio.server.create_app` directly: those two remain usable
standalone (`uvicorn onedoor.service.app:create_app --factory`,
`python -m onedoor.studio`) exactly as documented today, unaffected by
anything `onedoor ui` adds for its own combined listeners.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - resolved by the type checker, not at runtime
    from fastapi import FastAPI, Request
    from fastapi.responses import Response

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_ALLOWED_HOST_NAMES = ("127.0.0.1", "localhost")


def expected_hosts(port: int) -> frozenset[str]:
    """The exact `Host` header values this listener accepts, for this port."""
    return frozenset(f"{name}:{port}" for name in _ALLOWED_HOST_NAMES)


def expected_origins(port: int) -> frozenset[str]:
    """The exact `Origin` header values a state-changing request may carry,
    for this port. `http://` only -- 0.14 is loopback-only (no TLS mode
    exists yet); a later TLS mode would need its own `https://` entries,
    not a change to this function's own meaning."""
    return frozenset(f"http://{host}" for host in expected_hosts(port))


def install_rebinding_guard(app: FastAPI, *, port: int) -> FastAPI:
    """Wrap `app` with the Host/Origin checks above, for the exact `port`
    this listener will bind. Returns `app` (mutated in place, via
    `app.middleware`), so a caller can chain this with other setup.
    """
    hosts = expected_hosts(port)
    origins = expected_origins(port)

    @app.middleware("http")
    async def _rebinding_guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        from fastapi.responses import JSONResponse

        host = request.headers.get("host", "")
        if host not in hosts:
            return JSONResponse(
                status_code=400,
                content={"detail": f"refused: Host {host!r} does not match this listener"},
            )
        if request.method in _STATE_CHANGING_METHODS:
            origin = request.headers.get("origin")
            if origin not in origins:
                return JSONResponse(
                    status_code=400,
                    content={
                        "detail": (f"refused: Origin {origin!r} does not match this listener")
                    },
                )
        return await call_next(request)

    return app
