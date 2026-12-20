"""An early answer goes out only once the request's body is read.

An app that answers before reading the request body (a refusal, a redirect, a router 404
or 405) leaves the body unread when the server closes the connection. On Windows that
close aborts the connection and a client can lose the answer. Each of onedoor's HTTP apps
-- the decision service, the MCP gateway, the Studio and `onedoor ui` -- reads what is left
(up to 2 MiB) before an early answer goes out, and answers 413 with `Connection: close`
past that.

Two layers. The ASGI layer drives each app with a fake server and checks how much of the
body had been read when the answer started: exact, and the same on every run. The socket
layer sends twenty 1 MB bodies to each early answer through a real server, as a client
that asks the server to close: the status must come back every time.
"""

from __future__ import annotations

import ast
import http.client
import importlib
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import pytest
import uvicorn
from fastapi.testclient import TestClient

import onedoor
from onedoor.accounts import AccountStore
from onedoor.mcp.http_transport import create_app as create_mcp_app
from onedoor.mcp.proxy import Proxy
from onedoor.service.app import create_app as create_service_app
from onedoor.studio import server as studio_server

# The checkout whose onedoor is under test (its config/ and onedoor/ui/ sources), found
# from the package rather than from this file, so the file can also run from elsewhere.
ROOT = Path(onedoor.__file__).resolve().parent.parent
MB = 1_000_000
LIMIT = 2 * 1024 * 1024
CHUNK = 64 * 1024
UI_PORT = 8787
SERVICE_PORT = 8099
TOKEN = "mcp-token-for-tests-only"
PASSWORD = b"correct horse battery staple, for tests"


# --- the ASGI layer -----------------------------------------------------------------------


@dataclass
class Exchange:
    status: int | None = None
    headers: dict[bytes, bytes] = field(default_factory=dict)
    read_at_start: int | None = None
    read_total: int = 0
    body: bytes = b""


async def _drive(
    app: Any,
    method: str,
    path: str,
    *,
    size: int,
    headers: list[tuple[bytes, bytes]] | None = None,
    declared: bool = True,
    host: str = "127.0.0.1",
    stall_after: int | None = None,
) -> Exchange:
    """One request through `app` from a fake server that hands the body over in 64 KiB
    pieces and records how much of it was taken before the answer started."""
    seen = Exchange()
    pieces = [b"x" * min(CHUNK, size - at) for at in range(0, size, CHUNK)] or [b""]
    answered = anyio.Event()
    head = [(b"host", host.encode())] + list(headers or [])
    if declared:
        head.append((b"content-length", str(size).encode()))
    else:
        head.append((b"transfer-encoding", b"chunked"))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": head,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }
    queue = list(enumerate(pieces))

    async def receive() -> dict[str, Any]:
        if stall_after is not None and len(pieces) - len(queue) >= stall_after:
            await answered.wait()  # the client stalls mid-body until it has its answer
            return {"type": "http.disconnect"}
        if queue:
            index, piece = queue.pop(0)
            seen.read_total += len(piece)
            return {"type": "http.request", "body": piece, "more_body": index < len(pieces) - 1}
        await answered.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            seen.status = message["status"]
            seen.headers = {bytes(k).lower(): bytes(v) for k, v in message["headers"]}
            seen.read_at_start = seen.read_total
        elif message["type"] == "http.response.body":
            seen.body += message.get("body", b"")
            if not message.get("more_body", False):
                answered.set()

    await app(scope, receive, send)
    return seen


def drive(app: Any, method: str, path: str, *, within: float = 60.0, **kw: Any) -> Exchange:
    async def bounded() -> Exchange:
        with anyio.fail_after(within):
            return await _drive(app, method, path, **kw)

    return anyio.run(bounded)


def _wrapper_module() -> Any:
    """The wrapper's module, or None on a tree without it (the fail-first base, where
    these tests then fail by assertion). Only the stall and the test-only app need it."""
    try:
        return importlib.import_module("onedoor.asgi_body")
    except ModuleNotFoundError:
        return None


def assert_read_first(seen: Exchange, status: int, size: int = MB) -> None:
    assert seen.status == status, seen
    assert seen.read_at_start == size, (
        f"the {status} started with {seen.read_at_start} of {size} body bytes read"
    )


# --- the apps -----------------------------------------------------------------------------


@pytest.fixture
def service_app(tmp_path: Path) -> Any:
    return create_service_app(
        db_path=str(tmp_path / "svc.db"), policies=str(ROOT / "config" / "policies.yaml")
    )


