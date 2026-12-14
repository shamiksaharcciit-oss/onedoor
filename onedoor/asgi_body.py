"""Read a request's unread body before an early answer goes out.

An HTTP app may answer before it has read the request's body: a refusal (401, 403), a
redirect to sign in, a 404 or 405 from the router, a host check. The server then closes
the connection with the rest of the body unread. On Windows that close aborts the
connection, and a client still sending, or one whose answer is still in flight, can lose
the answer and see a reset in its place. onedoor's own console stand-in did exactly that
until it read bodies first; a test client saw an outage where a 409 had been sent.

`DrainUnreadBody` wraps an ASGI app. It acts only when the app starts its answer while
part of the request body is still unread:

- within `limit` bytes in all, the rest of the body is read, then the app's answer goes
  out unchanged;
- past `limit` (by `Content-Length`, or once the bytes seen pass it), reading stops and
  the app's answer goes out unchanged but for `Connection: close`;
- if the rest does not arrive within `wait_seconds` (a client that stalls), the answer
  goes out with `Connection: close` too.

The wrapper runs only inside a running asyncio event loop, as uvicorn gives; outside
one it refuses at once with a message saying so, rather than hang.

The wrapper never reads ahead of the app and never buffers: a route that reads its own
body reads it exactly as before, with no limit added. It wraps `receive`, so every piece
of the body is counted whoever reads it, and the limit is on the total seen.

**Why one read lock.** uvicorn advertises ASGI spec 2.3, under which Starlette's
`@app.middleware("http")` layers stream every answer while a `receive()` stays open to
notice a disconnect, and that open read takes body pieces too. So "a read is open" does
not mean the app is reading its body. Every read from the server goes through one lock:
at an early answer the wrapper reads the rest itself when no read is open, and waits for
the open read's progress when one is, never reading at the same time as anyone else.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

DEFAULT_LIMIT = 2 * 1024 * 1024
"""2 MiB: the limit for an app with no maximum request size of its own (none of onedoor's
apps has one), the same as the console stand-in in the tests."""

DEFAULT_WAIT_SECONDS = 30.0
"""How long an early answer waits for the rest of a body. uvicorn has no body-read
timeout of its own (its keep-alive timeout covers the time between requests), so 30 s.
Read when each request starts, so a test may shorten it."""


def _header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers") or []:
        if bytes(key).lower() == name:
            return bytes(value)
    return None


def _declared_length(scope: Scope) -> int | None:
    raw = _header(scope, b"content-length")
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


class DrainUnreadBody:
    """The wrapper. `limit`: the most body it lets an early answer wait for;
    `wait_seconds`: how long it waits (None: `DEFAULT_WAIT_SECONDS` at request time)."""

    def __init__(
        self, app: ASGIApp, limit: int = DEFAULT_LIMIT, wait_seconds: float | None = None
    ) -> None:
        self.app = app
        self.limit = limit
        self.wait_seconds = wait_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            raise RuntimeError(
                "DrainUnreadBody needs a running asyncio event loop, as uvicorn gives"
            ) from None
        wait = DEFAULT_WAIT_SECONDS if self.wait_seconds is None else self.wait_seconds
        await _Exchange(self.app, self.limit, wait, scope, receive, send).run()


class _Exchange:
    def __init__(
        self,
        app: ASGIApp,
        limit: int,
        wait: float,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        self.app = app
        self.limit = limit
        self.wait = wait
        self.scope = scope
        self.server_receive = receive
        self.server_send = send
        self.declared = _declared_length(scope)
        chunked = b"chunked" in (_header(scope, b"transfer-encoding") or b"").lower()
        # No body at all: nothing to read, nothing to do.
        self.body_done = self.declared == 0 or (self.declared is None and not chunked)
        self.seen = 0
        self.readers = 0
        self.read_lock = asyncio.Lock()
        self.progress = asyncio.Event()

    async def run(self) -> None:
        await self.app(self.scope, self.receive, self.send)

    def _moved(self) -> None:
        self.progress.set()
        self.progress = asyncio.Event()

    async def _pull(self) -> Message:
        async with self.read_lock:
            message = await self.server_receive()
        if message.get("type") == "http.request":
            self.seen += len(message.get("body", b""))
            if not message.get("more_body", False):
                self.body_done = True
        elif message.get("type") == "http.disconnect":
            self.body_done = True
        self._moved()
        return message

    async def receive(self) -> Message:
        """Every read the app makes (its own, or Starlette's disconnect listener's),
        passed through unchanged and counted."""
        self.readers += 1
        try:
            return await self._pull()
        finally:
            self.readers -= 1
            self._moved()

    def _over(self) -> bool:
        return self.seen > self.limit or (self.declared is not None and self.declared > self.limit)

    async def _read_rest(self) -> bool:
        """Read what is left of the body, or wait while an open read takes it. True once
        it is all read; False past the limit or the wait."""
        try:
            async with asyncio.timeout(self.wait):
                while not self.body_done and not self._over():
                    if self.readers:
                        await self.progress.wait()
                    else:
                        await self._pull()
        except TimeoutError:
            pass  # the rest did not come in time: the answer goes out with a close
        return self.body_done and not self._over()

    async def send(self, message: Message) -> None:
        if (
            message.get("type") == "http.response.start"
            and not self.body_done
            and not await self._read_rest()
        ):
            headers = [
                (k, v) for k, v in message.get("headers", []) if bytes(k).lower() != b"connection"
            ]
            message = {**message, "headers": [*headers, (b"connection", b"close")]}
        await self.server_send(message)


def install_drain_unread_body(
    app: Any, limit: int = DEFAULT_LIMIT, wait_seconds: float | None = None
) -> Any:
    """Make `DrainUnreadBody` a Starlette or FastAPI app's outermost middleware, in place
    of one installed earlier, so it also covers middlewares added since. Call it after the
    last middleware is added; there is only ever one."""
    from starlette.middleware import Middleware  # noqa: PLC0415 - only for Starlette apps

    app.user_middleware[:] = [m for m in app.user_middleware if m.cls is not DrainUnreadBody]
    app.user_middleware.insert(
        0, Middleware(DrainUnreadBody, limit=limit, wait_seconds=wait_seconds)
    )
    return app
