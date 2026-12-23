"""The Host/Origin DNS-rebinding defense `onedoor ui` installs on both of its
own listeners (design note 014, section 4 / v3 amendment 1).

A loopback bind alone does not stop a page an operator's browser already has
open from being re-pointed at the local listener after the fact (classic DNS
rebinding) -- the listener itself has to refuse what the bind refusal can't
see. Every request's `Host` header must equal exactly `127.0.0.1:<port>` or
`localhost:<port>`, whichever this listener is actually bound to; anything
else is refused before routing, on BOTH listeners, unconditionally.

Origin is where the two listeners' own threat models diverge, and
`require_origin` (default `True`) is what lets one function serve both
honestly rather than picking one rule and quietly being wrong for the
other caller. The UX is reached by a browser carrying a session cookie --
the real credential there is "whichever origin the browser itself
believes it is," so a MISSING `Origin` on a state-changing request is
refused exactly as a mismatched one is (`require_origin=True`, the
original and still-default behavior): a browser always sets this header
itself, never a page's own script, so a cookie tossed by another process
sharing this same loopback address's cookie jar can never forge a
matching one. The service is reached by a bearer key -- curl, an SDK, an
agent -- and NONE of those legitimately send `Origin` at all; that header
is a browser-only concept. Requiring it there would refuse every ordinary
caller the bearer-key API exists for, which is exactly the bug a real
decide-key request with no `Origin` header, refused 400, surfaced (design
note 014, slice 8's own review). `onedoor.ui._service_entry` installs this
guard with `require_origin=False`: `Host` is still checked, unconditionally,
and a PRESENT-but-mismatched `Origin` is still refused (a forged header is
still a forged header) -- only an ABSENT one is let through, because
absence is the normal, honest shape of the very callers this API is for.

This wraps an app rather than living inside `onedoor.service.app.create_app`
or `onedoor.studio.server.create_app` directly: the service stays usable
standalone (`uvicorn onedoor.service.app:create_app --factory`) exactly as
documented, and neither app is changed by anything `onedoor ui` adds for
its own combined listeners. (`python -m onedoor.studio`, the Studio's
standalone launcher, was retired in 0.16.)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - resolved by the type checker, not at runtime
    from fastapi import FastAPI, Request
    from fastapi.responses import Response

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_ALLOWED_HOST_NAMES = ("127.0.0.1", "localhost", "[::1]")
"""Found on review: `onedoor.studio.server.require_loopback` accepts
`::1` (its own docstring says so: "a deployer can choose `::1` over
`127.0.0.1`"), but this list never did -- a listener actually bound to
`::1` would refuse EVERY real request, since a browser or client
connecting to `http://[::1]:<port>/` sends `Host: [::1]:<port>` (RFC
3986's bracket notation for a literal IPv6 address), which never
matched anything here. `[::1]` is already the correctly bracketed form
`f"{name}:{port}"` below needs for the `Host` header, and `f"http://
{host}"` needs for `Origin` -- no special-casing required beyond
listing it."""


def expected_hosts(port: int) -> frozenset[str]:
    """The exact `Host` header values this listener accepts, for this port."""
    return frozenset(f"{name}:{port}" for name in _ALLOWED_HOST_NAMES)


def expected_origins(port: int) -> frozenset[str]:
    """The exact `Origin` header values a state-changing request may carry,
    for this port. `http://` only -- 0.14 is loopback-only (no TLS mode
    exists yet); a later TLS mode would need its own `https://` entries,
    not a change to this function's own meaning."""
    return frozenset(f"http://{host}" for host in expected_hosts(port))


def install_rebinding_guard(app: FastAPI, *, port: int, require_origin: bool = True) -> FastAPI:
    """Wrap `app` with the Host/Origin checks above, for the exact `port`
    this listener will bind. Returns `app` (mutated in place, via
    `app.middleware`), so a caller can chain this with other setup.

    `require_origin=True` (the default, used by the UX): a state-changing
    request with no `Origin` header is refused exactly like a mismatched
    one. `require_origin=False` (the service, via `_service_entry`): a
    MISSING `Origin` is let through -- the bearer-key API's own ordinary
    callers (curl, an SDK, an agent) never send one -- but a PRESENT,
    mismatched `Origin` is still refused either way; `require_origin` only
    changes what an absent header means, never what a wrong one means.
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
            if origin is None and not require_origin:
                return await call_next(request)
            if origin not in origins:
                return JSONResponse(
                    status_code=400,
                    content={
                        "detail": (f"refused: Origin {origin!r} does not match this listener")
                    },
                )
        return await call_next(request)

    return app