@pytest.fixture
def mcp_app(tmp_path: Path) -> Iterator[Any]:
    with Proxy(
        f'"{sys.executable}" -m onedoor.mcp.demo_server',
        ROOT / "config" / "mcp_policies.yaml",
        str(tmp_path / "proxy.db"),
    ) as proxy:
        yield create_mcp_app(proxy, origin_allow=frozenset({"http://ok.test"}), token=TOKEN)


@pytest.fixture
def studio_app(tmp_path: Path) -> Any:
    state = studio_server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    return studio_server.create_app(state)


def _captured(entry: Any, argv: list[str], monkeypatch: pytest.MonkeyPatch, request: Any) -> Any:
    """The app an entry point would serve. Its `main` runs in a thread and stays inside
    a stand-in for `uvicorn.run` until the test ends, so whatever `main` closes on the way
    out (its stores) is still open while the test drives the app."""
    caught: dict[str, Any] = {}
    ready = threading.Event()
    release = threading.Event()

    def hold(app: Any, **_kw: Any) -> None:
        caught["app"] = app
        ready.set()
        release.wait()

    monkeypatch.setattr(uvicorn, "run", hold)
    thread = threading.Thread(target=entry.main, args=(argv,), daemon=True)
    thread.start()

    def finish() -> None:
        release.set()
        thread.join(20)

    request.addfinalizer(finish)
    if not ready.wait(20):
        raise AssertionError(f"{entry.__name__}.main did not reach uvicorn.run within 20 s")
    return caught["app"]


@pytest.fixture
def ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any) -> tuple[Any, Path]:
    from onedoor.ui import _ux_entry

    db = tmp_path / "onedoor.db"
    studio_db = tmp_path / "studio.db"
    argv = ["--port", str(UI_PORT), "--db", str(db), "--studio-db", str(studio_db)]
    return _captured(_ux_entry, argv, monkeypatch, request), studio_db


@pytest.fixture
def ui_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any) -> Any:
    from onedoor.ui import _service_entry

    argv = ["--port", str(SERVICE_PORT), "--db", str(tmp_path / "svc.db")]
    argv += ["--policies", str(ROOT / "config" / "policies.yaml")]
    return _captured(_service_entry, argv, monkeypatch, request)


def _add_account(studio_db: Path, username: str, role: str) -> None:
    state = studio_server.open_state(str(studio_db.parent / "onedoor.db"), str(studio_db))
    try:
        AccountStore(state.studio).create(username, PASSWORD, role=role, actor="test")
    finally:
        state.close()


UI_HOST = f"127.0.0.1:{UI_PORT}"
UI_ORIGIN = [(b"origin", f"http://{UI_HOST}".encode())]
JSON = [(b"content-type", b"application/json")]
BEARER = [(b"authorization", f"Bearer {TOKEN}".encode())]


# --- each app's early answers, read first -------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [("POST", "/no/such/route", 404), ("POST", "/v1/health", 405)],
    ids=["404", "405"],
)
def test_the_service_reads_the_body_before_its_early_answers(
    service_app: Any, method: str, path: str, status: int
) -> None:
    assert_read_first(drive(service_app, method, path, size=MB), status)


def test_the_service_behind_onedoor_ui_reads_the_body_before_a_host_refusal(
    ui_service: Any,
) -> None:
    assert_read_first(drive(ui_service, "POST", "/v1/decide", size=MB, host="evil.test"), 400)


@pytest.mark.parametrize(
    ("method", "path", "headers", "status"),
    [
        ("POST", "/mcp", [*JSON, *BEARER, (b"origin", b"http://evil.test")], 403),
        ("POST", "/mcp", [(b"content-type", b"text/plain"), *BEARER], 415),
        ("POST", "/mcp", JSON, 401),
        ("POST", "/no/such/route", JSON, 404),
        ("PUT", "/mcp", JSON, 405),
    ],
    ids=["403-origin", "415-content-type", "401-token", "404", "405"],
)
def test_the_mcp_gateway_reads_the_body_before_its_early_answers(
    mcp_app: Any, method: str, path: str, headers: list[tuple[bytes, bytes]], status: int
) -> None:
    assert_read_first(drive(mcp_app, method, path, size=MB, headers=headers), status)


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [("POST", "/no/such/route", 404), ("PUT", "/drafts", 405)],
    ids=["404", "405"],
)
def test_the_studio_reads_the_body_before_its_early_answers(
    studio_app: Any, method: str, path: str, status: int
) -> None:
    assert_read_first(drive(studio_app, method, path, size=MB), status)


