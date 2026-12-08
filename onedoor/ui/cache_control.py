"""`Cache-Control: no-store` on every response from the management UX
(design note 014). Found on review: nothing set this header at all --
a key's raw value (`onedoor.ui.key_routes`'s "shown once, never again"
screen) and a form's own CSRF token both went out with no cache
directive, leaving a browser free to cache either on disk under its own
default policy. `no-store` is the strictest directive HTTP defines: never
cache this response, in memory or on disk, under any condition.

Applied to every response, not only the ones known to carry a secret --
a blanket rule a future route cannot forget to add, rather than a
per-route opt-in a future route can forget.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - resolved by the type checker, not at runtime
    from fastapi import FastAPI


def install_no_store_headers(app: FastAPI) -> FastAPI:
    from collections.abc import Awaitable, Callable

    from fastapi import Request
    from fastapi.responses import Response

    @app.middleware("http")
    async def _no_store(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