def test_onedoor_ui_reads_the_body_before_the_setup_redirect(ui: tuple[Any, Path]) -> None:
    app, _ = ui
    seen = drive(app, "POST", "/drafts", size=MB, host=UI_HOST, headers=UI_ORIGIN)
    assert_read_first(seen, 303)
    assert seen.headers[b"location"] == b"/setup"


def test_onedoor_ui_reads_the_body_before_a_host_or_origin_refusal(ui: tuple[Any, Path]) -> None:
    app, _ = ui
    assert_read_first(drive(app, "POST", "/drafts", size=MB, host="evil.test"), 400)
    origin = [(b"origin", b"http://evil.test")]
    assert_read_first(drive(app, "POST", "/drafts", size=MB, host=UI_HOST, headers=origin), 400)


def test_onedoor_ui_reads_the_body_before_the_sign_in_answers(ui: tuple[Any, Path]) -> None:
    app, studio_db = ui
    _add_account(studio_db, "alice", "admin")
    assert_read_first(drive(app, "POST", "/drafts", size=MB, host=UI_HOST, headers=UI_ORIGIN), 401)
    seen = drive(app, "GET", "/drafts", size=MB, host=UI_HOST)
    assert_read_first(seen, 303)
    assert seen.headers[b"location"] == b"/signin"
    seen = drive(app, "POST", "/setup", size=MB, host=UI_HOST, headers=UI_ORIGIN)
    assert_read_first(seen, 303)
    assert seen.headers[b"location"] == b"/signin"


def _signed_in_cookie(app: Any, username: str) -> bytes:
    client = TestClient(app, base_url=f"http://{UI_HOST}")
    page = client.get("/signin")
    token = page.text.split("name='csrf_token' value='", 1)[1].split("'", 1)[0]
    client.post(
        "/signin",
        data={"username": username, "password": PASSWORD.decode(), "csrf_token": token},
        headers={"Origin": f"http://{UI_HOST}"},
        follow_redirects=False,
    )
    return "; ".join(f"{k}={v}" for k, v in client.cookies.items()).encode()


def test_onedoor_ui_reads_the_body_before_refusing_a_role(ui: tuple[Any, Path]) -> None:
    app, studio_db = ui
    _add_account(studio_db, "vera", "viewer")
    cookie = [(b"cookie", _signed_in_cookie(app, "vera")), *UI_ORIGIN]
    assert_read_first(drive(app, "POST", "/drafts", size=MB, host=UI_HOST, headers=cookie), 403)


def test_onedoor_ui_reads_the_body_before_a_rate_limited_answer(ui: tuple[Any, Path]) -> None:
    """The password rate limit is shared and refills each second: run it dry, then ask."""
    app, studio_db = ui
    _add_account(studio_db, "alice", "admin")
    form = [(b"content-type", b"application/x-www-form-urlencoded"), *UI_ORIGIN]
    for _ in range(40):
        drive(app, "POST", "/signin", size=16, host=UI_HOST, headers=form)
    assert_read_first(drive(app, "POST", "/signin", size=MB, host=UI_HOST, headers=form), 429)


# --- the limit ----------------------------------------------------------------------------


def test_a_body_of_exactly_the_limit_is_read_and_the_answer_unchanged(mcp_app: Any) -> None:
    assert_read_first(drive(mcp_app, "POST", "/mcp", size=LIMIT, headers=JSON), 401, LIMIT)


def test_a_body_one_byte_over_the_limit_keeps_its_401_and_closes(mcp_app: Any) -> None:
    seen = drive(mcp_app, "POST", "/mcp", size=LIMIT + 1, headers=JSON)
    assert (seen.status, seen.headers.get(b"connection")) == (401, b"close")
    assert seen.read_at_start == 0


def test_a_chunked_body_over_the_limit_keeps_its_401_closes_and_stops_reading(
    mcp_app: Any,
) -> None:
    seen = drive(mcp_app, "POST", "/mcp", size=3 * LIMIT, headers=JSON, declared=False)
    assert (seen.status, seen.headers.get(b"connection")) == (401, b"close")
    assert seen.read_at_start is not None and LIMIT < seen.read_at_start <= LIMIT + CHUNK


# --- routes that read their own body are unchanged ----------------------------------------


def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def test_the_mcp_gateway_still_answers_a_call_that_reads_its_own_body(tmp_path: Path) -> None:
    with Proxy(
        f'"{sys.executable}" -m onedoor.mcp.demo_server',
        ROOT / "config" / "mcp_policies.yaml",
        str(tmp_path / "proxy.db"),
    ) as proxy:
        client = TestClient(create_mcp_app(proxy))
        resp = client.post("/mcp", json=_call("get_weather", {"city": "Utrecht"}))
        assert resp.status_code == 200
        assert resp.json()["id"] == 1
        note = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert note.status_code == 202


def test_a_route_that_reads_its_own_large_body_gets_no_limit(service_app: Any) -> None:
    """/v1/decide reads its body itself (before its key check): a body over the limit
    reaches it whole and gets the route's own answer, not a 413."""
    seen = drive(service_app, "POST", "/v1/decide", size=3 * LIMIT, headers=JSON)
    assert seen.status == 422  # its own answer to a body that is not a decide request
    assert seen.read_at_start == 3 * LIMIT
    assert b"connection" not in seen.headers


# --- the entries install it last ----------------------------------------------------------


@pytest.mark.parametrize("entry", ["_ux_entry.py", "_service_entry.py"])
def test_each_onedoor_ui_entry_installs_it_after_its_last_middleware(entry: str) -> None:
    tree = ast.parse((ROOT / "onedoor" / "ui" / entry).read_text(encoding="utf-8"))
    calls = [
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id.startswith("install_")
    ]
    assert calls and calls[-1] == "install_drain_unread_body", calls


# --- the wait, the gate behind Starlette's middleware, and the role table's 500 -----------


def test_a_ui_gate_answer_behind_starlette_middleware_finishes_without_a_deadlock(
    ui: tuple[Any, Path],
) -> None:
    """Every ui gate sits behind Starlette's `@app.middleware("http")` layers, whose
    disconnect listener holds a read open while the answer streams."""
    app, studio_db = ui
    _add_account(studio_db, "alice", "admin")
    seen = drive(app, "POST", "/drafts", size=MB, host=UI_HOST, headers=UI_ORIGIN, within=10.0)
    assert_read_first(seen, 401)


def test_a_client_that_stalls_mid_body_gets_its_answer_with_a_close_after_the_wait(
    mcp_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _wrapper_module()
    if module is not None:
        monkeypatch.setattr(module, "DEFAULT_WAIT_SECONDS", 0.5)
    started = time.monotonic()
    seen = drive(mcp_app, "POST", "/mcp", size=MB, headers=JSON, stall_after=3, within=10.0)
    waited = time.monotonic() - started
    assert (seen.status, seen.headers.get(b"connection")) == (401, b"close")
    assert seen.read_at_start == 3 * CHUNK
    assert 0.4 <= waited < 5.0, waited


def test_the_role_gates_500_for_a_route_missing_from_its_table_reads_the_body_first(
    tmp_path: Path,
) -> None:
    """An app built only for this test: one route the role table does not list."""
    from fastapi import FastAPI

    from onedoor.ui.role_gate import install_role_gate
    from onedoor.ui.sessions import SessionStore

    state = studio_server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    try:
        app = FastAPI()

        @app.post("/a-route-the-role-table-does-not-list")
        def unlisted() -> dict[str, str]:  # pragma: no cover - the gate answers first
            return {}

        install_role_gate(
            app, port=UI_PORT, sessions=SessionStore(), accounts_store=AccountStore(state.studio)
        )
        module = _wrapper_module()
        if module is not None:
            module.install_drain_unread_body(app)
        path = "/a-route-the-role-table-does-not-list"
        assert_read_first(drive(app, "POST", path, size=MB, host=UI_HOST), 500)
    finally:
        state.close()


# --- the socket layer: twenty 1 MB bodies, the status every time --------------------------


@pytest.fixture
def serve() -> Iterator[Any]:
    servers: list[uvicorn.Server] = []

    def start(app: Any) -> int:
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
        threading.Thread(target=server.run, daemon=True).start()
        deadline = time.monotonic() + 20
        while not server.started:
            if time.monotonic() > deadline:
                raise AssertionError("the test server did not start within 20 s")
            time.sleep(0.02)
        servers.append(server)
        return int(server.servers[0].sockets[0].getsockname()[1])

    yield start
    for server in servers:
        server.should_exit = True


def _status(port: int, method: str, path: str, headers: dict[str, str]) -> str:
    """The status a client asking the server to close sees for a 1 MB body: an int as
    text, or the error it got in its place."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for name, value in {"Connection": "close", "Content-Length": str(MB), **headers}.items():
            conn.putheader(name, value)
        conn.endheaders()
        conn.send(b"x" * MB)
        return str(conn.getresponse().status)
    except OSError as exc:
        return type(exc).__name__
    finally:
        conn.close()


def _twenty(port: int, method: str, path: str, headers: dict[str, str], status: int) -> None:
    seen = [_status(port, method, path, headers) for _ in range(20)]
    assert seen == [str(status)] * 20


def test_twenty_large_bodies_get_the_service_early_answers(service_app: Any, serve: Any) -> None:
    port = serve(service_app)
    host = {"Host": "127.0.0.1"}
    _twenty(port, "POST", "/no/such/route", host, 404)
    _twenty(port, "POST", "/v1/health", host, 405)


def test_twenty_large_bodies_get_the_mcp_early_answers(mcp_app: Any, serve: Any) -> None:
    port = serve(mcp_app)
    base = {"Host": "127.0.0.1", "Content-Type": "application/json"}
    bearer = {"Authorization": f"Bearer {TOKEN}"}
    _twenty(port, "POST", "/mcp", {**base, **bearer, "Origin": "http://evil.test"}, 403)
    _twenty(port, "POST", "/mcp", {**base, **bearer, "Content-Type": "text/plain"}, 415)
    _twenty(port, "POST", "/mcp", base, 401)
    _twenty(port, "POST", "/no/such/route", base, 404)
    _twenty(port, "PUT", "/mcp", base, 405)


def test_twenty_large_bodies_get_the_studio_early_answers(studio_app: Any, serve: Any) -> None:
    port = serve(studio_app)
    _twenty(port, "POST", "/no/such/route", {"Host": "127.0.0.1"}, 404)
    _twenty(port, "PUT", "/drafts", {"Host": "127.0.0.1"}, 405)


def test_twenty_large_bodies_get_the_onedoor_ui_early_answers(
    ui: tuple[Any, Path], ui_service: Any, serve: Any
) -> None:
    app, studio_db = ui
    port = serve(app)
    host = {"Host": UI_HOST}
    post = {**host, "Origin": f"http://{UI_HOST}"}
    _twenty(port, "POST", "/drafts", post, 303)  # no account yet: to /setup
    _twenty(port, "POST", "/drafts", {"Host": "evil.test"}, 400)
    _twenty(port, "POST", "/drafts", {**host, "Origin": "http://evil.test"}, 400)
    _add_account(studio_db, "alice", "admin")
    _twenty(port, "POST", "/drafts", post, 401)
    _twenty(port, "GET", "/drafts", host, 303)  # to /signin
    _twenty(port, "POST", "/setup", post, 303)
    _add_account(studio_db, "vera", "viewer")
    cookie = _signed_in_cookie(app, "vera").decode()
    _twenty(port, "POST", "/drafts", {**post, "Cookie": cookie}, 403)
    service_port = serve(ui_service)
    _twenty(service_port, "POST", "/v1/decide", {"Host": "evil.test"}, 400)


def test_twenty_bodies_over_the_limit_keep_their_401_and_close(mcp_app: Any, serve: Any) -> None:
    port = serve(mcp_app)
    for _ in range(20):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.putrequest("POST", "/mcp", skip_host=True, skip_accept_encoding=True)
            for name, value in {
                "Host": "127.0.0.1",
                "Content-Type": "application/json",
                "Content-Length": str(LIMIT + 1),
            }.items():
                conn.putheader(name, value)
            conn.endheaders()
            response = conn.getresponse()  # answered before the body is sent
            assert (response.status, response.getheader("connection")) == (401, "close")
        finally:
            conn.close()


def test_outside_an_asyncio_loop_the_wrapper_refuses_at_once_and_says_why() -> None:
    """It needs a running asyncio loop, as uvicorn gives. Driven by hand with no loop at
    all, the first step refuses with a message naming that, instead of hanging."""
    module = _wrapper_module()
    assert module is not None, "the wrapper's module is not there"

    async def never_called(*_args: Any) -> None:  # pragma: no cover - refused first
        raise AssertionError("the app ran without a loop")

    async def receive() -> dict[str, Any]:  # pragma: no cover - refused first
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_message: Any) -> None:  # pragma: no cover - refused first
        return None

    scope = {"type": "http", "headers": [(b"content-length", b"10")]}
    step = module.DrainUnreadBody(never_called)(scope, receive, send)
    with pytest.raises(RuntimeError, match="needs a running asyncio event loop"):
        step.send(None)
    step.close()
